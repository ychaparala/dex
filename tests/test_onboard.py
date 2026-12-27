"""The help reader and the command-table checks, on short saved samples and the committed tables."""

from __future__ import annotations

import importlib.util
import json
import subprocess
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
      --loose Loose words one space after a flag are no value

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
    assert page["unparsed"] == [
        "-z, --not-a-flag  an example, not a flag",
        "--loose Loose words one space after a flag are no value",
    ]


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


WRAPPED = """Usage: pip <command> [options]

Commands:
  check       Verify installed packages have compatible
dependencies.
  config      Manage configuration.
  index       Inspect information available from package
              indexes.

General Options:
  -r, --requirement <file>  Install from the file. See
                            --constraint too.
    --valid                 Sits between the two columns
"""

ARGPARSE = """usage: box [-h] [-f FILE] {json,yaml} {build,bare} ...

positional arguments:
  {json,yaml}           a plain choice, not a command
  {build,bare}
    build               Build it

options:
  -h, --help            show this help message and exit
  -f FILE, --file FILE  two values
"""


def test_reads_past_a_description_wrapped_to_the_first_column() -> None:
    page = onboard.read_page(WRAPPED)
    assert page["commands"] == {
        "check": "Verify installed packages have compatible dependencies.",
        "config": "Manage configuration.",
        "index": "Inspect information available from package indexes.",
    }
    assert [f["names"] for f in page["flags"]] == [["-r", "--requirement"], ["--valid"]]
    assert page["flags"][0]["help"] == "Install from the file. See --constraint too."
    assert page["unparsed"] == []


def test_reports_a_flag_indented_past_the_descriptions() -> None:
    page = onboard.read_page("Flags:\n  -x  hi\n        --valid  another\n")
    assert page["flags"] == [{"names": ["-x"], "value": None, "help": "hi"}]
    assert page["unparsed"] == ["--valid  another"]


def test_reads_argparse_flags_and_subcommands() -> None:
    page = onboard.read_page(ARGPARSE)
    assert page["commands"] == {"build": "Build it", "bare": ""}
    assert page["flags"][1] == {"names": ["-f", "--file"], "value": "FILE", "help": "two values"}


def test_reports_what_looks_like_a_flag_or_command_under_no_list() -> None:
    page = onboard.read_page(
        "Usage: box\n\nCompute\n  clusters  Manage clusters\n  --lost  A flag\n  --all  Known\n"
        "\nOptions:\n  --all  All\n"
    )
    assert page["unparsed"] == ["clusters  Manage clusters", "--lost  A flag"]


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
    assert errors_of(secret) == ""


def test_templates_are_rebuilt_word_for_word() -> None:
    names = [{"name": "TOPIC", "default": "<topic>"}, {"name": "N", "default": 10}]
    same = {"id": "same", "body": 'box topic read "$TOPIC"  -n "$N"', "vars": names}
    other = {"id": "other", "body": 'box topic read -n "$N" "$TOPIC"', "vars": names}
    assert onboard.not_rebuilt(table(), [same, other]) == ["other"]


def command(flags: list[dict[str, Any]], **more: Any) -> dict[str, Any]:
    return {"flags": flags, "unparsed": [], "group": False, **more}


GROUP_FLAG = {"names": ["-g", "--group"], "value": "string", "help": "(incompatible with -n)"}
HEADER_FLAG = {"names": ["-H"], "value": "string", "help": "A header (repeatable)"}
TREE = {
    "box": command([], group=True),
    "box topic": command([], group=True),
    "box topic read": command([*onboard.read_page(COBRA)["flags"], GROUP_FLAG, HEADER_FLAG]),
    "box topic delete": command([{"names": ["-v"], "value": None, "help": ""}]),
    "box topic broken": command([], failed="--help exited with 3"),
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
        ("box topic -- delete", "box topic has no command --"),
        ("box topic read --help=5", "box topic read --help takes no value"),
        ("box topic broken", "box topic broken: --help exited with 3"),
        ("box topic read -g a", None),
        (
            "box topic read -g a --num 5",
            "box topic read --group is incompatible with -n, says its help",
        ),
        ("box topic read --pretty -hn5", None),
        (
            "box topic read -n 1 --num 2",
            "box topic read --num is given twice, and its help doesn't say it repeats",
        ),
        ("box topic read -H a:1 -H b:2", None),
    ],
)
def test_help_errors_of_a_command(command: str, problem: str | None) -> None:
    assert onboard.help_error(command, TREE) == problem


