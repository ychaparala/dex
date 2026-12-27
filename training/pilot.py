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
from onboard import build_line

from dex import prompt
from dex.render import PLACEHOLDER

Row = dict[str, Any]
ROWS = nl2sh.ROOT / "pilot"
ft = nl2sh.finetune_module()

# Words of a value that a request may say in another way.
SAID = {
    "1": "one|single|first line|first field|first match|last|latest|most recent",
    "2": "two|both", "3": "three", "7": "week", "10": "ten",
    "20": "twenty", "60": "hour", "modified": "changed",
    "http_code": "code|status", "dev": "code|status|end up",
    "null": "code|status|end up",
    "SchedulerJob": "scheduler", "TriggererJob": "triggerer",
    "active": "still going", "HEAD": "last|latest|commits", "ago": "last|past",
    "print.key=true": "keys?", "print.timestamp=true": "timestamps?",
    "print.headers=true": "headers?",
    "-1": "since", "%{url_effective}": "end up", "unit_test": "tests", "dag_id": "dag names",
    "NEWLINE_DELIMITED_JSON": "newline delimited json",
    "workflowtemplate": "workflow template", "cronwf": "cron workflow",
    "committerdate": "commit date", "creatordate": "creator date",
    "start": "beginning|earliest|oldest|scratch", "end": "latest|newest|now|last",
}  # fmt: skip
# SQL's own words and psql's and sqlite3's commands, which a request needn't have when an argument
# holds a query.
QUERY = re.compile(
    r"(?:.*_)?(?:SQL|QUERY|QUERY_STRING|QUERIES|EXECUTE|COMMAND|INLINE|CMD|WHERE|(?:AFTER|BEFORE)_INSERT)"
)
STATEMENT = re.compile(
    r"\s*(?:select|with|insert|update|delete|create|drop|alter|show|describe|explain|copy|merge"
    r"|truncate|call|msck|source|summarize|from|\\\w+|\.\w+)(?:\s|$)",
    re.I,
)
SQL = set(
    re.findall(
        r"\w+",
        """
        select from where group by order limit offset having as on in is not null and or like ilike
        between distinct join left right inner outer full cross using union all case when then else
        end with asc desc insert into values update set delete create replace drop alter add table
        view schema database column if exists show tables schemas databases columns describe explain
        analyze copy to truncate merge matched call msck repair partitions partition over count sum
        avg min max round coalesce cast date interval current_date current_timestamp now true false
        catalogs summarize source read dump main users index indexes import backup functions explain
        format triggers processlist d dt dn du l dv di df
        """,
    )
)
# Words a value's own notation needs, which nobody has to say: dbt's selection methods, then aws's
# filters, files and structures, and the schemes of buckets.
SYNTAX = {
    "source", "config.materialized",
    "Name", "Values", "instance-state-name", "vpc-id", "file", "fileb", "Database",
    "OutputLocation", "s3", "gs",
}  # fmt: skip


def by_program(folder: Path, key: str = "entries") -> Row:
    """Each file of a folder, under the first words of its commands: some hold several programs."""
    files = [json.loads(p.read_text("utf-8")) for p in sorted(folder.glob("*.json"))]
    return {command.split()[0]: file for file in files for command in file[key]}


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


# the same for a jq or yq filter
FILTER = set(
    re.findall(
        r"\w+",
        """
        length keys select map sort sort_by group_by unique unique_by min max min_by max_by add del
        has contains test startswith endswith not and or empty join split tostring tonumber type
        first last limit flatten reverse any all to_entries from_entries with_entries key value null
        true false if then else end env index inside ascii_downcase ascii_upcase ltrimstr gsub sub
        input inputs csv tsv json style tag line
        """,
    )
)


def unsaid(value: str, request: str, name: str = "") -> list[str]:
    """The words of a value that the request doesn't have, besides SQL's own in a query."""
    known = SYNTAX | (SQL if QUERY.fullmatch(name) and STATEMENT.match(value) else set())
    known = known | (FILTER if name == "FILTER" else set())
    units = re.sub(r"(\d+)[ -](ms|[smhd])(?:ec|in|our|ay|r)\w*", r"\1\2", request)
    units += " " + re.sub(r"(?i)(\d+) ([kmgt])b\b", r"\1\2", request)  # 100 MB is 100M
    text = " ".join([request, request.replace(" ", "_"), units])
    missing = []
    value = re.sub(r"<[a-z0-9-]+>", "", value)  # a placeholder within a value
    if name == "SCRIPT":  # sed's own letters: s/old/new/g, 5,10p
        value = re.sub(r"^s(?=\W)|(?<=\W)g$|[pd]$", "", value)
    for word in [value] if value in SAID else re.findall(r"\w[\w.-]*", value):
        whole = rf"(?<!\d){word}(?!\d)" if word.isdigit() else re.escape(word)
        forms = [whole, *([rf"\b(?:{SAID[word]})\b"] if word in SAID else [])]
        if not {word, word.lower()} & known and not re.search("|".join(forms), text, re.I):
            missing.append(word)
    return missing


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
    turns = (ft.COMPACT, prompt.user(row["request"]), write_answer(row, tables))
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
