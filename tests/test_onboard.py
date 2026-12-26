"""The help reader and the command-table checks, on short saved samples and the committed tables."""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

TRAINING = Path(__file__).parent.parent / "training"


def _onboard() -> Any:
    spec = importlib.util.spec_from_file_location("onboard", TRAINING / "onboard.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


onboard = _onboard()
VOCABULARY = onboard.load(onboard.VOCABULARY)
TABLES = sorted(onboard.COMMANDS.glob("*.yaml"))

COBRA = """Read records.

Usage:
  box topic read TOPIC [flags]

Examples:
  -z, --not-a-flag  an example, not a flag

Flags:
  -n, --num int          Stop after this many
      --pretty string[="true"]   Indent the output
  -h, --help             help for read
  -f FILE, --file FILE   two values, a style this reader doesn't know

Use "box topic [command] --help" for more information.
"""

CLICK = """Usage: box [OPTIONS] COMMAND [ARGS]...

Options:
  --defer / --no-defer            If set, resolve unselected nodes by
                                  deferring to the manifest.
  -l, --log-level [debug|info]    How much to log.

Commands:
  topic  Work with
         topics.
  ?? no name
"""


def test_reads_cobra_flags_and_reports_the_rest() -> None:
    page = onboard.read_page(COBRA)
    assert page["flags"] == [
        {"names": ["-n", "--num"], "value": "int", "help": "Stop after this many"},
        {"names": ["--pretty"], "value": 'string[="true"]', "help": "Indent the output"},
        {"names": ["-h", "--help"], "value": None, "help": "help for read"},
    ]
    assert len(page["unparsed"]) == 1
    assert page["unparsed"][0].startswith("-f FILE, --file FILE")


def test_reads_click_flags_wrapped_help_and_commands() -> None:
    page = onboard.read_page(CLICK)
    text = "If set, resolve unselected nodes by deferring to the manifest."
    assert page["flags"] == [
        {"names": ["--defer"], "value": None, "help": text},
        {"names": ["--no-defer"], "value": None, "help": text},
        {"names": ["-l", "--log-level"], "value": "[debug|info]", "help": "How much to log."},
    ]
    assert page["commands"] == {"topic": "Work with topics."}
    assert page["unparsed"] == ["?? no name"]


CURL = """ -#, --progress-bar       Display transfer progress as a bar
     --json <data>        HTTP POST JSON
 -0, --http1.0            Use HTTP/1.0
"""


def test_reads_flags_that_no_heading_introduces() -> None:
    page = onboard.read_page(CURL)
    assert [(f["names"], f["value"]) for f in page["flags"]] == [
        (["-#", "--progress-bar"], None),
        (["--json"], "<data>"),
        (["-0", "--http1.0"], None),
    ]
    assert page["unparsed"] == []


def test_a_secret_may_come_from_the_environment() -> None:
    secret = table()
    secret["entries"][0]["base"] += ' --token "$API_TOKEN"'
    assert onboard.shape_errors(secret, VOCABULARY) == []


def test_templates_are_rebuilt_whatever_the_word_order() -> None:
    names = [{"name": "TOPIC", "default": "<topic>"}, {"name": "N", "default": 10}]
    same = {"id": "same", "body": 'box topic read -n "$N" "$TOPIC"', "vars": names}
    other = {"id": "other", "body": 'box topic read -n "$N" "$TOPIC" --pretty', "vars": names}
    assert onboard.not_rebuilt(table(), [same, other]) == ["other"]


TREE = {
    "box": {"flags": [], "unparsed": []},
    "box topic": {"flags": [], "unparsed": []},
    "box topic read": {**onboard.read_page(COBRA)},
    "box topic delete": {"flags": [{"names": ["-v"], "value": None}], "unparsed": []},
}


@pytest.mark.parametrize(
    ("command", "problem"),
    [
        ('box topic read "$TOPIC" -n "$N" --pretty', None),
        ("box topic read -hn5", None),
        ("box topic read --num=5 -- --anything", None),
        ("box topic read --bogus", "box topic read has no flag --bogus"),
        ("box topic read -hz", "box topic read has no flag -hz"),
        ("box topic read -n", "box topic read -n needs a value"),
        ("box topic raed", "box topic has no command raed"),
        ("bax topic", "bax is not this CLI"),
    ],
)
def test_unknown_words(command: str, problem: str | None) -> None:
    assert onboard.unknown_word(command, TREE) == problem


def table() -> dict[str, Any]:
    return {
        "tool": "box",
        "version": "1.0",
        "entries": [
            {
                "action": "read",
                "object": "topic",
                "base": 'box topic read "$TOPIC"',
                "parts": [{"detail": "limit", "add": '-n "$N"'}, {"detail": "one", "add": "-n 1"}],
                "values": {"TOPIC": "<topic>", "N": "10"},
            },
            {
                "action": "delete",
                "object": "topic",
                "base": 'box topic delete "$TOPIC"',
                "destructive": True,
                "values": {"TOPIC": "<topic>"},
            },
        ],
        "left_out": {},
    }


def test_variants_are_the_base_each_part_and_marked_pairs() -> None:
    entry = table()["entries"][0]
    assert [v.details for v in onboard.variants(entry)] == [(), ("limit",), ("one",)]
    entry["together"] = [["one", "limit"]]
    *_, pair = onboard.variants(entry)
    assert pair.command == 'box topic read "$TOPIC" -n "$N" -n 1'
    assert pair.values == {"TOPIC": "<topic>", "N": "10"}


def test_duplicate_keys() -> None:
    good = table()
    assert onboard.duplicate_errors(good) == []
    good["entries"][1]["action"] = "read"
    assert onboard.duplicate_errors(good) == ["2 commands share the key (box, read, topic, [])"]
    twice = table()
    twice["entries"][0]["parts"][1]["detail"] = "limit"
    assert onboard.duplicate_errors(twice) == [
        "2 commands share the key (box, read, topic, ['limit'])"
    ]


def test_destructive_marks_both_ways() -> None:
    assert onboard.destructive_marks(table()) == ([], [])
    bad = table()
    del bad["entries"][1]["destructive"]
    bad["entries"][0]["parts"][0]["destructive"] = True
    unmarked, unflagged = onboard.destructive_marks(bad)
    assert len(unmarked) == 1
    assert 'box topic delete "$TOPIC"' in unmarked[0]
    assert unflagged == ['box topic read "$TOPIC" -n "$N"']


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"destuctive": True}, "unknown fields: destuctive"),
        ({"object": "tpic"}, "object 'tpic' is not in vocabulary.yaml"),
        ({"values": {"TOPIC": "<topic>"}}, "a value never used: N"),
        ({"values": {"TOPIC": "orders", "N": "10"}}, "TOPIC=orders is a made-up default"),
        ({"together": [["limit", "gone"]]}, "together names no part: gone"),
        ({"base": 'box topic read "$TOPIC" | head'}, "more than one command"),
        ({"parts": [{"add": "-n 1"}]}, "a part has detail, add"),
    ],
)
def test_shape_errors(change: dict[str, Any], problem: str) -> None:
    bad = table()
    assert onboard.shape_errors(bad, VOCABULARY) == []
    bad["entries"][0].update(change)
    bad["entries"][1]["action"] = "erase"  # one bad entry doesn't hide the next
    errors = onboard.shape_errors(bad, VOCABULARY)
    assert any(problem in e for e in errors)
    assert any("action 'erase' is not in vocabulary.yaml" in e for e in errors)