def table() -> dict[str, Any]:
    return {
        "tool": "box",
        "version": "1.0",
        "entries": [
            {
                "action": "read",
                "object": "topic",
                "purpose": "Print the records of a topic.",
                "base": 'box topic read "$TOPIC"',
                "parts": {"N": {"add": '-n "$N"'}, "pretty": {"add": "--pretty"}},
                "values": {"TOPIC": "<topic>", "N": "10"},
            },
            {
                "action": "delete",
                "object": "topic",
                "purpose": "Remove a topic.",
                "base": 'box topic delete "$TOPIC"',
                "destructive": True,
                "values": {"TOPIC": "<topic>"},
            },
        ],
        "left_out": {},
    }


def test_variants_are_the_base_each_part_and_the_pairs_not_kept_apart() -> None:
    entry = table()["entries"][0]
    base = 'box topic read "$TOPIC"'
    both = [base, f'{base} -n "$N"', f"{base} --pretty", f'{base} -n "$N" --pretty']
    assert [v.command for v in onboard.variants(entry)] == both
    assert [list(v.values) for v in onboard.variants(entry)][:2] == [["TOPIC"], ["TOPIC", "N"]]
    entry["apart"] = [["pretty", "N"]]
    assert [v.command for v in onboard.variants(entry)] == both[:3]


def test_list_shows_no_command(box: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (box / "commands" / "box.yaml").write_text(json.dumps(table()))
    assert onboard.list_entries("box") == 0
    assert capsys.readouterr().out == (
        "read topic: Print the records of a topic.\n  values: TOPIC, N\n  options: pretty\n"
        "delete topic: Remove a topic.\n  values: TOPIC\n  options: \n"
    )


def errors_of(bad: Any, tool: str = "box") -> str:
    return "\n".join(onboard.table_errors(bad, tool, VOCABULARY))


def test_duplicate_keys() -> None:
    assert errors_of(table()) == ""
    same = table()
    same["entries"][1]["action"] = "read"
    assert errors_of(same) == "2 entries are called read topic"


def test_destructive_marks_both_ways() -> None:
    assert onboard.destructive_marks(table()) == ([], [])
    bad = table()
    del bad["entries"][1]["destructive"]
    bad["entries"][0]["parts"]["N"]["destructive"] = True
    unmarked, unflagged = onboard.destructive_marks(bad)
    assert len(unmarked) == 1
    assert 'box topic delete "$TOPIC"' in unmarked[0]
    limited = 'box topic read "$TOPIC" -n "$N"'
    assert unflagged == [limited, f"{limited} --pretty"]


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"destuctive": True}, "unknown field destuctive"),
        ({"destructive": "false"}, "destructive must be true or false"),
        ({"action": "delete"}, "a delete must be marked destructive"),
        ({"action": "reset", "destructive": False}, "a reset must be marked destructive"),
        ({"object": "tpic"}, "object 'tpic' is not in vocabulary.yaml"),
        ({"values": {"TOPIC": "<topic>"}}, "a value never used: N"),
        ({"values": {"TOPIC": "orders", "N": "10"}}, "TOPIC=orders is a made-up default"),
        ({"values": {"TOPIC": "<a>$(id)", "N": "10"}}, "process substitution in TOPIC"),
        ({"purpose": ""}, "purpose must be text"),
        ({"purpose": "Read.\n--num 5"}, "purpose must be one line"),
        ({"parts": {True: {"add": "-v"}}}, "without a dash first: True"),
        ({"parts": {"": {"add": "-v"}}}, "without a dash first: ''"),
        ({"parts": {"--verbose": {"add": "-v"}}}, "without a dash first: '--verbose'"),
        ({"apart": [["N", "gone"]]}, "apart must be lists of this entry's parts"),
        ({"apart": [[{}]]}, "apart must be lists of this entry's parts"),
        ({"apart": ["N"]}, "apart must be lists of this entry's parts"),
        ({"parts": {"one": {}}}, "part one: no add"),
        ({"parts": {"one": "-n 1"}}, "part one: not a mapping"),
        ({"parts": {"one": {"add": "-n 1", "destructive": "no"}}}, "must be true or false"),
        ({"parts": {"limit": {"add": '-n "$N"'}}}, "part limit must be called after the one value"),
        ({"parts": {"N": {"add": "-n 1"}}}, "part N must be called after the one value"),
        ({"parts": {"TOPIC": {"add": '-t "$TOPIC"'}}}, "part TOPIC must be called after the one"),
        ({"parts": None}, "parts must be a mapping"),
        ({"base": " "}, "base must be text"),
        ({"base": 'box topic read "$TOPIC" | head'}, "a pipe, a redirect or a second command"),
        ({"base": 'box topic read "$TOPIC" > f'}, "a pipe, a redirect or a second command"),
        ({"base": 'box topic read "$TOPIC" & id'}, "a pipe, a redirect or a second command"),
        ({"base": 'box topic read "$TOPIC"; id'}, "a pipe, a redirect or a second command"),
        ({"base": 'box topic read "$TOPIC" "$(id)"'}, "a command or process substitution"),
        ({"base": 'box topic read "$TOPIC" `id`'}, "a command or process substitution"),
        ({"base": 'box topic read "$TOPIC" <(id)'}, "a command or process substitution"),
        ({"base": 'box topic read "$TOPIC'}, "an unmatched quote"),
    ],
)
def test_entry_errors(change: dict[str, Any], problem: str) -> None:
    bad = table()
    bad["entries"][0].update(change)
    bad["entries"][1]["action"] = "erase"  # one bad entry doesn't hide the next
    assert problem in errors_of(bad)
    assert "action 'erase' is not in vocabulary.yaml" in errors_of(bad)


