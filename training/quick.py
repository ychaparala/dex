"""Fast development check. Keep quick.jsonl out of training and blind evaluation."""

import argparse
import json
import os
import re
import shlex
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import pilot
from nl2sh import parse_line
from v02 import prompt as v02

from dex import engine, prompt
from dex.parse import parse
from dex.table import build_line

Row = dict[str, Any]


def question(request: str, structured: bool) -> str:
    """Render the prompt for this model generation."""
    system = prompt.SYSTEM if structured else v02.SYSTEMS[False]
    return str(pilot.ft.render(system, prompt.user(request)))


def run(args: argparse.Namespace, rows: list[Row], tables: Row) -> None:
    """Load once and save one answer per request."""
    start = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp, args.answers.open("x") as out:
        model = engine.LlamaEngine(args.model, engine.default_threads(), tmp + "/http.sock")
        for row in rows:
            text, cut = model.complete(
                question(row["request"], args.structured), prompt.MAX_TOKENS, prompt.STOP
            )
            if not cut and text.strip() == "?":
                print(json.dumps("?"), file=out, flush=True)
                continue
            try:
                answer = (
                    pilot.read_answer(text, tables)
                    if args.structured
                    else parse(text, truncated=cut).line
                )
            except ValueError:
                answer = {"refused": text} if args.structured else None
            print(json.dumps(None if cut else answer), file=out, flush=True)
    print(f"Elapsed {time.monotonic() - start:.1f}s")


EXACT, TOOL, COMMAND, FLAG, EXTRA, VALUE, REFUSED = LABELS = (
    "exactly right",
    "wrong tool",
    "wrong command",
    "missing or wrong flag",
    "unasked extra flag",
    "wrong value",
    "refused by build_line or malformed",
)


def parts(line: str, flags: Row) -> tuple[list[str], Row]:
    """Group flag occurrences by name, preserving argument and per-flag order."""
    values, body = parse_line(line)
    argv = (
        re.sub(r"\$(?:\{(\w+)\}|(\w+))", lambda m: values.get(m[1] or m[2], m[0]), p)
        for p in shlex.split(body)
    )
    args: list[str] = []
    options: Row = defaultdict(list)
    for word in argv:
        name, sep, value = word.partition("=")
        if word == "--":
            args.extend(argv)
            break
        while name not in flags and word[:2] in flags:  # -xzf is -x -z -f, and -n5 is -n 5
            flag, rest = flags[word[:2]], word[2:]
            if flag["value"]:
                name, sep, value = word[:2], "=", rest
            else:
                options[flag["names"][0]].append(None)
                word = "-" + rest
                name, sep, value = word.partition("=")
        if name in flags:
            flag = flags[name]
            argument = value if sep else next(argv, None) if flag["value"] else None
            options[flag["names"][0]].append(argument)
        elif name.startswith("-"):
            options[name].append(value)
        else:
            args.append(word)
    return args, options


def compare(expected: Row, line: str, table: Row) -> str:
    """Match one accepted command using its own flags and collected parser aliases."""
    cmd = expected["command"]
    want = build_line(table, cmd, expected["values"], expected["switches"])
    commands = table["commands"]
    root = commands.get(cmd.split()[0], {}).get("flags", [])
    local = commands.get(cmd, {}).get("flags")
    if local is None:
        local = [dict(p, value=not p["switch"]) for p in table["parser"][cmd]["params"]]
    flags = {n: f for f in (*root, *local) for n in f["names"]}
    args, got = parts(line, flags)
    target, needed = parts(want.text, flags)
    end = len(cmd.split())
    for name, part in table["entries"][cmd]["parts"].items():
        if part["kind"] == "positional" and part.get("early") and name in expected["values"]:
            for words in (args, target):  # dlt pipeline NAME info: move NAME after the command
                words[end:end] = [words.pop(part["early"])] if len(words) > end else []
    actual = " ".join(args[:end])
    if actual != cmd:
        parser = table["parser"] or {}
        alias = parser.get(actual, {})
        if not alias.get("hidden") or any(alias[k] != parser[cmd][k] for k in ("params", "help")):
            return COMMAND
    if needed.keys() - got.keys():
        return FLAG
    if got.keys() - needed.keys():
        return EXTRA
    return EXACT if args[end:] == target[end:] and got == needed else VALUE


