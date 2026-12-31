from __future__ import annotations

import json
from pathlib import Path

import pilot

from dex import prompt


def test_the_prompt_is_the_trained_one() -> None:
    """The bytes the model was trained with. They change only with the model."""
    assert prompt.render(prompt.user("  peek at sales.parquet ")) == (
        "<|im_start|>system\n"
        "Turn the request into one command: its path, NAME=value for each value, then switches. "
        "If it's unclear or one command can't do it, answer ?<|im_end|>\n"
        "<|im_start|>user\n<request>\npeek at sales.parquet\n</request><|im_end|>\n"
        "<|im_start|>assistant\n"
    )


def test_training_and_dex_render_the_same_prompt(tmp_path: Path) -> None:
    requests = [row["request"] for row in pilot.rows("dev")]
    rows = [{"request": r, "command": None, "values": {}, "switches": []} for r in requests]
    path = tmp_path / "train.jsonl"
    path.write_text("".join(json.dumps(pilot.chat(row, {})) + "\n" for row in rows))
    trained = [text for text, _ in pilot.ft.load_pairs(path)]
    assert trained == [prompt.render(prompt.user(r)) for r in requests]
    assert len(trained) > 100
