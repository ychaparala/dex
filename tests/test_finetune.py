"""The fine-tuning script's data loading and tokenization, without torch."""

from __future__ import annotations

import importlib.util
import json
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
    assert p + t == prompt.render(messages[1]["content"]) + messages[2]["content"] + "<|im_end|>"
    assert p == prompt.render(messages[1]["content"])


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
    assert args.revision == "main"
    assert (args.epochs, args.lr, args.rank, args.alpha) == (3, 2e-4, 16, 32)
    assert (args.batch, args.max_len) == (16, 512)
    assert args.data == FINETUNE.parent.parent / "data" / "train.jsonl"
    assert args.out == FINETUNE.parent.parent / "outputs" / "merged"


def test_parse_args_overrides(tmp_path: Path) -> None:
    data, out = tmp_path / "d.jsonl", tmp_path / "m"
    flags = "--revision abc --rank 8 --max-len 256 --seed 7 --lr 1e-4 --epochs 1 --batch 4 --base b"
    args = ft.parse_args([*flags.split(), "--data", str(data), "--out", str(out)])
    assert (args.revision, args.rank, args.alpha, args.max_len, args.seed) == ("abc", 8, 16, 256, 7)
    assert (args.lr, args.epochs, args.batch, args.base) == (1e-4, 1, 4, "b")
    assert (args.data, args.out) == (tmp_path / "d.jsonl", tmp_path / "m")
