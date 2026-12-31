#!/usr/bin/env python3
"""The pilot's answer format, and its examples as a training file.

    python pilot.py TABLES train.jsonl  # check pilot/*.jsonl, write train*.jsonl for finetune.py

An answer is one line: ``rpk topic consume TOPIC=orders NUM=10 print-control-records``, or ``?``
for a request that is unclear or that no single command can do. TABLES is the folder with
the command tables onboard.py generates.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nl2sh

from dex import prompt, table
from dex.render import PLACEHOLDER
from dex.table import build_line, unsaid

Row = dict[str, Any]
ROWS = nl2sh.ROOT / "pilot"
ft = nl2sh.finetune_module()


def by_program(folder: Path, key: str = "entries") -> Row:
    """Each file of a folder, under the first words of its commands: some hold several programs."""
    files = [json.loads(p.read_text("utf-8")) for p in sorted(folder.glob("*.json"))]
    return {command.split()[0]: file for file in files for command in file[key]}


def write_answer(row: Row, tables: Row) -> str:
    """The answer the model learns: values, then switches, in the table's order."""
    if row["command"] is None:
        return "?"
    command, values, switches = row["command"], row["values"], row["switches"]
    found = tables[command.split()[0]]
    build_line(found, command, values, switches)
    words = [command]
    order = [*(found["entries"][command]["parts"] | found["options"])]
    for name in (n for n in order if n in values):
        given = [values[name]] if isinstance(values[name], str) else values[name]
        words += [f"{name}={v if PLACEHOLDER.fullmatch(v) else shlex.quote(v)}" for v in given]
    return " ".join(words + [n for n in order if n in switches])


def read_answer(text: str, tables: Row) -> Row | None:
    """The command, values and switches of an answer; None for ``?``. ValueError if it's wrong."""
    answer = table.read_answer(text, tables.get)
    if answer is None:
        return None
    found, command, values, switches = answer
    build_line(found, command, values, switches)
    return {"command": command, "values": values, "switches": switches}


def problems(examples: list[Row], tables: Row) -> Iterator[str]:
    """What is wrong with each row that can't be trained on."""
    seen = set()
    for row in examples:
        request = row["request"]
        key = " ".join(re.findall(r"\w+|[^\w\s.,!?]", request.lower()))
        if key in seen:
            yield f"duplicate: {request}"
        seen.add(key)
        try:
            back = read_answer(write_answer(row, tables), tables)
            if (back or {"command": None, "values": {}, "switches": []}) != {
                k: v for k, v in row.items() if k != "request"
            }:
                yield f"doesn't read back the same: {request}"
        except (KeyError, ValueError) as e:
            yield f"{e}: {request}"
        for name, value in row["values"].items():
            for v in [value] if isinstance(value, str) else value:
                if not PLACEHOLDER.fullmatch(v) and (words := unsaid(v, request, name)):
                    yield f"not in the request: {', '.join(words)}: {request}"


def chat(row: Row, tables: Row) -> Row:
    """One row as finetune.py reads it."""
    turns = (prompt.SYSTEM, prompt.user(row["request"]), write_answer(row, tables))
    roles = ("system", "user", "assistant")
    command = row["command"] or "?"
    return {
        "messages": [{"role": r, "content": t} for r, t in zip(roles, turns, strict=True)],
        "meta": {"tool": command.split()[0], "template_id": command},
    }


def rows(part: str) -> list[Row]:
    """The rows of one part, train or dev, from all its files."""
    texts = [p.read_text("utf-8") for p in sorted(ROWS.glob(f"{part}*.jsonl"))]
    return [json.loads(line) for text in texts for line in text.splitlines()]


def main() -> None:
    """Check both parts together, then write the training rows."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tables", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    tables, train = by_program(args.tables), rows("train")
    if errors := [*problems(train + rows("dev"), tables)]:
        sys.exit("\n".join(errors))
    lines = [json.dumps(chat(row, tables), ensure_ascii=False) + "\n" for row in train]
    args.out.write_text("".join(lines), encoding="utf-8")
    print(f"{len(lines)} rows -> {args.out}")


if __name__ == "__main__":
    main()