@pytest.mark.parametrize(
    ("bad", "problem"),
    [
        (None, "the table is not a mapping"),
        ({}, "no entries"),
        ({**table(), "tool": "bax"}, "the table says it is for bax, not box"),
        ({**table(), "version": 1.0}, "version must be text"),
        ({**table(), "entries": []}, "the table has no entries"),
        ({**table(), "entries": ["box"]}, "entry 1 (None): not a mapping"),
        ({**table(), "left_out": {"box lost": ""}}, "left_out gives no reason for box lost"),
        ({**table(), "left_out": {"box lost": None}}, "left_out gives no reason for box lost"),
        ({**table(), "help": "-c run"}, "help takes simple words, not '-c'"),
        ({**table(), "help": ["all"]}, "help must be text"),
        ({**table(), "hidden": [123]}, "hidden must list command names as text"),
        ({**table(), "hidden": [""]}, "hidden must list command names as text"),
        ({**table(), "hidden": ["box topic --run"]}, "hidden takes simple words, not '--run'"),
        ({**table(), "hidden": ["box $(id)"]}, "hidden takes simple words, not '$(id)'"),
    ],
)
def test_table_errors(bad: Any, problem: str) -> None:
    assert problem in errors_of(bad)


def test_coverage_needs_a_reason_for_every_command_left_out() -> None:
    whole = {**table(), "left_out": {"box topic broken": "its help fails"}}
    assert onboard.coverage(whole, TREE)[0] == []
    whole["entries"].pop()
    assert onboard.coverage(whole, TREE)[0] == [
        "neither in the table nor under left_out: box topic delete"
    ]
    whole["left_out"] |= {"box topic": "too broad", "box topic delete": "on purpose"}
    errors, lines = onboard.coverage(whole, TREE)
    assert errors == ["left_out names box topic, but it leaves no command out"]
    assert lines[0] == "  commands: 3 in the CLI, 1 in the table, 2 left out"


