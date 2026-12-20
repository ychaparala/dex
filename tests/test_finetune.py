"""The fine-tuning script: data, options, subset, and the loss when torch is installed."""

from __future__ import annotations

import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from dex import prompt

FINETUNE = Path(__file__).resolve().parent.parent / "training" / "finetune" / "finetune.py"
TRAIN = Path(__file__).parent.parent / "training" / "data" / "train.jsonl"


def _finetune() -> Any:
    spec = importlib.util.spec_from_file_location("finetune", FINETUNE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ft = _finetune()


calls: list[tuple[str, bool]] = []


def chars(text: str, add_special_tokens: bool = True) -> dict[str, list[int]]:
    """A stand-in tokenizer: one token per character, recording each call."""
    calls.append((text, add_special_tokens))
    return {"input_ids": [ord(c) for c in text]}


def _write(path: Path, messages: list[dict[str, str]]) -> Path:
    path.write_text(json.dumps({"messages": messages}) + "\n")
    return path


def test_every_record_loads_as_dex_renders_it() -> None:
    lines = TRAIN.read_text().splitlines()
    pairs = ft.load_pairs(TRAIN)
    assert len(pairs) == len(lines)
    messages = json.loads(lines[0])["messages"]
    p, t = pairs[0]
    assert (
        p + t
        == prompt.render(messages[1]["content"], False) + messages[2]["content"] + "<|im_end|>"
    )
    assert p == prompt.render(messages[1]["content"], False)


def test_foreign_system_prompt_is_rejected(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "t.jsonl",
        [
            {"role": "system", "content": "You are helpful."},
            {"role": "user", "content": "<request>\nx\n</request>"},
            {"role": "assistant", "content": "ls"},
        ],
    )
    with pytest.raises(ValueError, match=r"t\.jsonl:1: system prompt differs"):
        ft.load_pairs(path)


def test_the_system_prompt_picks_one_format_for_the_file(tmp_path: Path) -> None:
    def record(structured: bool) -> str:
        roles = ("system", "user", "assistant")
        texts = (prompt.SYSTEMS[structured], "<request>\nx\n</request>", '@ls.all ["a"]')
        return json.dumps(
            {"messages": [{"role": r, "content": t} for r, t in zip(roles, texts, strict=True)]}
        )

    path = tmp_path / "t.jsonl"
    path.write_text(record(True) + "\n")
    text = prompt.render("<request>\nx\n</request>", True)
    assert ft.load_pairs(path) == [(text, '@ls.all ["a"]<|im_end|>')]
    path.write_text(record(True) + "\n" + record(False) + "\n")
    with pytest.raises(ValueError, match=r"t\.jsonl:2: system prompt differs"):
        ft.load_pairs(path)


def test_wrong_roles_are_rejected(tmp_path: Path) -> None:
    path = _write(tmp_path / "t.jsonl", [{"role": "user", "content": "x"}])
    with pytest.raises(ValueError, match=r"t\.jsonl:1: expected system, user, assistant"):
        ft.load_pairs(path)


def test_labels_mask_the_prompt() -> None:
    calls.clear()
    row = ft.example(chars, "ab", "cd<|im_end|>", 512)
    # Rule 9: prompt and answer are tokenized apart, with no special tokens added to either.
    assert [text for text, _ in calls] == ["ab", "cd<|im_end|>"]
    assert all(special is False for _, special in calls)
    answer = [ord(c) for c in "cd<|im_end|>"]
    assert row["input_ids"] == [ord("a"), ord("b"), *answer]
    assert row["labels"] == [-100, -100, *answer]
    assert row["attention_mask"] == [1] * len(row["input_ids"])


def test_over_length_pair_is_dropped() -> None:
    assert ft.example(chars, "abc", "de", 5) is not None
    assert ft.example(chars, "abc", "def", 5) is None


def test_parse_args_defaults() -> None:
    args = ft.parse_args([])
    assert args.base == "Qwen/Qwen2.5-Coder-0.5B-Instruct"
    assert args.revision == "ea3f2471cf1b1f0db85067f1ef93848e38e88c25"
    assert (args.epochs, args.lr, args.rank, args.alpha) == (3, 2e-4, 16, 32)
    assert (args.batch, args.max_len) == (16, 512)
    assert (args.grad_accum, args.lr_schedule, args.loss_chunk) == (1, "cosine", 32)
    assert (args.checkpointing, args.group_by_length) == (True, True)
    assert (args.subset, args.save_steps, args.resume) == (None, None, False)
    assert (args.save_strategy, args.save_total_limit) == ("no", 2)
    assert args.data == FINETUNE.parent.parent / "data" / "train.jsonl"
    assert args.out == FINETUNE.parent.parent / "outputs" / "merged"


def test_parse_args_overrides(tmp_path: Path) -> None:
    data, out = tmp_path / "d.jsonl", tmp_path / "m"
    flags = "--revision abc --rank 8 --max-len 256 --seed 7 --lr 1e-4 --epochs 1 --batch 4 --base b"
    args = ft.parse_args([*flags.split(), "--data", str(data), "--out", str(out)])
    assert (args.revision, args.rank, args.alpha, args.max_len, args.seed) == ("abc", 8, 16, 256, 7)
    assert (args.lr, args.epochs, args.batch, args.base) == (1e-4, 1, 4, "b")
    assert (args.data, args.out) == (tmp_path / "d.jsonl", tmp_path / "m")


def test_other_base_requires_an_explicit_revision(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        ft.parse_args(["--base", "other/model"])
    assert exc.value.code == 2
    error = capsys.readouterr().err
    assert "--base 'other/model' has no pinned revision; supply --revision" in error
    assert "Use --revision local for a local path" in error


def test_parse_args_speed_and_resume_overrides() -> None:
    flags = "--grad-accum 2 --lr-schedule constant --loss-chunk 8 --no-checkpointing"
    flags += " --no-group-by-length --subset 1500 --save-steps 50 --resume"
    args = ft.parse_args(flags.split())
    assert (args.grad_accum, args.lr_schedule, args.loss_chunk) == (2, "constant", 8)
    assert (args.checkpointing, args.group_by_length) == (False, False)
    assert (args.subset, args.save_steps, args.resume) == (1500, 50, True)
    assert args.save_strategy == "steps"


def test_parse_args_saves_and_keeps_epoch_checkpoints() -> None:
    args = ft.parse_args(["--save-every-epoch", "--save-total-limit", "3"])
    assert (args.save_strategy, args.save_total_limit) == ("epoch", 3)


def test_checkpoint_schedules_are_mutually_exclusive() -> None:
    with pytest.raises(SystemExit):
        ft.parse_args(["--save-every-epoch", "--save-steps", "50"])


@pytest.mark.parametrize(
    "flag", ["--batch", "--grad-accum", "--loss-chunk", "--subset", "--save-total-limit"]
)
def test_counts_must_be_positive(flag: str) -> None:
    with pytest.raises(SystemExit):
        ft.parse_args([flag, "0"])


def test_subset_covers_every_tool_evenly_and_repeats() -> None:
    tools = [json.loads(line)["meta"]["tool"] for line in TRAIN.read_text().splitlines()]
    picked = ft.subset(tools, 1500, 0)
    assert picked == ft.subset(tools, 1500, 0)
    assert picked != ft.subset(tools, 1500, 1)
    assert len(set(picked)) == 1500 and picked == sorted(picked)
    counts = Counter(tools[i] for i in picked)
    assert set(counts) == set(tools)
    assert max(counts.values()) - min(counts.values()) <= 1


def test_subset_gives_small_tools_all_they_have() -> None:
    tools = ["a"] * 10 + ["b"] * 2
    assert sorted(Counter(["a", "b"][i >= 10] for i in ft.subset(tools, 8, 0)).values()) == [2, 6]


@pytest.mark.parametrize("n", [1, 4])
def test_subset_size_must_fit(n: int) -> None:
    with pytest.raises(ValueError, match="--subset must be between 2 and 3"):
        ft.subset(["a", "b", "b"], n, 0)


def test_answer_loss_scores_only_shifted_answer_tokens() -> None:
    torch = pytest.importorskip("torch")
    # Hidden state i is one-hot on labels[i + 1], so the head is confident on each target.
    labels = torch.tensor([[-100, -100, 3, 4], [-100, 2, 1, -100]])
    hidden = torch.nn.functional.one_hot(torch.tensor([[0, 3, 4, 0], [2, 1, 0, 0]]), 10).float()
    hidden.requires_grad_()
    seen: list[Any] = []

    def head(h: Any) -> Any:
        seen.append(h.argmax(-1).tolist())
        return h * 50

    loss = ft.answer_loss(hidden, labels, head, 4, 2)
    # Targets are labels[:, 1:] where not -100, taken from hidden[:, :-1]: rows 0 and 1, in order.
    assert seen == [[3, 4], [2, 1]]
    assert loss.item() < 1e-6
    loss.backward()  # recomputes each chunk
    assert hidden.grad is not None


def test_answer_loss_without_answer_tokens_is_a_differentiable_zero() -> None:
    torch = pytest.importorskip("torch")
    hidden = torch.ones(1, 3, 4, requires_grad=True)
    loss = ft.answer_loss(hidden, torch.full((1, 3), -100), lambda h: h, 1, 32)
    loss.backward()
    assert loss.item() == 0 and hidden.grad is not None


def test_answer_loss_matches_full_cross_entropy() -> None:
    torch = pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    torch.manual_seed(0)
    config = transformers.Qwen2Config(
        vocab_size=50,
        hidden_size=16,
        intermediate_size=32,
        num_hidden_layers=2,
        num_attention_heads=2,
        num_key_value_heads=1,
    )
    model = transformers.Qwen2ForCausalLM(config)
    ids = torch.randint(0, 50, (3, 9))
    mask = torch.ones_like(ids)
    mask[2, 6:] = 0  # padding, as the collator adds
    labels = ids.clone()
    labels[:, :4] = -100  # the prompt
    labels[2, 6:] = -100
    # Two accumulated micro-batches, normalized by the answer tokens of both, as Trainer does.
    count = (labels[:, 1:] != -100).sum()
    full = model(input_ids=ids, attention_mask=mask, labels=labels, num_items_in_batch=count).loss
    chunked = sum(
        ft.answer_loss(
            model.model(input_ids=ids[s], attention_mask=mask[s]).last_hidden_state,
            labels[s],
            model.lm_head,
            count,
            3,
        )
        for s in (slice(0, 2), slice(2, 3))
    )
    assert torch.allclose(chunked, full, atol=1e-5)
    grads = torch.autograd.grad(full, model.lm_head.weight)[0]
    assert torch.allclose(torch.autograd.grad(chunked, model.lm_head.weight)[0], grads, atol=1e-6)


def test_check_set_prediction_returns_only_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    torch = pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    pytest.importorskip("peft")
    monkeypatch.setenv("ACCELERATE_USE_CPU", "true")
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    config = transformers.Qwen2Config(
        vocab_size=16,
        hidden_size=8,
        intermediate_size=16,
        num_hidden_layers=1,
        num_attention_heads=2,
        num_key_value_heads=1,
    )
    model = transformers.Qwen2ForCausalLM(config)
    monkeypatch.setattr(
        transformers.AutoModelForCausalLM, "from_pretrained", lambda *a, **kw: model
    )
    monkeypatch.setattr(transformers.AutoTokenizer, "from_pretrained", lambda *a, **kw: chars)

    class PredictionCheckedError(Exception):
        pass

    def predict(trainer: Any, **kwargs: Any) -> None:
        batch = {"input_ids": torch.tensor([[1, 2]]), "labels": torch.tensor([[-100, 2]])}
        loss, logits, labels = trainer.prediction_step(trainer.model, batch, True)
        assert torch.isfinite(loss)
        assert logits is None and labels is None
        raise PredictionCheckedError

    monkeypatch.setattr(transformers.Trainer, "train", predict)
    data = tmp_path / "train.jsonl"
    with TRAIN.open() as source:
        data.write_text(source.readline())
    with pytest.raises(PredictionCheckedError):
        ft.train(ft.parse_args(["--data", str(data), "--out", str(tmp_path / "model")]))


def test_distributed_run_is_refused_before_torch_loads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WORLD_SIZE", "2")
    monkeypatch.setitem(sys.modules, "torch", None)  # the check must come before any import
    with pytest.raises(SystemExit, match="one process on one GPU"):
        ft.train(ft.parse_args([]))


def _identity(flags: str = "", data: bytes = b"data", picked: list[int] | None = None) -> Any:
    return ft.run_identity(ft.parse_args(flags.split()), data, picked)


def test_resume_accepts_the_same_run() -> None:
    saved = json.loads(json.dumps(_identity("--subset 40", picked=[1, 2])))  # as run.json holds it
    ft.check_resume(saved, _identity("--subset 40", picked=[1, 2]))
    assert saved["target_modules"] == "all-linear" and saved["lora_dropout"] == 0.05


@pytest.mark.parametrize(
    ("current", "field"),
    [
        ({"data": b"edited"}, "data_sha256"),
        ({"picked": [1, 3]}, "subset_sha256"),
        ({"flags": "--max-len 256"}, "max_len"),
        ({"flags": "--rank 8"}, "alpha, rank"),
        ({"flags": "--revision abc"}, "revision"),
        ({"flags": "--seed 1"}, "seed"),
    ],
)
def test_resume_rejects_a_different_run(current: dict[str, Any], field: str) -> None:
    with pytest.raises(SystemExit, match=f"differs from the checkpoints' run in {field};"):
        ft.check_resume(_identity(picked=[1, 2]), _identity(**{"picked": [1, 2], **current}))


def test_new_run_writes_run_json_into_a_missing_or_empty_directory(tmp_path: Path) -> None:
    identity = _identity()
    for checkpoints in (tmp_path / "missing", tmp_path):
        ft.start_run(checkpoints, identity, resume=False, save=True)
        assert json.loads((checkpoints / "run.json").read_text()) == identity
    ft.start_run(tmp_path / "none", identity, resume=False, save=False)
    assert not (tmp_path / "none").exists()  # no --save-steps, nothing written


@pytest.mark.parametrize("leftover", ["checkpoint-100", "run.json"])
def test_new_run_refuses_a_directory_holding_another_run(tmp_path: Path, leftover: str) -> None:
    old = json.dumps(_identity(data=b"old")) if leftover == "run.json" else None
    if old is None:
        (tmp_path / leftover).mkdir()
    else:
        (tmp_path / leftover).write_text(old)
    with pytest.raises(
        SystemExit, match=r"holds another run: add --resume .* choose another --out"
    ):
        ft.start_run(tmp_path, _identity(data=b"new"), resume=False, save=True)
    assert (tmp_path / "run.json").exists() == (old is not None)
    if old is not None:
        assert (tmp_path / "run.json").read_text() == old  # never overwritten


def test_resume_checks_the_directory_run_json(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match=r"no .*run\.json"):
        ft.start_run(tmp_path, _identity(), resume=True, save=True)
    ft.start_run(tmp_path, _identity(), resume=False, save=True)
    ft.start_run(tmp_path, _identity(), resume=True, save=True)
    with pytest.raises(SystemExit, match="in data_sha256;"):
        ft.start_run(tmp_path, _identity(data=b"edited"), resume=True, save=True)


def test_dev_turns_on_epoch_saving_and_excludes_save_steps(
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = ft.parse_args(["--dev", "300"])
    assert (args.dev, args.save_strategy) == (300, "epoch")
    assert ft.parse_args([]).dev is None
    with pytest.raises(SystemExit):
        ft.parse_args(["--dev", "300", "--save-steps", "50"])
    assert "--dev saves and scores at epoch boundaries" in capsys.readouterr().err


def _rows() -> list[tuple[str, str, str]]:
    rows = []
    for tool in ("aws", "dbt", "jq"):
        for template in range(4):
            for phrasing in (
                "list the jobs in prod",
                "list jobs in prod now",
                "show me what failed",
            ):
                rows.append((tool, f"{tool}.{template}", f"{phrasing} {template}"))
    return rows


def test_dev_split_takes_one_pair_per_template_over_every_tool() -> None:
    rows = _rows()
    dev, dropped = ft.dev_split(rows, 6, seed=0)
    assert len(dev) == 6
    assert Counter(rows[i][0] for i in dev) == {"aws": 2, "dbt": 2, "jq": 2}
    assert len({rows[i][1] for i in dev}) == 6
    assert ft.dev_split(rows, 6, seed=0) == (dev, dropped)  # the seed fixes the choice
    assert not set(dev) & set(dropped)


def test_dev_split_drops_near_duplicate_training_pairs() -> None:
    rows = _rows()
    dev, dropped = ft.dev_split(rows, 3, seed=1)
    for i in dropped:
        template, request = rows[i][1], ft.words(rows[i][2])
        held = [ft.words(rows[j][2]) for j in dev if rows[j][1] == template]
        assert held and len(request & held[0]) >= 0.5 * len(request | held[0])
    kept = set(range(len(rows))) - set(dev) - set(dropped)
    for i in kept:
        for j in dev:
            if rows[i][1] == rows[j][1]:
                a, b = ft.words(rows[i][2]), ft.words(rows[j][2])
                assert len(a & b) < 0.5 * len(a | b)


@pytest.mark.parametrize("n", [2, 13])
def test_dev_split_size_must_fit(n: int) -> None:
    with pytest.raises(ValueError, match=r"--(dev|subset) must be"):
        ft.dev_split(_rows(), n, seed=0)


def test_dev_split_runs_on_the_shipped_training_data() -> None:
    records = [json.loads(line) for line in TRAIN.read_text().splitlines()]
    keys = [
        (r["meta"]["tool"], r["meta"]["template_id"], r["messages"][1]["content"]) for r in records
    ]
    dev, dropped = ft.dev_split(keys, 300, seed=0)
    assert len(dev) == 300 and len({keys[i][1] for i in dev}) == 300
    assert len(dropped) < len(records) // 10


def test_resume_tells_check_sets_apart_and_reads_old_runs() -> None:
    args = ft.parse_args(["--dev", "300"])
    with_dev = ft.run_identity(args, b"data", None, [1, 2])
    with pytest.raises(SystemExit, match="dev_sha256"):
        ft.check_resume(with_dev, ft.run_identity(args, b"data", None, [1, 3]))
    old_run = {k: v for k, v in _identity().items() if k != "dev_sha256"}
    ft.check_resume(old_run, _identity())  # saved before --dev existed


PREFS = Path(__file__).parent.parent / "training" / "data" / "prefs.jsonl"


def _pref_lines(n: int) -> list[str]:
    with PREFS.open() as f:
        return [f.readline() for _ in range(n)]


def test_shipped_prefs_load_with_both_answers_ended() -> None:
    triples = ft.load_prefs(PREFS)
    assert len(triples) == sum(1 for _ in PREFS.open())
    for _, chosen, rejected in triples[:50]:
        assert chosen.endswith(ft.END) and rejected.endswith(ft.END) and chosen != rejected


@pytest.mark.parametrize("rejected", [None, 3, "same"])
def test_prefs_need_a_different_rejected_answer(tmp_path: Path, rejected: Any) -> None:
    record = json.loads(_pref_lines(1)[0])
    record["rejected"] = record["messages"][2]["content"] if rejected == "same" else rejected
    path = tmp_path / "p.jsonl"
    path.write_text(json.dumps(record) + "\n")
    with pytest.raises(ValueError, match="needs a rejected answer"):
        ft.load_prefs(path)


def test_parse_args_prefs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    prefs = tmp_path / "p.jsonl"
    args = ft.parse_args(["--prefs", str(prefs), "--base", "sft", "--revision", "local"])
    assert (args.prefs, args.data, args.epochs, args.beta) == (prefs, prefs, 1, 0.1)
    assert ft.parse_args([]).epochs == 3
    assert ft.parse_args(["--prefs", str(prefs), "--epochs", "2", "--beta", "0.3"]).beta == 0.3
    for extra in ("--dev 10", "--subset 10"):
        with pytest.raises(SystemExit):
            ft.parse_args(["--prefs", str(prefs), *extra.split()])
    assert "--prefs" in capsys.readouterr().err


def test_dpo_loss_starts_at_log_two_and_falls_as_chosen_rises() -> None:
    torch = pytest.importorskip("torch")
    reference = torch.tensor([-5.0, -6.0, -7.0, -8.0])  # two chosen, then two rejected
    assert torch.isclose(ft.dpo_loss(reference, reference, 0.1), torch.log(torch.tensor(2.0)))
    better = reference + torch.tensor([1.0, 1.0, -1.0, -1.0])
    assert ft.dpo_loss(better, reference, 0.1) < torch.log(torch.tensor(2.0))


def test_answer_logps_sums_each_rows_answer_tokens() -> None:
    torch = pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    torch.manual_seed(0)
    config = transformers.Qwen2Config(
        vocab_size=50,
        hidden_size=16,
        intermediate_size=32,
        num_hidden_layers=1,
        num_attention_heads=2,
        num_key_value_heads=1,
    )
    model = transformers.Qwen2ForCausalLM(config)
    ids = torch.randint(0, 50, (3, 8))
    labels = ids.clone()
    labels[:, :3] = -100
    labels[1, 6:] = -100
    labels[2, :] = -100  # no answer tokens: zero
    hidden = model.model(input_ids=ids).last_hidden_state
    got = ft.answer_logps(hidden, labels, model.lm_head, 3)
    logp = torch.log_softmax(model.lm_head(hidden).float(), -1)[:, :-1]
    target = labels[:, 1:]
    keep = target != -100
    want = (logp.gather(-1, target.clamp(min=0)[..., None])[..., 0] * keep).sum(-1)
    assert torch.allclose(got, want, atol=1e-5)
    assert got[2] == 0
    count = keep.sum()
    assert torch.isclose(
        -got.sum() / count, ft.answer_loss(hidden, labels, model.lm_head, count, 3)
    )


def test_preference_stage_starts_from_the_reference_and_saves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    torch = pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    pytest.importorskip("peft")
    tokenizers = pytest.importorskip("tokenizers")
    monkeypatch.setenv("ACCELERATE_USE_CPU", "true")
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    alphabet = tokenizers.pre_tokenizers.ByteLevel.alphabet()
    vocab = {c: i for i, c in enumerate(sorted(alphabet))}
    byte_level = tokenizers.Tokenizer(tokenizers.models.BPE(vocab=vocab, merges=[]))
    byte_level.pre_tokenizer = tokenizers.pre_tokenizers.ByteLevel(add_prefix_space=False)
    byte_level.decoder = tokenizers.decoders.ByteLevel()
    tokenizer = transformers.PreTrainedTokenizerFast(tokenizer_object=byte_level)
    tokenizer.add_special_tokens({"pad_token": "<pad>"})
    torch.manual_seed(0)
    config = transformers.Qwen2Config(
        vocab_size=len(tokenizer),
        hidden_size=16,
        intermediate_size=32,
        num_hidden_layers=1,
        num_attention_heads=2,
        num_key_value_heads=1,
    )
    model = transformers.Qwen2ForCausalLM(config)
    monkeypatch.setattr(
        transformers.AutoModelForCausalLM, "from_pretrained", lambda *a, **kw: model
    )
    monkeypatch.setattr(transformers.AutoTokenizer, "from_pretrained", lambda *a, **kw: tokenizer)
    losses: list[float] = []
    dpo = ft.dpo_loss

    def recorded(policy: Any, reference: Any, beta: float) -> Any:
        loss = dpo(policy, reference, beta)
        losses.append(float(loss.detach()))
        return loss

    monkeypatch.setattr(ft, "dpo_loss", recorded)
    prefs = tmp_path / "prefs.jsonl"
    prefs.write_text("".join(_pref_lines(4)))
    out = tmp_path / "dpo"
    flags = f"--prefs {prefs} --base sft --revision local --batch 2 --max-len 8192 --lr 1e-2"
    ft.train(ft.parse_args([*flags.split(), "--out", str(out)]))
    # The adapter starts at zero, so the policy is the reference and the first loss is log 2.
    assert len(losses) == 2 and abs(losses[0] - 0.693147) < 1e-4
    assert (out / "config.json").exists()
