"""LoRA fine-tune of the dex model on training/data/train.jsonl, then merge the adapter.

Run with ``uv sync --extra train`` and ``uv run python training/finetune/finetune.py``. The merged
model and tokenizer go to training/outputs/merged (git-ignored), ready for llama.cpp's
``convert_hf_to_gguf.py``. training/finetune/README.md has the full pipeline.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from dex import prompt

TRAINING = Path(__file__).resolve().parent.parent
END = "<|im_end|>"
IGNORE = -100  # label value the loss skips


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse the command line.

    Args:
        argv: Arguments without the program name; None reads sys.argv.

    Returns:
        The options, with ``alpha`` set to twice the rank.
    """
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", default="Qwen/Qwen2.5-Coder-0.5B-Instruct")
    ap.add_argument("--revision", default="main", help="base model revision (pin a commit hash)")
    ap.add_argument("--epochs", type=float, default=3)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--rank", type=int, default=16, help="LoRA rank; alpha is twice this")
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--max-len", type=int, default=512, help="longer pairs are dropped")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--data", type=Path, default=TRAINING / "data" / "train.jsonl")
    ap.add_argument("--out", type=Path, default=TRAINING / "outputs" / "merged")
    args = ap.parse_args(argv)
    args.alpha = 2 * args.rank
    return args


def load_pairs(path: Path) -> list[tuple[str, str]]:
    """Read training records as (prompt, target) pairs.

    The prompt is built with dex's own ``prompt.render``, so training sees the bytes dex sends.

    Args:
        path: A JSONL file of ``{"messages": [system, user, assistant]}`` records.

    Returns:
        One (prompt, answer plus ``<|im_end|>``) pair per record.

    Raises:
        ValueError: A record isn't system, user, assistant, or its system prompt isn't dex's.
    """
    pairs = []
    with path.open(encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            try:
                messages = json.loads(line)["messages"]
                roles = [m["role"] for m in messages]
            except (ValueError, KeyError, TypeError) as e:
                raise ValueError(f"{path}:{n}: not a messages record: {e}") from e
            if roles != ["system", "user", "assistant"]:
                raise ValueError(f"{path}:{n}: expected system, user, assistant, got {roles}")
            if messages[0]["content"] != prompt.SYSTEM:
                raise ValueError(f"{path}:{n}: system prompt differs from dex.prompt.SYSTEM")
            pairs.append((prompt.render(messages[1]["content"]), messages[2]["content"] + END))
    return pairs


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


def train(args: argparse.Namespace) -> None:
    """Train a LoRA adapter, merge it into the base model and save model and tokenizer.

    Args:
        args: The options from :func:`parse_args`.
    """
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

    set_seed(args.seed)
    pairs = load_pairs(args.data)
    tokenizer = AutoTokenizer.from_pretrained(args.base, revision=args.revision)
    encoded = [example(tokenizer, p, t, args.max_len) for p, t in pairs]
    rows = [e for e in encoded if e is not None]
    print(f"{len(rows)} pairs, {len(pairs) - len(rows)} dropped as longer than {args.max_len}")

    bf16 = torch.cuda.is_available() and torch.cuda.is_bf16_supported()
    model = AutoModelForCausalLM.from_pretrained(
        args.base, revision=args.revision, dtype=torch.bfloat16 if bf16 else torch.float32
    )
    lora = LoraConfig(
        r=args.rank,
        lora_alpha=args.alpha,
        lora_dropout=0.05,
        target_modules="all-linear",
        task_type="CAUSAL_LM",
    )
    peft_model = get_peft_model(model, lora)
    training_args = TrainingArguments(
        output_dir=str(args.out),
        num_train_epochs=args.epochs,
        learning_rate=args.lr,
        per_device_train_batch_size=args.batch,
        warmup_steps=0.03,  # below 1, a fraction of the steps (transformers 5 removed warmup_ratio)
        lr_scheduler_type="cosine",
        logging_steps=20,
        save_strategy="no",
        report_to="none",
        bf16=bf16,
        seed=args.seed,
    )
    trainer = Trainer(
        model=peft_model,
        args=training_args,
        train_dataset=rows,
        data_collator=DataCollatorForSeq2Seq(tokenizer, padding=True, label_pad_token_id=IGNORE),
    )
    trainer.train()
    merged = peft_model.merge_and_unload()
    assert isinstance(merged, PreTrainedModel)  # nosec B101  # narrows the type for save_pretrained
    merged.save_pretrained(args.out)
    tokenizer.save_pretrained(args.out)
    print("saved", args.out)


if __name__ == "__main__":
    train(parse_args())