def test_coverage_needs_a_reason_for_every_command_left_out() -> None:
    assert onboard.coverage(table(), TREE)[0] == []
    part = table()
    part["entries"].pop()
    assert onboard.coverage(part, TREE)[0] == [
        "neither in the table nor under left_out: box topic delete"
    ]
    part["left_out"] = {"box topic": "too broad", "box topic delete": "on purpose"}
    errors, lines = onboard.coverage(part, TREE)
    assert errors == ["left_out names box topic, but it leaves no command out"]
    assert lines[0] == "  commands: 2 in the CLI, 1 in the table, 1 left out"


FAKE_CLI = """#!/bin/sh
case "$*" in
  --version) echo "box version 1.0" ;;
  *no-such-flag*) echo "unknown flag"; exit 2 ;;
  "topic --help") printf 'Usage:\\n  box topic\\n\\nCommands:\\n  read  R\\n  delete  D\\n' ;;
  "secret --help") printf 'Usage:\\n  box secret\\n' ;;
  "topic read"*) printf 'Usage:\\n  box topic read\\n\\nFlags:\\n  -n, --num int  Stop\\n' ;;
  "topic delete"*) printf 'Usage:\\n  box topic delete\\n' ;;
  *) printf 'Usage:\\n  box\\n\\nCommands:\\n  topic  Topics\\n  lost  Prints nothing useful\\n' ;;
esac
"""


def test_read_then_check_a_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    exe = tmp_path / "box"
    exe.write_text(FAKE_CLI)
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setattr(onboard.nl2sh, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(onboard.nl2sh, "TOOLS", tmp_path)
    monkeypatch.setattr(onboard, "COMMANDS", tmp_path / "commands")
    template = {"id": "box.gone", "body": "box gone"}
    (tmp_path / "box.yaml").write_text(json.dumps({"binaries": ["box"], "templates": [template]}))
    drafted = tmp_path / "commands" / "box.yaml"
    drafted.parent.mkdir()

    assert onboard.read("box") == 0
    assert "unparsed: box lost: --help printed no usage line" in capsys.readouterr().out

    drafted.write_text(json.dumps(table()))
    assert onboard.check("box") == 1
    assert "neither in the table nor under left_out: box lost" in capsys.readouterr().err

    left_out = {"box lost": "its help says nothing", "box secret": "a hidden command"}
    drafted.write_text(json.dumps({**table(), "hidden": ["box secret"], "left_out": left_out}))
    assert onboard.read("box") == 0
    assert onboard.check("box") == 0
    assert "templates rebuilt: 0 of 1; not: box.gone" in capsys.readouterr().out

    exe.write_text(FAKE_CLI.replace("exit 2", "exit 0"))
    assert onboard.check("box") == 1
    assert "accepts a made-up flag" in capsys.readouterr().err


@pytest.mark.parametrize("path", TABLES, ids=lambda p: p.stem)
def test_committed_tables(path: Path) -> None:
    committed = onboard.load(path)
    assert committed["tool"] == path.stem
    assert onboard.shape_errors(copy.deepcopy(committed), VOCABULARY) == []
    assert onboard.duplicate_errors(committed) == []
    assert onboard.destructive_marks(committed)[0] == []
