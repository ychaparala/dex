"""LoRA fine-tune of the dex model on training/data/train.jsonl, then merge the adapter.

Run with ``uv sync --extra train`` and ``uv run python training/finetune/finetune.py``. The merged
model and tokenizer go to training/outputs/merged (git-ignored), ready for llama.cpp's
``convert_hf_to_gguf.py``. training/finetune/README.md has the full pipeline.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from dex import prompt

TRAINING = Path(__file__).resolve().parent.parent
DEFAULT_BASE = "Qwen/Qwen2.5-Coder-0.5B-Instruct"
BASE_REVISIONS = {DEFAULT_BASE: "ea3f2471cf1b1f0db85067f1ef93848e38e88c25"}
END = "<|im_end|>"
IGNORE = -100  # label value the loss skips
LORA: dict[str, Any] = {
    "lora_dropout": 0.05,
    "target_modules": "all-linear",
}  # besides rank and alpha
# training/pilot.py's format: no list, and the answer names a command table's entry and its parts.
COMPACT = (
    "Turn the request into one command: its path, NAME=value for each value, then switches. "
    "If it's unclear or one command can't do it, answer ?"
)
SYSTEMS = (*prompt.SYSTEMS.values(), COMPACT)
SINGLE = (
    "finetune.py trains in one process on one GPU: run it without torchrun or accelerate launch,"
    " and with one GPU visible (CUDA_VISIBLE_DEVICES=0)"
)


def positive(text: str) -> int:
    """Parse a whole number above zero, for argparse."""
    n = int(text)
    if n < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {n}")
    return n


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse the command line.

    Args:
        argv: Arguments without the program name; None reads sys.argv.

    Returns:
        The options, with ``alpha`` set to twice the rank.
    """
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", default=DEFAULT_BASE)
    ap.add_argument("--revision", help="Hugging Face model revision (defaults to the base pin)")
    ap.add_argument(
        "--epochs", type=float, help="passes over the data (default: 3, or 1 with --prefs)"
    )
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--rank", type=int, default=16, help="LoRA rank; alpha is twice this")
    ap.add_argument("--batch", type=positive, default=16)
    ap.add_argument(
        "--grad-accum", type=positive, default=1, help="effective batch is batch times this"
    )
    ap.add_argument("--lr-schedule", choices=["cosine", "constant"], default="cosine")
    ap.add_argument("--loss-chunk", type=positive, default=32, help="answer tokens per loss chunk")
    ap.add_argument(
        "--checkpointing",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="recompute activations in backward to save memory",
    )
    ap.add_argument(
        "--group-by-length",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="batch pairs of similar length to cut padding",
    )
    ap.add_argument(
        "--subset", type=positive, help="train on N pairs spread evenly over every tool"
    )
    ap.add_argument(
        "--dev",
        type=positive,
        help="hold out N pairs as a check set, score it after each epoch and keep the best epoch",
    )
    save = ap.add_mutually_exclusive_group()
    save.add_argument(
        "--save-steps", type=positive, help="save a resumable checkpoint every N steps"
    )
    save.add_argument(
        "--save-every-epoch",
        action="store_true",
        help="save a resumable checkpoint after each epoch",
    )
    ap.add_argument(
        "--save-total-limit",
        type=positive,
        default=2,
        help="keep the latest N checkpoints (default: 2)",
    )
    ap.add_argument("--resume", action="store_true", help="continue from the latest checkpoint")
    ap.add_argument("--max-len", type=int, default=512, help="longer pairs are dropped")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--data", type=Path, default=TRAINING / "data" / "train.jsonl")
    ap.add_argument("--out", type=Path, default=TRAINING / "outputs" / "merged")
    ap.add_argument(
        "--prefs",
        type=Path,
        help="DPO stage: train a new adapter on these (chosen, rejected) pairs from "
        "nl2sh.py prefs; --base is the merged SFT model",
    )
    ap.add_argument("--beta", type=float, default=0.1, help="DPO beta, with --prefs")
    args = ap.parse_args(argv)
    if args.prefs and (args.dev or args.subset):
        ap.error("--prefs trains on every pair: drop --dev and --subset")
    if args.epochs is None:
        args.epochs = 1 if args.prefs else 3
    if args.prefs:
        args.data = args.prefs  # the run's data, for its identity and a resume check
    if args.revision is None:
        args.revision = BASE_REVISIONS.get(args.base)
        if args.revision is None:
            ap.error(
                f"--base {args.base!r} has no pinned revision; supply --revision. "
                "Local directories also require it. Use --revision local for a local path "
                "(Transformers ignores the revision for local paths)."
            )
    args.save_strategy = "no"
    if args.dev and args.save_steps:
        ap.error("--dev saves and scores at epoch boundaries; drop --save-steps")
    if args.save_every_epoch or args.dev:
        args.save_strategy = "epoch"
    elif args.save_steps:
        args.save_strategy = "steps"
    args.alpha = 2 * args.rank
    return args


