"""Name the subcommand or flag a line uses that the CLI doesn't have.

``flags/<binary>.json`` holds each covered CLI's subcommand paths and flags, the union of its
pinned snapshots, written by ``python training/nl2sh.py flags`` (docs/designs/known-flags.md).
The line is split as a string with parse's tokenizer and never run. cli imports this module
only after the model has answered and the body is off-template, and only the tables of the
tools the line invokes are read.
"""

from __future__ import annotations

import functools
import json
import os

from dex import parse

_DIR = os.path.join(os.path.dirname(__file__), "flags")
# The binary and three subcommands: the snapshots stop there, so a deeper word may be a subcommand.
_OPEN_DEPTH = 4


class _Table:
    def __init__(self, versions: list[str], every: list[str], paths: dict[str, list[str]]) -> None:
        self.versions = versions
        self.every = frozenset(every)
        self.paths = paths
        self.children: dict[str, set[str]] = {}
        for path in self.paths:
            parent, _, word = path.rpartition(" ")
            if parent:
                self.children.setdefault(parent, set()).add(word)


@functools.cache
def _table(binary: str) -> _Table | None:
    """Return a covered binary's table, read once per process; None if uncovered or unreadable."""
    if not binary.isidentifier():  # a file name, never a path
        return None
    try:
        with open(os.path.join(_DIR, f"{binary}.json"), encoding="utf-8") as f:
            return _Table(**json.load(f))
    except (OSError, ValueError, TypeError):  # missing or malformed: no line, no traceback
        return None


def _problem(words: list[str]) -> str | None:
    """Describe what one simple command uses that its CLI's table lacks, or None."""
    while words and "=" in words[0] and not words[0].startswith("-"):
        words = words[1:]  # assignments before the command
    table = _table(words[0]) if words else None
    if table is None:
        return None
    path, i = words[0], 1
    if i < len(words) and words[i].startswith("-"):
        return None  # an option before the subcommand path: which words are its values is unknown
    while i < len(words) and not words[i].startswith("-") and f"{path} {words[i]}" in table.paths:
        path, i = f"{path} {words[i]}", i + 1
    where = f"dex's {words[0]} {'/'.join(table.versions)} table has no"
    sub = path.partition(" ")[2]
    if (
        i < len(words)
        and not words[i].startswith("-")
        and len(path.split()) < _OPEN_DEPTH
        and path in table.children
    ):
        return f"{where} subcommand {words[i]}" + (f" for {sub}" if sub else "")
    known = table.every.union(table.paths[path])
    missing = []
    for word in words[i:]:
        if word == "--":
            break  # the end of options: every word after it is positional
        flag = word.split("=", 1)[0]
        if (
            not flag.startswith("-")
            or flag in ("-", "--")
            or (not flag.startswith("--") and len(flag) > 2)
        ):
            continue  # a positional, or a cluster like -xvf
        if flag not in known and flag not in missing:
            missing.append(flag)
    if not missing:
        return None
    return f"{where} {' or '.join(missing)} for {sub}"  # a flag before any subcommand returned


def problem(line: str) -> str | None:
    """Return the first subcommand or flag in the line that a covered CLI lacks, or None."""
    try:
        commands = parse._commands(line)
    except ValueError:
        return None
    return next((p for words in commands if (p := _problem(words))), None)