# Writes down how it was called, so a test can prove that nothing drafted was passed to it.
FAKE_CLI = r"""#!/bin/sh
echo "$*" >> "${0}.log"
case "$*" in
  --version) echo "box version 1.0" ;;
  "topic --help") printf 'Usage:\n  box topic\n\nCommands:\n  read  R\n  delete  D\n' ;;
  "secret --help") printf 'Usage:\n  box secret\n' ;;
  "topic read --help") printf 'Usage:\n  box topic read\n\nFlags:\n  -n, --num int  Stop\n'
    printf '  --pretty  Indent\n' ;;
  "topic delete --help") printf 'Usage:\n  box topic delete\n' ;;
  "lost --help") echo "boom"; exit 3 ;;
  --help) printf 'Usage:\n  box\n\nCommands:\n  topic  Topics\n  lost  Fails\n' ;;
  *) echo "ACTED" ;;
esac
"""


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder with the fake CLI, its config and room for its table."""
    exe = tmp_path / "box"
    exe.write_text(FAKE_CLI)
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setattr(onboard.nl2sh, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(onboard.nl2sh, "TOOLS", tmp_path)
    monkeypatch.setattr(onboard, "COMMANDS", tmp_path / "commands")
    template = {"id": "box.gone", "body": "box gone"}
    (tmp_path / "box.yaml").write_text(json.dumps({"binaries": ["box"], "templates": [template]}))
    (tmp_path / "commands").mkdir()
    return tmp_path


def test_read_then_check_a_cli(box: Path, capsys: pytest.CaptureFixture[str]) -> None:
    drafted = box / "commands" / "box.yaml"
    assert onboard.read("box") == 0
    assert "failed: box lost: --help exited with 3" in capsys.readouterr().out

    drafted.write_text(json.dumps(table()))
    assert onboard.check("box") == 1
    assert "neither in the table nor under left_out: box lost" in capsys.readouterr().err

    left_out = {"box lost": "its help fails", "box secret": "a hidden command"}
    good = {**table(), "hidden": ["box secret"], "left_out": left_out}
    # no parser for this CLI, so the operand after -- is only read, never run
    good["entries"][0]["base"] = 'box topic read -- "$TOPIC"'
    good["entries"][0]["parts"] = {}
    good["entries"][0]["values"] = {"TOPIC": "<topic>"}
    drafted.write_text(json.dumps(good))
    assert onboard.check("box") == 1
    assert "hidden command box secret has no help" in capsys.readouterr().err
    assert onboard.read("box") == 0
    assert onboard.check("box") == 0
    out = capsys.readouterr().out
    assert "checked against: the CLI's help only, not a parser" in out
    assert "commands whose help failed: 1" in out
    assert "templates rebuilt: 0 of 1; not: box.gone" in out

    calls = set((box / "box.log").read_text().splitlines())
    assert all(call == "--version" or call.endswith("--help") for call in calls)
    assert not any("topic>" in call or "example" in call for call in calls)


@pytest.mark.parametrize(
    ("draft", "problem"),
    [
        ({"hidden": ["box lost"]}, "box lost: --help exited with 3"),
        ({"hidden": ["box topic read x"]}, "it is not under a command with subcommands"),
        ({"help": "-c id"}, "help takes simple words"),
        ({"hidden": ["box -c id"]}, "hidden takes simple words"),
    ],
)
def test_a_draft_cannot_steer_read(
    box: Path, capsys: pytest.CaptureFixture[str], draft: dict[str, Any], problem: str
) -> None:
    (box / "commands" / "box.yaml").write_text(json.dumps(draft))
    try:
        assert onboard.read("box") == 1
        assert problem in capsys.readouterr().err
    except SystemExit as stopped:
        assert problem in str(stopped)
        assert not (box / "box.log").exists()
    else:
        assert "x --help" not in (box / "box.log").read_text()


def test_check_says_whether_the_parser_ran(
    box: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(onboard.nl2sh, "OFFLINE_PARSERS", {"box"})
    monkeypatch.setattr(onboard, "parser_errors", lambda *_: [])
    drafted = box / "commands" / "box.yaml"
    drafted.write_text(json.dumps(table()))
    assert onboard.read("box") == 0
    assert onboard.check("box") == 1  # box lost is not left out
    assert "its own parser did not run, because earlier checks failed" in capsys.readouterr().out
    drafted.write_text(json.dumps({**table(), "left_out": {"box lost": "its help fails"}}))
    assert onboard.check("box") == 0
    assert "checked against: the CLI's help and its own parser\n" in capsys.readouterr().out


def test_parsers_do_not_inherit_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MY_TOKEN", "secret")
    given = []

    def run(*_: Any, env: dict[str, str], **__: Any) -> Any:
        given.append(env)
        return subprocess.CompletedProcess([], 0, "OK\n", "")

    monkeypatch.setattr(onboard.nl2sh.subprocess, "run", run)
    val = onboard.nl2sh.Validators(None, True)
    assert val.bash_syntax("true") is None
    assert val.airflow("/env/bin/airflow", ["airflow", "version"]) == ("ok", None)
    assert val.click_like("dbt", "/env/bin/dbt", ["dbt", "run"]) == ("ok", None)
    assert len(given) == 3
    assert not any("MY_TOKEN" in env for env in given)


def test_a_draft_never_reaches_bash(box: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(onboard.nl2sh, "words_of", lambda *_: pytest.fail("ran bash eval"))
    monkeypatch.setattr(onboard.nl2sh, "HELP_PARSE_BINS", {"box"})
    val = onboard.nl2sh.Validators(None, True)
    every = [v for e in table()["entries"] for v in onboard.variants(e)]
    (box / "box").write_text(FAKE_CLI.replace('read --help")', 'read --help"*)'))
    assert onboard.parser_errors(every[:1], str(box / "box"), val) == []


@pytest.mark.parametrize("path", TABLES, ids=lambda p: p.stem)
def test_committed_tables(path: Path) -> None:
    committed = onboard.load(path)
    assert onboard.table_errors(committed, path.stem, VOCABULARY) == []
    assert onboard.destructive_marks(committed)[0] == []
    # a reader of `list` must not see flags or variables
    assert not [e for e in committed["entries"] if " -" in e["purpose"] or "$" in e["purpose"]]