def render(system: str, user_turn: str) -> str:
    """Wrap a turn as ``prompt.render`` does, with any of ``SYSTEMS``."""
    return prompt.render(user_turn, False).replace(prompt.SYSTEMS[False], system, 1)


def load_pairs(path: Path) -> list[tuple[str, str]]:
    """Read training records as (prompt, target) pairs.

    The prompt is built with dex's own ``prompt.render``, so training sees the bytes dex sends. The
    records' system prompt picks the answer format, which must be the same in the whole file.

    Args:
        path: A JSONL file of ``{"messages": [system, user, assistant]}`` records.

    Returns:
        One (prompt, answer plus ``<|im_end|>``) pair per record.

    Raises:
        ValueError: A record isn't system, user, assistant, or its system prompt isn't one of
            ``SYSTEMS`` or isn't the first record's.
    """
    pairs = []
    first = ""
    with path.open(encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            try:
                messages = json.loads(line)["messages"]
                roles = [m["role"] for m in messages]
            except (ValueError, KeyError, TypeError) as e:
                raise ValueError(f"{path}:{n}: not a messages record: {e}") from e
            if roles != ["system", "user", "assistant"]:
                raise ValueError(f"{path}:{n}: expected system, user, assistant, got {roles}")
            system = messages[0]["content"]
            if system not in SYSTEMS or system != (first := first or system):
                raise ValueError(f"{path}:{n}: system prompt differs from SYSTEMS or from line 1's")
            text = render(system, messages[1]["content"])
            pairs.append((text, messages[2]["content"] + END))
    return pairs


def load_prefs(path: Path) -> list[tuple[str, str, str]]:
    """Read preference records as (prompt, chosen, rejected), each answer ending in ``<|im_end|>``.

    Args:
        path: A JSONL file of ``{"messages": [system, user, assistant], "rejected": str}``
            records, the assistant turn being the chosen answer.

    Raises:
        ValueError: A record isn't a training record with a rejected answer.
    """
    out = []
    pairs = load_pairs(path)
    with path.open(encoding="utf-8") as f:
        for n, (line, (prompt_text, chosen)) in enumerate(zip(f, pairs, strict=True), 1):
            rejected = json.loads(line).get("rejected")
            if not isinstance(rejected, str) or rejected + END == chosen:
                raise ValueError(
                    f"{path}:{n}: needs a rejected answer that differs from the chosen one"
                )
            out.append((prompt_text, chosen, rejected + END))
    return out


def example(
    tokenizer: Callable[..., Any], prompt_text: str, target: str, max_len: int
) -> dict[str, list[int]] | None:
    """Tokenize one pair with the loss on the answer only.

    The prompt and answer are tokenized separately, as llama.cpp tokenizes the prompt before
    generating, so no token spans the boundary.

    Args:
        tokenizer: A Hugging Face tokenizer.
        prompt_text: The rendered prompt.
        target: The answer plus ``<|im_end|>``.
        max_len: The longest example kept, in tokens.

    Returns:
        input_ids, attention_mask and labels (-100 on the prompt), or None when too long.
    """
    p = tokenizer(prompt_text, add_special_tokens=False)["input_ids"]
    a = tokenizer(target, add_special_tokens=False)["input_ids"]
    ids = p + a
    if len(ids) > max_len:
        return None  # dropped, not truncated: a cut answer teaches a broken command
    return {"input_ids": ids, "attention_mask": [1] * len(ids), "labels": [IGNORE] * len(p) + a}


def subset(tools: Sequence[str], n: int, seed: int) -> list[int]:
    """Pick n pairs round-robin over the tools, so every tool is in and each has a near-equal share.

    Args:
        tools: The tool of each pair.
        n: How many pairs to pick.
        seed: Seeds the shuffle within each tool.

    Returns:
        The picked indices into ``tools``, in ascending order.

    Raises:
        ValueError: n is smaller than the number of tools or larger than the number of pairs.
    """
    groups: dict[str, list[int]] = {}
    for i, tool in enumerate(tools):
        groups.setdefault(tool, []).append(i)
    if not len(groups) <= n <= len(tools):
        raise ValueError(f"--subset must be between {len(groups)} and {len(tools)}, got {n}")
    rng = random.Random(seed)  # nosec B311  # picks training data, not a secret
    order = sorted(groups)
    for tool in order:
        rng.shuffle(groups[tool])
    picked: list[int] = []
    while len(picked) < n:
        for tool in order:
            if groups[tool] and len(picked) < n:
                picked.append(groups[tool].pop())
    return sorted(picked)


def words(text: str) -> set[str]:
    """The lowercase words of a request, for comparing phrasings."""
    return set(text.lower().split())


def asked(record: dict[str, Any]) -> str:
    """A record's user turn without its list of templates, which isn't part of the phrasing."""
    turn: str = record["messages"][1]["content"]
    return turn.partition("\n\n")[2] if record["meta"].get("listed") else turn


def dev_split(
    rows: Sequence[tuple[str, str, str]], n: int, seed: int
) -> tuple[list[int], list[int]]:
    """Choose a check set of n pairs and the training pairs that would leak it.

    The check set is spread over the tools as ``subset`` spreads a subset, with at most one pair
    per template, so it scores phrasings the model hasn't trained on, not one template many times.
    A training pair of the same template whose request shares half its words with a check request
    (word-set Jaccard >= 0.5, as ``nl2sh.py merge`` uses for the held-out slice) would let the model
    recall the answer, so it is dropped from training too.

    Args:
        rows: (tool, template id, request) of each training pair.
        n: How many pairs to hold out.
        seed: Seeds the choice.

    Returns:
        The check set's indices and the indices dropped from training, both ascending.

    Raises:
        ValueError: n is smaller than the number of tools or larger than the number of templates.
    """
    first: dict[str, int] = {}
    rng = random.Random(seed)  # nosec B311  # picks training data, not a secret
    order = list(range(len(rows)))
    rng.shuffle(order)
    for i in order:
        first.setdefault(rows[i][1], i)
    candidates = sorted(first.values())
    if n > len(candidates):
        raise ValueError(f"--dev must be at most {len(candidates)}, one per template, got {n}")
    picked = [candidates[i] for i in subset([rows[i][0] for i in candidates], n, seed)]
    held = {rows[i][1]: words(rows[i][2]) for i in picked}
    chosen = set(picked)
    dropped = []
    for i, (_, template, request) in enumerate(rows):
        if i in chosen or template not in held:
            continue
        mine, theirs = words(request), held[template]
        if len(mine & theirs) >= 0.5 * len(mine | theirs):
            dropped.append(i)
    return picked, dropped


def answer_loss(
    hidden: Any, labels: Any, head: Callable[[Any], Any], count: Any, chunk: int
) -> Any:
    """Cross-entropy over the answer tokens only, summed in chunks and divided by ``count``.

    The head and the FP32 cross-entropy run only on positions that predict an answer token, a few
    at a time, and each chunk is recomputed in backward, so the full vocabulary logits of a batch
    are never held at once.

    Args:
        hidden: The backbone's last hidden states, (batch, seq, dim).
        labels: Token ids, -100 where there is no loss, (batch, seq).
        head: The LM head, from hidden states to logits.
        count: The answer tokens in the whole optimizer step, so the loss is their mean.
        chunk: Answer tokens per chunk.

    Returns:
        The scalar loss.
    """
    import torch
    from torch.utils.checkpoint import checkpoint

    target = labels[:, 1:]  # position i predicts token i + 1
    keep = target != IGNORE
    h, y = hidden[:, :-1][keep], target[keep]

    def ce(h: Any, y: Any) -> Any:
        return torch.nn.functional.cross_entropy(head(h).float(), y, reduction="sum")

    total = hidden.sum() * 0  # differentiable zero, should a batch have no answer tokens
    for hc, yc in zip(h.split(chunk), y.split(chunk), strict=True):
        total = total + checkpoint(ce, hc, yc, use_reentrant=False)
    return total / count


def answer_logps(hidden: Any, labels: Any, head: Callable[[Any], Any], chunk: int) -> Any:
    """Each row's summed log-probability of its answer tokens, chunked as in :func:`answer_loss`.

    Args:
        hidden: The backbone's last hidden states, (batch, seq, dim).
        labels: Token ids, -100 where there is no answer, (batch, seq).
        head: The LM head.
        chunk: Answer tokens per chunk.

    Returns:
        A (batch,) tensor.
    """
    import torch
    from torch.utils.checkpoint import checkpoint

    target = labels[:, 1:]
    keep = target != IGNORE
    rows = torch.arange(labels.shape[0], device=labels.device)[:, None].expand_as(target)
    h, y, r = hidden[:, :-1][keep], target[keep], rows[keep]

    def logp(h: Any, y: Any) -> Any:
        return -torch.nn.functional.cross_entropy(head(h).float(), y, reduction="none")

    total = hidden.new_zeros(labels.shape[0], dtype=torch.float32) + hidden.sum() * 0
    for hc, yc, rc in zip(h.split(chunk), y.split(chunk), r.split(chunk), strict=True):
        total = total.index_add(0, rc, checkpoint(logp, hc, yc, use_reentrant=False))
    return total


def dpo_loss(policy: Any, reference: Any, beta: float) -> Any:
    """The mean DPO loss of a batch: chosen answers in the first half, rejected in the second."""
    import torch

    margin = (policy - reference).float()
    chosen, rejected = margin.chunk(2)
    return -torch.nn.functional.logsigmoid(beta * (chosen - rejected)).mean()


def run_identity(
    args: argparse.Namespace, data: bytes, picked: list[int] | None, dev: list[int] | None = None
) -> dict[str, Any]:
    """Describe what a run trains on, so a resume can check it continues the same run.

    Args:
        args: The options from :func:`parse_args`.
        data: The training data file's bytes.
        picked: The ``--subset`` indices, or None for all pairs.
        dev: The ``--dev`` check set's indices, or None without one.

    Returns:
        The base model, data, subset and check set hashes, seed, max length and LoRA settings, as
        JSON values. A run saved before ``--dev`` existed has no check set field: it reads as None.
    """
    base = str(Path(args.base).resolve()) if Path(args.base).is_dir() else args.base
    subset_hash = (
        None if picked is None else hashlib.sha256(json.dumps(picked).encode()).hexdigest()
    )
    dev_hash = None if dev is None else hashlib.sha256(json.dumps(dev).encode()).hexdigest()
    return {
        "base": base,
        "revision": args.revision,
        "data_sha256": hashlib.sha256(data).hexdigest(),
        "subset_sha256": subset_hash,
        "dev_sha256": dev_hash,
        "seed": args.seed,
        "max_len": args.max_len,
        "rank": args.rank,
        "alpha": args.alpha,
        **({"dpo_beta": args.beta} if getattr(args, "prefs", None) else {}),
        **LORA,
    }


def check_resume(saved: dict[str, Any], current: dict[str, Any]) -> None:
    """Stop unless the checkpoints' run.json matches this run.

    Args:
        saved: The identity saved when the checkpoints' run started.
        current: This run's identity, from :func:`run_identity`.

    Raises:
        SystemExit: A field differs; the message names each one.
    """
    differ = sorted(k for k in saved.keys() | current.keys() if saved.get(k) != current.get(k))
    if differ:
        raise SystemExit(
            f"--resume: this run differs from the checkpoints' run in {', '.join(differ)}; "
            "rerun the original command, or drop --resume and use a new --out"
        )


def start_run(checkpoints: Path, identity: dict[str, Any], resume: bool, save: bool) -> None:
    """Check ``--resume`` against the checkpoints' run.json, or write it for a new saving run.

    Args:
        checkpoints: The checkpoint directory.
        identity: This run's identity, from :func:`run_identity`.
        resume: The run continues the checkpoints' run.
        save: The run saves checkpoints.

    Raises:
        SystemExit: Resuming without a matching run.json, or a new run would mix with another
            run's checkpoints.
    """
    run_file = checkpoints / "run.json"
    if resume:
        if not run_file.exists():
            raise SystemExit(f"--resume: no {run_file}, so there is no run to continue")
        check_resume(json.loads(run_file.read_text(encoding="utf-8")), identity)
    elif save:
        if run_file.exists() or any(checkpoints.glob("checkpoint-*")):
            raise SystemExit(
                f"{checkpoints} holds another run: add --resume to continue it, "
                "or delete it or choose another --out to start over"
            )
        checkpoints.mkdir(parents=True, exist_ok=True)
        with run_file.open("x", encoding="utf-8") as f:  # "x": never replace another run's file
            f.write(json.dumps(identity, indent=1) + "\n")


def train(args: argparse.Namespace) -> None:
    """Train a LoRA adapter, merge it into the base model and save model and tokenizer.

    Args:
        args: The options from :func:`parse_args`.

    Raises:
        SystemExit: The run is distributed, or ``--resume`` doesn't match the checkpoints' run.
    """
    # The loss calls the backbone past DDP's wrapper and gradient averaging: one process only.
    if int(os.environ.get("WORLD_SIZE", "1")) > 1:
        raise SystemExit(SINGLE)
    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import (
        AutoModelForCausalLM,
        AutoTokenizer,
        DataCollatorForSeq2Seq,
        PreTrainedModel,
        Trainer,
        TrainingArguments,
        set_seed,
    )
    from transformers.trainer_utils import get_last_checkpoint

    set_seed(args.seed)
    dev: list[int] | None = None
    dev_rows: list[dict[str, list[int]]] = []
    picked: list[int] | None = None
    records: list[dict[str, Any]] = []
    tokenizer = AutoTokenizer.from_pretrained(args.base, revision=args.revision)
    rows: list[Any]
    if args.prefs:
        triples = load_prefs(args.prefs)
        rows = [
            {"chosen": c, "rejected": r}
            for p, chosen, rejected in triples
            if (c := example(tokenizer, p, chosen, args.max_len))
            and (r := example(tokenizer, p, rejected, args.max_len))
        ]
        print(f"{len(rows)} preference pairs, {len(triples) - len(rows)} dropped as too long")
    else:
        pairs = load_pairs(args.data)
        with args.data.open(encoding="utf-8") as f:
            records = [json.loads(line) for line in f]
        tools = [r["meta"]["tool"] for r in records]
        out_of_train: set[int] = set()
        if args.dev:
            keys = [(r["meta"]["tool"], r["meta"]["template_id"], asked(r)) for r in records]
            dev, leaks = dev_split(keys, args.dev, args.seed)
            print(
                f"check set: {len(dev)} pairs, {len(leaks)} near-duplicates dropped from training"
            )
            out_of_train = set(dev) | set(leaks)
        encoded = [example(tokenizer, p, t, args.max_len) for p, t in pairs]
        if dev is not None:
            dev_rows = [e for e in (encoded[i] for i in dev) if e is not None]
        kept = [
            (e, tool)
            for i, (e, tool) in enumerate(zip(encoded, tools, strict=True))
            if e is not None and i not in out_of_train
        ]
        too_long = sum(e is None for i, e in enumerate(encoded) if i not in out_of_train)
        print(f"{len(kept)} pairs, {too_long} dropped as longer than {args.max_len}")
        if args.subset:
            picked = subset([tool for _, tool in kept], args.subset, args.seed)
            kept = [kept[i] for i in picked]
            print(f"subset: {len(kept)} pairs over {len({tool for _, tool in kept})} tools")
        rows = [e for e, _ in kept]

    checkpoints = args.out.with_name(args.out.name + "-checkpoints")
    identity = run_identity(args, args.data.read_bytes(), picked, dev)
    start_run(checkpoints, identity, args.resume, args.save_strategy != "no")
    if dev is not None:  # the check set, for scoring the saved epochs with nl2sh.py later
        with (checkpoints / "dev.jsonl").open("w", encoding="utf-8") as f:
            f.writelines(json.dumps(records[i], ensure_ascii=False) + "\n" for i in dev)
    # The checkpoint to resume from comes from the directory whose run.json was just checked.
    last = get_last_checkpoint(str(checkpoints)) if args.resume else None  # type: ignore[no-untyped-call, unused-ignore]
    if args.resume and last is None:
        raise SystemExit(f"--resume: no checkpoint in {checkpoints}")

    bf16 = torch.cuda.is_available() and torch.cuda.is_bf16_supported()
    model = AutoModelForCausalLM.from_pretrained(
        args.base,
        revision=args.revision,
        dtype=torch.bfloat16 if bf16 else torch.float32,
        attn_implementation="sdpa",
    )
    model.config.use_cache = False
    lora = LoraConfig(r=args.rank, lora_alpha=args.alpha, task_type="CAUSAL_LM", **LORA)
    peft_model = get_peft_model(model, lora)
    pad = DataCollatorForSeq2Seq(tokenizer, padding=True, label_pad_token_id=IGNORE)

    def collate_prefs(features: list[dict[str, Any]]) -> dict[str, Any]:
        """Chosen answers first, then rejected ones, with their reference log-probs once known."""
        batch: dict[str, Any] = pad(
            [f["chosen"] for f in features] + [f["rejected"] for f in features]
        )
        if "reference" in features[0]:
            batch["reference"] = torch.tensor(
                [f["reference"][0] for f in features] + [f["reference"][1] for f in features]
            )
        return batch

    if args.prefs:
        # The SFT model is the reference: score both answers of every pair once, before training.
        device = "cuda" if torch.cuda.is_available() else "cpu"
        peft_model.to(device)
        with torch.no_grad(), peft_model.disable_adapter():
            for i in range(0, len(rows), args.batch):
                chunk = rows[i : i + args.batch]
                batch = collate_prefs(chunk)
                labels = batch.pop("labels").to(device)
                with torch.autocast(device, dtype=torch.bfloat16, enabled=bf16):
                    hidden = peft_model.base_model.model.model(
                        **{k: v.to(device) for k, v in batch.items()}
                    ).last_hidden_state
                    logps = answer_logps(
                        hidden, labels, peft_model.base_model.model.lm_head, args.loss_chunk
                    ).tolist()
                for n, row in enumerate(chunk):
                    row["reference"] = (logps[n], logps[n + len(chunk)])
        print(f"scored {len(rows)} pairs with the SFT model as the reference")
    training_args = TrainingArguments(
        output_dir=str(checkpoints),
        num_train_epochs=args.epochs,
        learning_rate=args.lr,
        per_device_train_batch_size=args.batch,
        gradient_accumulation_steps=args.grad_accum,
        warmup_steps=0.03,  # below 1, a fraction of the steps (transformers 5 removed warmup_ratio)
        lr_scheduler_type=args.lr_schedule,
        logging_steps=20,
        save_strategy=args.save_strategy,
        save_steps=args.save_steps or 500,
        save_total_limit=args.save_total_limit,
        report_to="none",
        bf16=bf16,
        seed=args.seed,
        activation_checkpointing=args.checkpointing,
        activation_checkpointing_kwargs={"use_reentrant": False},
        train_sampling_strategy=(
            "group_by_length" if args.group_by_length and not args.prefs else "random"
        ),
        remove_unused_columns=not args.prefs,  # the reference log-probs travel with each pair
        # with a check set: score it after each epoch and merge the epoch with the lowest loss on it
        eval_strategy="epoch" if args.dev else "no",
        per_device_eval_batch_size=args.batch,
        load_best_model_at_end=bool(args.dev),
        metric_for_best_model="eval_loss" if args.dev else None,
        greater_is_better=False if args.dev else None,
    )
    if training_args.world_size > 1 or training_args.n_gpu > 1:  # a launcher, or DataParallel
        raise SystemExit(SINGLE)

    # Trainer is optional and has no type information in the CPU-only CI environment.
    class AnswerTrainer(Trainer):  # type: ignore[misc, unused-ignore]
        def compute_loss(
            self,
            model: Any,
            inputs: dict[str, Any],
            return_outputs: bool = False,
            num_items_in_batch: Any = None,
        ) -> Any:
            labels = inputs.pop("labels")
            # Trainer counts the answer tokens of all accumulated batches; without it, this batch's.
            count = num_items_in_batch or (labels[:, 1:] != IGNORE).sum()
            # The backbone and head are called directly, so the autocast on model.forward is added.
            with self.accelerator.autocast():
                hidden = model.base_model.model.model(**inputs).last_hidden_state
                loss = answer_loss(
                    hidden, labels, model.base_model.model.lm_head, count, args.loss_chunk
                )
            return (loss, {}) if return_outputs else loss

    class PreferenceTrainer(Trainer):  # type: ignore[misc, unused-ignore]
        def __init__(self, *a: Any, **kw: Any) -> None:
            super().__init__(*a, **kw)
            self.model_accepts_loss_kwargs = False  # a mean over pairs: Trainer scales accumulation

        def compute_loss(
            self,
            model: Any,
            inputs: dict[str, Any],
            return_outputs: bool = False,
            num_items_in_batch: Any = None,
        ) -> Any:
            labels, reference = inputs.pop("labels"), inputs.pop("reference")
            with self.accelerator.autocast():
                hidden = model.base_model.model.model(**inputs).last_hidden_state
                logps = answer_logps(
                    hidden, labels, model.base_model.model.lm_head, args.loss_chunk
                )
            loss = dpo_loss(logps, reference, args.beta)
            return (loss, {}) if return_outputs else loss

    trainer = (PreferenceTrainer if args.prefs else AnswerTrainer)(
        model=peft_model,
        args=training_args,
        train_dataset=rows,
        eval_dataset=dev_rows or None,
        data_collator=collate_prefs if args.prefs else pad,
    )
    trainer.train(resume_from_checkpoint=last)
    if args.dev:
        for log in trainer.state.log_history:
            if "eval_loss" in log:
                print(f"epoch {log['epoch']:g}: check set loss {log['eval_loss']:.4f}")
        print("merging the best epoch:", trainer.state.best_model_checkpoint)
    merged = peft_model.merge_and_unload()
    assert isinstance(merged, PreTrainedModel)  # nosec B101  # narrows the type for save_pretrained
    merged.save_pretrained(args.out)
    tokenizer.save_pretrained(args.out)
    print("saved", args.out)


if __name__ == "__main__":
    train(parse_args())