def classify(row: Row, answer: Any, tables: Row) -> str:
    """Compare both formats as commands without executing them."""
    if row["command"] is None:
        return EXACT if answer == "?" else REFUSED if answer is None else COMMAND
    tool = row["command"].split()[0]
    table = tables[tool]
    try:
        if not isinstance(answer, str):
            cmd, values, switches = answer["command"], answer["values"], answer["switches"]
            if not isinstance(values, dict) or not isinstance(switches, list):
                return REFUSED
            if cmd.split()[0] != tool:
                return TOOL
            answer = build_line(table, cmd, values, switches).text
        if shlex.split(parse_line(answer)[1])[0] != tool:
            return TOOL
        results = [compare(r, answer, table) for r in (row, *row.get("accepted", []))]
        return next(x for x in (EXACT, VALUE, EXTRA, FLAG, COMMAND) if x in results)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return REFUSED


def read(path: Path) -> list[Any]:
    """Read one JSON value per request."""
    return [json.loads(line) for line in path.read_text().splitlines()]


def score(rows: list[Row], tables: Row, args: argparse.Namespace) -> None:
    """Print a Wilson 95% interval and paired changes by row."""

    def selected(path: Path) -> list[Any]:
        saved = read(path)
        if len(saved) == len(rows):
            return saved
        if len(saved) == args.total:
            return [saved[i] for i in args.indices]
        raise ValueError(f"{path}: expected {len(rows)} or {args.total} answers, got {len(saved)}")

    def grade(answers: list[Any]) -> list[str]:
        return [classify(r, a, tables) for r, a in zip(rows, answers, strict=True)]

    answers = selected(args.answers)
    results = grade(answers)
    counts = Counter(results)
    n, z = len(rows), 1.96
    k = counts[EXACT]
    center = (k + z * z / 2) / (n + z * z)
    margin = z * (k * (1 - k / n) + z * z / 4) ** 0.5 / (n + z * z)
    print(f"{EXACT} {k}/{n} (95% CI {center - margin:.1%} to {center + margin:.1%})")
    for label in LABELS[1:]:
        print(label, counts[label])
    if args.before:
        old = grade(selected(args.before))
        fixed = sum(a != EXACT and b == EXACT for a, b in zip(old, results, strict=True))
        print("fixed", fixed, "broken", old.count(EXACT) + fixed - k)
    for i, result in enumerate(results):
        if result != EXACT:
            print(args.indices[i] + 1, result, rows[i]["request"], "=>", ascii(answers[i])[:140])


def main() -> None:
    """Run inference or score saved answers."""
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(required=True, dest="mode")
    predict = modes.add_parser("run")
    predict.add_argument("model")
    predict.add_argument("--structured", action="store_true")
    for mode in (predict, modes.add_parser("score")):
        mode.add_argument("answers", type=Path)
        mode.add_argument("--before", type=Path)
        mode.add_argument("--tools", nargs="+", help="tools to include, in dataset order")
    args = parser.parse_args()
    rows = read(Path(__file__).with_suffix(".jsonl"))
    labels = [r.get("tool") or r["command"].split()[0] for r in rows]
    tools = args.tools or list(dict.fromkeys(labels))
    if unknown := set(tools) - set(labels):
        parser.error(f"unknown tools: {sorted(unknown)}")
    args.total = len(rows)
    args.indices = [i for i, tool in enumerate(labels) if tool in tools]
    rows = [rows[i] for i in args.indices]
    root = Path(os.environ.get("QUICK_TABLES", "."))
    built, pages = pilot.by_program(root), pilot.by_program(root / "help", "commands")
    tables = {name: table | pages[name] for name, table in built.items() if name in pages}
    if args.mode == "run":
        run(args, rows, tables)
    score(rows, tables, args)


if __name__ == "__main__":
    main()
