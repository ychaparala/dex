#!/usr/bin/env python3
"""The pilot's answer format, and its examples as a training file.

    python pilot.py TABLES train.jsonl  # check pilot/*.jsonl, write what finetune.py reads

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
from onboard import build_line

from dex import prompt
from dex.render import PLACEHOLDER

Row = dict[str, Any]
ROWS = nl2sh.ROOT / "pilot"
ft = nl2sh.finetune_module()

# Words of a value that a request may say in another way.
SAID = {
    "1": "one|single", "2": "two|both", "10": "ten", "20": "twenty", "modified": "changed",
    "http_code": "code|status", "dev": "code|status", "null": "code|status",
    "SchedulerJob": "scheduler", "TriggererJob": "triggerer",
    "start": "beginning|earliest|oldest|scratch", "end": "latest|newest|now|last",
}  # fmt: skip
SYNTAX = {"source", "config.materialized"}  # dbt's selection methods, which nobody needs to name


def write_answer(row: Row, tables: Row) -> str:
    """The answer the model learns: values, then switches, in the table's order."""
    if row["command"] is None:
        return "?"
    command, values, switches = row["command"], row["values"], row["switches"]
    table = tables[command.split()[0]]
    build_line(table, command, values, switches)
    words = [command]
    order = [*(table["entries"][command]["parts"] | table["options"])]
    for name in (n for n in order if n in values):
        given = [values[name]] if isinstance(values[name], str) else values[name]
        words += [f"{name}={v if PLACEHOLDER.fullmatch(v) else shlex.quote(v)}" for v in given]
    return " ".join(words + [n for n in order if n in switches])


def read_answer(text: str, tables: Row) -> Row | None:
    """The command, values and switches of an answer; None for ``?``. ValueError if it's wrong."""
    if text.strip() == "?":
        return None
    words = shlex.split(text)
    table = tables.get(words[0]) if words else None
    if table is None:
        raise ValueError(f"no known tool: {text!r}")
    paths = [" ".join(words[:n]) for n in range(len(words), 0, -1)]
    command = next((p for p in paths if p in table["entries"]), "")
    values: dict[str, list[str]] = {}
    switches = []
    for word in words[len(command.split()) :]:
        name, given, value = word.partition("=")
        if given:
            values.setdefault(name, []).append(value)
        else:
            switches.append(name)
    single = {n: v[0] if len(v) == 1 else v for n, v in values.items()}
    build_line(table, command, single, switches)
    return {"command": command, "values": single, "switches": switches}


def unsaid(value: str, request: str) -> list[str]:
    """The words of a value that the request doesn't have."""
    units = re.sub(r"(\d+)[ -](ms|[smhd])(?:ec|in|our|ay|r)\w*", r"\1\2", request)
    text = " ".join([request, request.replace(" ", "_"), units])
    missing = []
    for word in re.findall(r"\w[\w.-]*", value):
        whole = rf"(?<!\d){word}(?!\d)" if word.isdigit() else re.escape(word)
        forms = [whole, *([rf"\b(?:{SAID[word]})\b"] if word in SAID else [])]
        if word not in SYNTAX and not re.search("|".join(forms), text, re.I):
            missing.append(word)
    return missing


def problems(rows: list[Row], tables: Row) -> Iterator[str]:
    """What is wrong with each row that can't be trained on."""
    seen = set()
    for row in rows:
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
        for value in row["values"].values():
            for v in [value] if isinstance(value, str) else value:
                if not PLACEHOLDER.fullmatch(v) and (words := unsaid(v, request)):
                    yield f"not in the request: {', '.join(words)}: {request}"


def chat(row: Row, tables: Row) -> Row:
    """One row as finetune.py reads it."""
    turns = (ft.COMPACT, prompt.user(row["request"]), write_answer(row, tables))
    roles = ("system", "user", "assistant")
    command = row["command"] or "?"
    return {
        "messages": [{"role": r, "content": t} for r, t in zip(roles, turns, strict=True)],
        "meta": {"tool": command.split()[0], "template_id": command},
    }


def main() -> None:
    """Check both files together, then write the training rows."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tables", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    tables = {p.stem: json.loads(p.read_text("utf-8")) for p in args.tables.glob("*.json")}
    files = [(ROWS / f"{name}.jsonl").read_text("utf-8") for name in ("train", "dev")]
    parts = [[json.loads(line) for line in text.splitlines()] for text in files]
    if errors := [*problems([row for part in parts for row in part], tables)]:
        sys.exit("\n".join(errors))
    lines = [json.dumps(chat(row, tables), ensure_ascii=False) + "\n" for row in parts[0]]
    args.out.write_text("".join(lines), encoding="utf-8")
    print(f"{len(lines)} rows -> {args.out}")


if __name__ == "__main__":
    main()
