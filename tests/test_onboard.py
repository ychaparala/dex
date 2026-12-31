"""The help reader and the table generator, on short samples, and the committed corrections."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from itertools import permutations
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
CORRECTIONS = sorted(onboard.COMMANDS.glob("*.yaml"))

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


def test_reads_negated_flags_equals_signs_and_no_flag_from_prose() -> None:
    page = onboard.read_page(
        "Both flags accept values in these formats:\n    -dur  a duration\n\nOptions (all):\n"
        "  --[no-]color  Color\n  --wait, --no-wait  Wait\n  --out=FILE  Where\n"
    )
    assert [f["names"] for f in page["flags"]] == [
        ["--color"],
        ["--no-color"],
        ["--wait"],
        ["--no-wait"],
        ["--out"],
    ]
    assert page["flags"][-1]["equals"] is True
    assert page["unparsed"] == ["-dur  a duration"]


def test_usage_forms_and_the_first_paragraph() -> None:
    wrapped = "usage: box run [-h] [--to TO]\n               dag_id\n\nRun one\nthing.\n"
    assert onboard.nl2sh.usage_forms(wrapped) == ["box run [-h] [--to TO] dag_id"]
    assert onboard.nl2sh.about(wrapped) == "Run one thing."
    assert onboard.nl2sh.usage_forms("Usage:\n  box topic [flags]\n  box topic [command]\n") == [
        "box topic [flags]",
        "box topic [command]",
    ]
    assert onboard.nl2sh.usage_forms("Usage: box <url>\n -d, --data <data>  Send\n") == [
        "box <url>"
    ]


GROUPED = """Usage: box [-h] GROUP_OR_COMMAND ...

Positional Arguments:
  GROUP_OR_COMMAND

    Groups
      jobs              Manage jobs

    Commands:
      info              Show what is
                        set up
      version           Show the version

Options:
  -o, --output (table, json, yaml)
                        Output format (default: table)
  --state queued, running, failed
                        Which ones
"""


def test_reads_argparse_subcommands_in_titled_groups() -> None:
    page = onboard.read_page(GROUPED)
    assert page["commands"] == {
        "jobs": "Manage jobs",
        "info": "Show what is set up",
        "version": "Show the version",
    }
    assert [f["names"] for f in page["flags"]] == [["-o", "--output"], ["--state"]]
    assert page["unparsed"] == []


def test_a_value_that_ends_in_a_colon_is_not_lost() -> None:
    page = onboard.read_page("Flags:\n  --prefix string   A prefix\n  --principal User:   Who\n")
    assert [(f["value"], f["help"]) for f in page["flags"]] == [
        ("string", "A prefix"),
        ("User:", "Who"),
    ]


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        ("[flags]", {}),
        ("[options...] <url>", {"URL": (True, None)}),
        ("TOPICS... [flags]", {"TOPICS": (True, True)}),
        ("[TOPICS...] --num [#] [flags]", {"TOPICS": (None, True)}),  # brackets prove nothing
        ("[KEY=VALUE]+", {"KEY_VALUE": (None, True)}),
        ("[BROKER ID] --num ... [flags]", {"BROKER_ID": (None, None)}),
        ("<src>... <dst>", {"SRC": (True, True), "DST": (True, None)}),
        ("[REPO1 [REPO2 ...]] [flags]", {"REPO": (None, True)}),
        ("[PATH] [...] [flags]", {"PATH": (None, True)}),
        ("[chart URL | repo/name]", {"CHART_URL_REPO_NAME": (None, None)}),
        ("(-f FILE | TYPE [NAME ...])", {"TYPE": (None, None), "NAME": (None, True)}),
        ("NAME KEY_1=VAL_1 ... KEY_N=VAL_N", {"NAME": (True, None), "KEY_VAL": (True, True)}),
        ("(TYPE[.VERSION][.GROUP]/NAME)", {"TYPE_NAME": (True, None)}),
        ("(TYPE NAME | TYPE/NAME)", {"TYPE": (True, None), "NAME": (None, None)}),
        ("POD -- COMMAND [args...]", {"POD": (True, None), "COMMAND": (True, True)}),
        ("POD [ -- COMMAND [args...] ]", {"POD": (True, None), "COMMAND": (None, True)}),
        # argparse lists its flags, so its brackets do mean optional
        ("[-h] [--to TO] file [file ...]", {"FILE": (True, True)}),
        ("[-h] section option [extra]",
         {"SECTION": (True, False), "OPTION": (True, False), "EXTRA": (False, False)}),
    ],
)  # fmt: skip
def test_arguments_come_from_the_usage_line(usage: str, expected: dict[str, Any]) -> None:
    flags = {"--num": {"value": "int"}, "--to": {"value": "TO"}}
    read = onboard.read_usage(usage, flags)
    found = {name: (a["needed"], a["repeats"]) for name, a in read["arguments"].items()}
    assert (found, read["unread"]) == (expected, [])


def test_a_placeholder_after_an_unknown_flag_is_reported_and_no_argument() -> None:
    read = onboard.read_usage("[USER] -p [PASS]", {})
    assert list(read["arguments"]) == ["USER"]
    assert read["unread"] == ["-p [PASS]: it lists no flag -p"]


@pytest.mark.parametrize(
    ("value", "text", "usage", "expected"),
    [
        ("int", "", "", ("int", None, False, None)),
        ("strings", "", "", ("text", None, True, None)),
        ("string", "A header (repeatable)", "", ("text", None, True, None)),
        ("string", "A version (0, 1...)", "", ("text", None, False, None)),  # prose
        ("int", "How many (default 5)", "", ("int", False, False, None)),
        ("int", "[required]", "", ("int", True, False, None)),
        ("int", "", "--x [#]", ("int", True, False, None)),
        ("int", "", "--x [#] --y [#]", ("int", None, False, None)),  # may be alternatives
        ("X", "", "[-h] [--x X]", (None, False, None, None)),
        ("[a|b]", "", "", (None, None, None, ["a", "b"])),
        ("(a, b)", "", "", (None, None, None, ["a", "b"])),
        ("{a}", "", "", (None, None, None, ["a"])),
    ],
)
def test_flag_facts_are_unknown_unless_stated(
    value: str, text: str, usage: str, expected: tuple[Any, ...]
) -> None:
    flags = {n: flag(n, text, value) for n in ("--x", "--y")}
    facts = onboard.flag_facts(flags["--x"], onboard.read_usage(usage, flags))
    assert (facts["type"], facts["needed"], facts["repeats"], facts["choices"] or None) == expected


def command(flags: list[dict[str, Any]], **more: Any) -> dict[str, Any]:
    return {"flags": flags, "unparsed": [], "group": False, **more}


def flag(names: str, text: str = "", value: str | None = None) -> dict[str, Any]:
    return {"names": names.split(), "value": value, "help": text}


def saved() -> dict[str, Any]:
    """What `read` keeps of a small CLI, in cobra's style."""
    every = [flag("--profile", "Profile to use", "string"), flag("-v --verbose", "Say more")]
    read = [
        flag("-n --num", "Stop after this many (default 5)", "int"),
        flag("-g --group", "Read as this group (incompatible with -p)", "string"),
        flag("-p --partitions", "Only these", "int32Slice"),
        flag("--pretty", "Indent", 'string[="true"]'),
        flag("--follow", "Go on, see --num (default true)"),
        flag("--cache", "Use the cache"),
        flag("--no-cache", "Use the cache"),
        flag("--out-file", "Write the records to a file", "string"),
    ]
    pages = {
        "box": ("The box CLI", "box [flags]", [flag("--version", "Print the version")]),
        "box topic": ("Work with topics", "box topic [flags]", []),
        "box topic read": ("Read records", "box topic read TOPICS... [flags]", read),
        "box topic delete": ("Delete topics", "box topic delete [TOPICS...] [flags]", []),
        "box topic edit": ("Set or remove a config", "box topic edit [TOPIC] [flags]", []),
    }
    return {
        "version": "1.0",
        "commands": {
            name: {
                "help": text,
                "usage": [usage],
                "flags": [*flags, flag("-h --help", f"Help for {name}"), *every],
                "unparsed": [],
                "group": name in ("box", "box topic"),
            }
            for name, (text, usage, flags) in pages.items()
        },
    }


def generated(fixes: dict[str, Any] | None = None, help_: dict[str, Any] | None = None) -> Any:
    fixes = fixes or {}
    assert onboard.fix_errors(fixes) == []
    return onboard.generate("box", help_ or saved(), fixes)


def test_generates_one_entry_for_each_command_with_its_flags_as_parts() -> None:
    table, errors, gaps, notes = generated()
    assert (errors, gaps) == ([], [])
    assert list(table["options"]) == ["PROFILE", "verbose"]
    entries = table["entries"]
    assert list(entries) == ["box", "box topic delete", "box topic edit", "box topic read"]
    assert list(entries["box"]["parts"]) == ["version"]
    assert entries["box topic delete"]["destructive"] is True
    assert entries["box topic read"]["purpose"] == "Read records"
    parts = entries["box topic read"]["parts"]
    assert {name: part["write"] for name, part in parts.items()} == {
        "TOPIC": "{}",
        "NUM": "--num {}",
        "GROUP": "--group {}",
        "PARTITIONS": "--partitions {}",
        "pretty": "--pretty",
        "PRETTY": "--pretty={}",
        "follow": "--follow",
        "no-follow": "--follow=false",
        "cache": "--cache",
        "no-cache": "--no-cache",
        "OUT_FILE": "--out-file {}",
    }
    assert [name for name, part in parts.items() if part.get("repeats")] == ["TOPIC", "PARTITIONS"]
    assert parts["follow"]["help"] == "Go on, see NUM (default true)"
    assert parts["no-cache"]["help"] == "Turns off cache."
    assert entries["box topic read"]["apart"] == [
        ["cache", "no-cache"],
        ["GROUP", "PARTITIONS"],
        ["pretty", "PRETTY"],
        ["follow", "no-follow"],
    ]
    assert notes["no entry, only subcommands and no flag of its own"] == ["box topic"]


def test_a_group_keeps_its_own_arguments_but_not_the_name_of_a_subcommand() -> None:
    help_ = saved()
    page = help_["commands"]["box topic"]
    page["flags"].append(flag("--fast", "Hurry"))
    page["usage"] = ["box topic [list of parts] [flags]", "box topic [command]"]
    assert [*generated(help_=help_).table["entries"]["box topic"]["parts"]] == [
        "LIST_OF_PARTS",
        "fast",
    ]
    page["usage"] = ["box topic [flags] COMMAND [ARGS]..."]
    assert [*generated(help_=help_).table["entries"]["box topic"]["parts"]] == ["fast"]


def test_builds_a_line_from_a_command_values_and_switches() -> None:
    values = {"NUM": "10", "GROUP": "my group", "TOPIC": ["orders", "it's"]}
    line = onboard.build_line(generated().table, "box topic read", values, ["cache", "verbose"])
    assert line.text == (
        "TOPIC=orders TOPIC_2=\"it's\" NUM=10 GROUP='my group' && "
        'box topic read "$TOPIC" "$TOPIC_2" --verbose --num "$NUM" --group "$GROUP" --cache'
    )
    assert line.destructive is False
    bare = onboard.build_line(generated().table, "box topic read", {"PARTITIONS": "1,2"})
    assert bare.text == (
        'TOPIC=\'<topic>\' PARTITIONS=1,2 && box topic read "$TOPIC" --partitions "$PARTITIONS"'
    )


def test_an_argument_before_a_given_one_becomes_a_placeholder() -> None:
    changed = saved()
    changed["commands"]["box topic edit"]["usage"] = ["box topic edit [TOPIC] [KEY] [flags]"]
    line = onboard.build_line(generated(help_=changed).table, "box topic edit", {"KEY": "k"})
    assert line.text == 'TOPIC=\'<topic>\' KEY=k && box topic edit "$TOPIC" "$KEY"'


@pytest.mark.parametrize(
    ("command", "values", "switches", "problem"),
    [
        ("box topic raed", {}, [], "no command 'box topic raed'"),
        ("box topic read", {"COUNT": "1"}, [], "has no value 'COUNT'"),
        ("box topic read", {}, ["fast"], "has no switch 'fast'"),
        ("box topic read", {}, ["NUM"], "has no switch 'NUM'"),
        ("box topic read", {"cache": "1"}, [], "has no value 'cache'"),
        ("box topic read", {"NUM": "ten"}, [], "NUM must be int, not 'ten'"),
        ("box topic read", {"NUM": ["1", "2"]}, [], "NUM takes one value"),
        ("box topic read", {"TOPIC": []}, [], "TOPIC takes one value"),
        ("box topic read", {"TOPIC": "--all"}, [], "TOPIC can't start with a dash"),
        ("box topic read", {}, ["cache", "no-cache"], "cache and no-cache don't go together"),
        ("box topic read", {"LEVEL": "c"}, [], "LEVEL must be one of a, b, not 'c'"),
        ("box topic edit", {"TOPIC": ["a", "b"]}, [], "TOPIC takes one value, as far as known"),
    ],
)
def test_a_line_that_cannot_be_built_says_why(
    command: str, values: dict[str, Any], switches: list[str], problem: str
) -> None:
    changed = saved()
    changed["commands"]["box topic read"]["flags"].append(flag("--level", "", "[a|b]"))
    with pytest.raises(ValueError, match=re.escape(problem)):
        onboard.build_line(generated(help_=changed).table, command, values, switches)


def stated(names: str, **more: Any) -> dict[str, Any]:
    """One parameter as nl2sh.Validators.parameters gives it."""
    empty = {"type": "text", "choices": [], "needed": False, "repeats": False, "default": None}
    rest = {"switch": False, "words": 1, "help": "", "hidden": False, "dest": "x"}
    return {"names": names.split(), **empty, **rest, **more}


def test_the_parser_object_wins_over_the_help_and_differences_are_reported() -> None:
    both = saved()
    params = [
        stated("", dest="topics", needed=True, repeats=True),
        stated("-n --num", type="int", needed=True, repeats=True),
        stated("--level", choices=["a", "b"], help="How deep"),
        stated("--secret", hidden=True),
    ]
    page = {"help": "Read", "group": False, "hidden": False}
    both["parser"] = {
        name: {**page, "group": both["commands"][name]["group"], "params": []}
        for name in both["commands"]
    }
    both["parser"]["box topic read"]["params"] = params
    both["parser"] |= {"box new": {**page, "params": []}, "box old": {**page, "hidden": True}}
    table = generated(help_=both).table
    parts = table["entries"]["box topic read"]["parts"]
    assert (parts["NUM"]["type"], parts["NUM"]["needed"], parts["NUM"]["repeats"]) == (
        "int", True, True,
    )  # fmt: skip
    assert parts["LEVEL"]["choices"] == ["a", "b"]
    assert "SECRET" not in parts
    assert "box new" in table["entries"]
    assert "box old" not in table["entries"]
    reader = onboard.generate("box", {**both, "parser": None}, {}).table
    found = onboard.differences(onboard.parser_facts(both["parser"]), reader)
    assert found["wrong needed --num: False, not True"] == ["box topic read"]
    assert found["missing flag --level"] == ["box topic read"]
    assert found["missing command"] == ["box new"]
    assert not any("secret" in what for what in found)


@pytest.mark.parametrize("walk", ["of_argparse(p, ['box'])", "of_click(c, ['box'])"])
def test_parameter_script_reads_a_parser_object(walk: str) -> None:
    if "click" in walk:
        pytest.importorskip("click")
        imp = (
            "import click\n@click.group()\ndef c(): pass\n@c.command()\n"
            "@click.option('--kind', type=click.Choice(['a', 'b']), multiple=True)\n"
            "@click.option('--on/--off')\n@click.argument('path')\n"
            "def run(**_): raise SystemExit('ran')\n"
        )
    else:
        imp = (
            "import argparse\np = argparse.ArgumentParser()\n"
            "r = p.add_subparsers().add_parser('run', help='Run')\n"
            "r.add_argument('path')\nr.add_argument('--on', action='store_true')\n"
            "r.add_argument('--kind', choices={'b', 'a'}, action='append')\n"
        )
    script = onboard.nl2sh.PARAMETER_SCRIPT.format(imp=imp, walk=walk)
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    out = json.loads(done.stdout)
    assert out["box"]["group"] is True
    params = {(p["names"] or [p["dest"]])[0]: p for p in out["box run"]["params"]}
    assert (params["path"]["needed"], params["path"]["repeats"]) == (True, False)
    assert params["--on"]["switch"] is True
    kind = params["--kind"]
    assert (kind["choices"], kind["repeats"], kind["needed"]) == (["a", "b"], True, False)


@pytest.mark.parametrize(
    ("usage", "gap"),
    [
        ("box topic edit [-h] GROUP_OR_COMMAND ...", "its usage line asks for a subcommand"),
        ("box topic edit [-h] {add,drop} ...", "its usage line asks for a subcommand"),
        ("box topic edit [command]", "its usage line asks for a subcommand"),
        ("box topic edit {json,yaml}", None),
    ],
)
def test_subcommands_that_were_not_read_are_a_gap(usage: str, gap: str | None) -> None:
    changed = saved()
    changed["commands"]["box topic edit"]["usage"] = [usage]
    gaps = generated(help_=changed).gaps
    assert [g.split(",")[0] for g in gaps] == ([f"box topic edit: {gap}"] if gap else [])


def test_a_group_without_commands_is_a_gap() -> None:
    changed = saved()
    changed["commands"]["box topic edit"]["group"] = True
    gap = "box topic edit: it has a list of subcommands, but none was read"
    assert generated(help_=changed).gaps == [gap]


def test_a_corrected_usage_line_adds_arguments_and_flags() -> None:
    more = {"CLUSTER": {"help": "Which cluster"}, "SINCE": {"help": "From when"}}
    usage = "[--since=<when>] [-q | --quiet] CLUSTER TOPIC"
    fixes = {"commands": {"box topic edit": {"usage": usage, "options": more}}}
    table = generated(fixes).table
    line = onboard.build_line(table, "box topic edit", {"TOPIC": "t", "SINCE": "now"}, ["quiet"])
    assert line.body == 'box topic edit "$CLUSTER" "$TOPIC" --since="$SINCE" --quiet'


def test_a_command_that_redefines_a_shared_flag_keeps_its_own() -> None:
    changed = saved()
    changed["commands"]["box topic edit"]["flags"][-2] = flag("--profile", "Another")
    table = generated(help_=changed).table
    assert "PROFILE" in table["options"]
    assert "profile" in table["entries"]["box topic edit"]["parts"]


def test_a_cli_that_takes_its_own_flags_before_the_command() -> None:
    docker = saved()
    docker["commands"]["box"]["usage"] = ["box [OPTIONS] COMMAND"]
    docker["commands"]["box"]["flags"].append(flag("--context", "Which one", "string"))
    table = generated(help_=docker).table
    chosen = onboard.example_line(table, "box topic read", ("CONTEXT", "verbose"))
    assert chosen.body == 'box --context "$CONTEXT" topic read "$TOPIC" --verbose'


def test_a_groups_own_flags_go_before_its_subcommand_and_flags_before_arguments() -> None:
    compose = saved()
    pages = compose["commands"]
    pages["box topic"] |= {"usage": ["box topic [OPTIONS] COMMAND"]}
    pages["box topic"]["flags"].append(flag("--file", "Which file", "string"))
    pages["box topic read"]["usage"] = ["box topic read [OPTIONS] TOPIC -- COMMAND [args...]"]
    pages["box topic edit"]["same_as"] = "box topic set"
    table = generated(help_=compose).table
    values = {"FILE": "f", "TOPIC": "t", "COMMAND": ["ls", "-l"], "NUM": "2"}
    line = onboard.build_line(table, "box topic read", values)
    assert line.body == (
        'box topic --file "$FILE" read --num "$NUM" "$TOPIC" -- "$COMMAND" "$COMMAND_2"'
    )
    assert table["entries"]["box topic edit"]["same_as"] == "box topic set"


def test_a_needed_part_gives_way_to_one_that_is_kept_apart_from_it() -> None:
    fixes = {"commands": {"box topic edit": {"options": {"TOPIC": {"needed": True}}}}}
    fixes["commands"]["box topic edit"]["apart"] = [["TOPIC", "all"]]  # type: ignore[assignment]
    pages = saved()
    pages["commands"]["box topic edit"]["flags"].append(flag("--all", "Every topic"))
    table = generated(fixes, pages).table
    assert onboard.build_line(table, "box topic edit", {}, ["all"]).body == "box topic edit --all"


def test_a_flag_that_shows_the_value_it_takes_is_a_switch() -> None:
    pages = saved()
    page = onboard.read_page("Options:\n\n  -lock=false   Don't lock\n  -ask=true     Ask\n")
    pages["commands"]["box topic edit"]["flags"] += page["flags"]
    parts = generated(help_=pages).table["entries"]["box topic edit"]["parts"]
    written = {n: p["write"] for n, p in parts.items() if p["kind"] == "switch"}
    assert written == {"no-lock": "-lock=false", "ask": "-ask", "no-ask": "-ask=false"}


def test_a_shown_false_is_what_to_write_unless_the_text_says_what_the_flag_does() -> None:
    pages, page = saved(), "Options:\n\n  -or-make=false   Make it if it isn't there\n"
    pages["commands"]["box topic edit"]["flags"] += onboard.read_page(page)["flags"]
    parts = generated(help_=pages).table["entries"]["box topic edit"]["parts"]
    assert parts["or-make"]["write"] == "-or-make"
    assert "no-or-make" not in parts


def test_a_cli_with_one_dash_for_every_flag_gets_them_before_the_arguments() -> None:
    pages = saved()
    for name, page in pages["commands"].items():
        page["flags"] = [flag("-force", "Do it")] if name == "box topic edit" else []
    line = onboard.build_line(
        generated(help_=pages).table, "box topic edit", {"TOPIC": "t"}, ["force"]
    )
    assert line.body == 'box topic edit -force "$TOPIC"'


def test_a_flag_named_for_a_folder_or_a_file_takes_one() -> None:
    pages, texts = saved(), ("Where they are. Can be used multiple times", "Which file")
    pages["commands"]["box topic edit"]["flags"] += [
        flag("-plugin-dir", texts[0]),
        flag("-lock-file", texts[1]) | {"known": {}},
        flag("--as-file", "Said to be a switch") | {"known": {"switch": True}},
    ]
    parts = generated(help_=pages).table["entries"]["box topic edit"]["parts"]
    assert (parts["PLUGIN_DIR"]["type"], parts["PLUGIN_DIR"]["repeats"]) == ("path", True)
    assert parts["LOCK_FILE"]["write"] == "-lock-file {}"
    assert parts["as-file"]["kind"] == "switch"


def test_reads_a_tab_a_note_and_an_alias_beside_a_flag() -> None:
    text = """Options:

  -dir=path\tWhere to
  -new [EXPERIMENTAL]
             Try it
  -back=false  Not back

               aliases: -cloud=false
"""
    page = onboard.read_page(text)
    assert [(f["names"], f["value"], f["help"]) for f in page["flags"]] == [
        (["-dir"], "path", "Where to"),
        (["-new"], None, "[EXPERIMENTAL] Try it"),
        (["-back", "-cloud"], "false", "Not back"),
    ]
    assert page["unparsed"] == []


def test_a_flag_that_a_page_only_names_is_what_another_page_says_it_is() -> None:
    pages = saved()
    read, edit = (pages["commands"][f"box topic {name}"] for name in ("read", "edit"))
    read["flags"] += [flag("-json", "As JSON"), flag("-state", "The state", "path")]
    edit |= {"usage": ["box topic edit [options] -json [TOPIC...]"]}
    edit["unparsed"] = ["-json, state, and -gone are old options for", "-num is not one"]
    table = generated(help_=pages).table
    parts = table["entries"]["box topic edit"]["parts"]
    assert {"json", "STATE", "TOPIC"} == parts.keys()
    # the usage line shows -json without brackets, so it is always written
    line = onboard.build_line(table, "box topic edit", {"TOPIC": "t"})
    assert line.body == 'box topic edit -json "$TOPIC"'
    pages["parser"] = {"box": {"hidden": False, "params": [], "group": True}}
    assert "STATE" not in generated(help_=pages).table["entries"]["box topic edit"]["parts"]


def test_a_group_that_takes_an_argument_keeps_the_flags_its_subcommands_have_too() -> None:
    pages = saved()
    for name in ("box topic", "box topic read", "box topic delete", "box topic edit"):
        pages["commands"][name]["flags"].append(flag("--var", "A variable", "string"))
    assert "box topic" not in generated(help_=pages).table["entries"]
    for usage, found in (("box topic [DIR]", True), ("box topic (read | delete)", False)):
        pages["commands"]["box topic"]["usage"] = [usage]
        assert ("box topic" in generated(help_=pages).table["entries"]) == found


def test_a_flag_that_the_help_names_and_the_table_lacks_is_reported() -> None:
    pages = saved()
    table = generated(help_=pages).table
    assert onboard.unlisted(pages, table) == {}
    edit = pages["commands"]["box topic edit"]
    edit |= {"usage": ["box topic edit --shown [TOPIC]"], "unparsed": ["--said is one, --num too"]}
    del table["entries"]["box topic edit"]["parts"]["TOPIC"]
    del table["entries"]["box topic read"]["parts"]["GROUP"]
    assert [(what.split(",")[0], at) for what, at in onboard.unlisted(pages, table).items()] == [
        ("its help names --group", ["box topic read"]),
        ("its help names --num", ["box topic edit"]),
        ("its help names --said", ["box topic edit"]),
        ("its help names --shown", ["box topic edit"]),
    ]


def test_reads_flags_that_show_their_default() -> None:
    text = """Options:
    -A, --all=false:
\tEverywhere

    --tail=-1:
\tLines to show

    --for=[]:
\tWhat to wait for

    --wait='':
\tHow
"""
    page = onboard.read_page(onboard.nl2sh.DEFAULT_SHOWN.sub(onboard.nl2sh.usual_style, text))
    assert [(f["names"], f["value"], f["help"]) for f in page["flags"]] == [
        (["-A", "--all"], None, "Everywhere"),
        (["--tail"], "int", "Lines to show (default -1)"),
        (["--for"], "strings", "What to wait for"),
        (["--wait"], "string", "How"),
    ]
    assert page["unparsed"] == []


def test_a_correction_takes_options_from_another_command() -> None:
    takes = {"box topic read": ["NUM", "GROUP"]}
    table = generated({"commands": {"box topic edit": {"takes": takes}}}).table
    line = onboard.build_line(table, "box topic edit", {"NUM": "3"})
    assert line.body == 'box topic edit --num "$NUM"'
    takes["box topic read"].append("LOST")
    errors = generated({"commands": {"box topic edit": {"takes": takes}}}).errors
    assert errors == ["box topic read has no option LOST"]


def test_two_arguments_in_one_place_are_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    takes = {"box topic read": ["TOPIC"]}
    errors = generated({"commands": {"box topic edit": {"takes": takes}}}).errors
    assert errors == ["box topic edit can't take TOPIC, an argument of box topic read"]
    pages = saved()
    pages["commands"]["box topic edit"]["usage"] = ["box topic edit TOPIC NEW [flags]"]
    put = onboard.Parts.put

    def same_place(self: Any, *args: Any, **more: Any) -> str:
        return str(put(self, *args, **more | ({"order": 1} if "order" in more else {})))

    monkeypatch.setattr(onboard.Parts, "put", same_place)
    errors = generated(help_=pages).errors
    assert errors == ["box topic edit: TOPIC and NEW are both argument 1"]


def test_a_corrected_usage_line_gives_a_flag_its_value() -> None:
    pages = saved()
    pages["commands"]["box topic edit"]["flags"] += [flag("-d", "How long it lasts")]
    usage = "[-d <duration>] <topic>"
    fixes = {"commands": {"box topic edit": {"usage": usage}}}
    parts = generated(fixes, help_=pages).table["entries"]["box topic edit"]["parts"]
    assert "-d {}" in [part["write"] for part in parts.values()]


def test_a_correction_puts_all_flags_before_the_arguments() -> None:
    entries = generated({"flags_first": True}).table["entries"]
    assert entries["box topic edit"]["flags_first"] is True


def test_names_that_are_reserved_or_taken_get_a_suffix() -> None:
    odd = saved()
    odd["commands"]["box topic edit"]["flags"] += [
        flag("--topic", "Same as the argument", "string"),
        flag("--user", "Who", "string"),
        flag("--$(id);x", "Hostile"),
    ]
    parts = generated(help_=odd).table["entries"]["box topic edit"]["parts"]
    assert {"TOPIC", "TOPIC_VALUE", "USER_VALUE"} <= parts.keys()
    assert parts["$(id);x"]["write"] == "'--$(id);x'"


def test_marks_destructive_words_and_lists_the_uncertain_ones() -> None:
    table, _, _, notes = generated()
    entries = table["entries"]
    assert entries["box topic edit"]["destructive"] is True
    assert notes["marked destructive for 'remove': Set or remove a config"] == ["box topic edit"]
    assert entries["box topic read"]["parts"]["OUT_FILE"]["destructive"] is True
    assert "box topic read [OUT_FILE]" in notes["marked destructive, it writes over a file"]


@pytest.mark.parametrize(
    ("names", "text", "marked"),
    [
        ("--result-file", "Direct output to a given file", True),
        ("--file", "output file or directory name", True),
        ("--dump-header", "Write the received headers to <filename>", True),
        ("--destination", "Path to a file where the configuration will be exported", True),
        ("--output-path", "", True),
        ("--output", "Output format. One of: (json, yaml)", False),
        ("--log-file", "send session log to file", False),
        ("--output-file", "Output file path to append logs", False),
        ("--file", "Read the query from this file", False),
        ("--from-file", "Path of the file to upload", False),
        ("--target", "Write the report to a file in this Cloud Storage bucket", False),
        ("--fields-by", "Fields in the output file are terminated by this", False),
        ("--data", "The value to store. Put a long one in a file", False),
    ],
)
def test_marks_a_value_that_names_a_written_file(names: str, text: str, marked: bool) -> None:
    pages = saved()
    pages["commands"]["box topic read"]["flags"] = [flag(names, text, "string")]
    parts = generated(help_=pages).table["entries"]["box topic read"]["parts"]
    [part] = [p for p in parts.values() if p["write"].startswith(names)]
    assert part.get("destructive", False) is marked


def test_a_switch_to_overwrite_means_a_file_is_safe_without_it() -> None:
    pages = saved()
    pages["commands"]["box topic read"]["flags"] += [
        flag("--force", "Overwrite existing files in the output directory")
    ]
    parts = generated(help_=pages).table["entries"]["box topic read"]["parts"]
    assert "destructive" not in parts["OUT_FILE"]
    assert parts["force"]["destructive"] is True


@pytest.mark.parametrize(
    ("command_", "values", "switches", "warns"),
    [
        ("cp", {"SOURCE": "a", "DEST": "b"}, [], False),
        ("cp", {"SOURCE": "a", "DEST": "b"}, ["interactive"], False),
        ("cp", {"SOURCE": "a", "DEST": "b"}, ["no-clobber"], False),
        ("cp", {"SOURCE": "a", "DEST": "b"}, ["force"], True),
        ("tar", {"FILE_VALUE": "a.tar", "FILE": "a"}, ["create"], False),
        ("sort", {"FILE": "a", "OUTPUT": "b"}, [], True),
    ],
)
def test_a_plain_copy_or_a_new_archive_does_not_warn(
    command_: str, values: dict[str, Any], switches: list[str], warns: bool
) -> None:
    flags = {
        "cp": [
            flag("-f --force", "If the file cannot be opened, remove it and try again"),
            flag("-i --interactive", "Prompt before overwrite"),
            flag("-n --no-clobber", "Do not overwrite an existing file"),
        ],
        "tar": [
            flag("-c --create", "Create an archive"),
            flag("-f --file", "The archive", "ARCHIVE"),
        ],
        "sort": [flag("-o --output", "Write result to FILE instead", "FILE")],
    }[command_]
    usage = (
        "cp [OPTION]... SOURCE DEST" if command_ == "cp" else f"{command_} [OPTION]... [FILE]..."
    )
    page = command(flags, usage=[usage], help="")
    # the committed corrections, without those for flags that this page leaves out
    options = onboard.load(onboard.COMMANDS / "shell.yaml")["commands"][command_].get("options", {})
    here = {*values, *(f["names"][-1].strip("-") for f in flags)}
    fixes = {"commands": {command_: {"options": {k: v for k, v in options.items() if k in here}}}}
    table, errors, *_ = onboard.generate(
        "shell", {"version": "1", "commands": {command_: page}}, fixes
    )
    assert errors == []
    assert onboard.build_line(table, command_, values, switches).destructive is warns


def test_corrections_override_what_is_generated() -> None:
    table, errors, _, notes = generated(
        {
            "options": {"OUT_FILE": {"destructive": False}},
            "commands": {
                "box topic edit": {"purpose": "Change a config.", "destructive": False},
                "box topic read": {"apart": [["NUM", "follow"]], "options": {"NUM": {"help": "N"}}},
            },
            "left_out": {"box topic delete": "on purpose"},
        }
    )
    assert errors == []
    edit, read = table["entries"]["box topic edit"], table["entries"]["box topic read"]
    assert (edit["purpose"], edit["destructive"]) == ("Change a config.", False)
    assert read["parts"]["NUM"]["help"] == "N"
    assert read["parts"]["OUT_FILE"]["destructive"] is False
    assert ["NUM", "follow"] in read["apart"]
    assert "box topic delete" not in table["entries"]
    assert not [note for note in notes if "marked" in note]


def test_a_correction_moves_a_part_and_makes_a_choice_plain_text() -> None:
    pages = saved()
    page = pages["commands"]["box topic read"]
    page["usage"] = ["box topic read [NAME] [TOPIC] [flags]"]
    page["flags"] += [
        flag("--include", "Keep these", "string"),
        flag("--exclude", "Skip these", "string"),
        flag("--runtime", "One of: a1, a2", "string"),
    ]
    options = {
        "EXCLUDE": {"before": "INCLUDE"},
        "RUNTIME": {"type": "text"},
        "NAME": {"omit": True},
    }
    fixes = {"commands": {"box topic read": {"options": options}}}
    table, errors, _, _ = generated(fixes, pages)
    assert errors == []
    values = {"TOPIC": "t", "INCLUDE": "*.gz", "EXCLUDE": "*", "RUNTIME": "b3"}
    line = onboard.build_line(table, "box topic read", values).body
    assert line.startswith('box topic read "$TOPIC" ')
    assert '--exclude "$EXCLUDE" --include "$INCLUDE"' in line
    options["EXCLUDE"] = {"before": "GONE"}
    assert generated(fixes, pages).errors == ["box topic read has no option GONE"]


def test_a_correction_that_names_nothing_is_an_error() -> None:
    fixes = {
        "options": {"GONE": {"repeats": True}},
        "commands": {
            "box gone": {"purpose": "Gone."},
            "box topic read": {"apart": [["NUM", "LOST"]], "options": {"OLD": {"help": "Old"}}},
        },
        "left_out": {"box lost": "gone"},
    }
    assert generated(fixes).errors == [
        "left_out names box lost, but it leaves no command out",
        "options names GONE, but no command has it",
        "commands names box gone, but the table has no such command",
        "box topic read has no option OLD",
        "box topic read has no option LOST",
    ]


@pytest.mark.parametrize(
    ("fixes", "problem"),
    [
        (None, "not a mapping"),
        ({"hidden": ["box x"]}, "unknown field hidden"),
        ({"help": "-c run"}, "simple words, not '-c'"),
        ({"help": ["all"]}, "help must be one line of text"),
        ({"left_out": {"box": None}}, "left_out, box must be one line of text"),
        ({"commands": {"box x": None}}, "box x: not a mapping"),
        ({"commands": {"box x": {"destructive": "false"}}}, "destructive must be true or false"),
        ({"commands": {"box x": {"purpose": "a\nb"}}}, "purpose must be one line of text"),
        ({"commands": {"box x": {"apart": ["N"]}}}, "apart must be lists"),
        ({"commands": {"box x": {"apart": [["N", {}]]}}}, "apart must be lists"),
        ({"commands": {"box x": {"apart": [["N", ""]]}}}, "apart must be lists"),
        ({"help": "{} --list"}, "doesn't ask for help or the version"),
        ({"options": {"N": {"needed": "yes"}}}, "options, N, needed must be true or false"),
        ({"commands": {"box delete": {"destructive": False}}}, "stays marked destructive"),
        (
            {"commands": {"box x": {"options": {"N": {"add": "-n"}}}}},
            "box x, options, N: unknown field add",
        ),
        ({"options": {"N": {"destructive": 1}}}, "options, N, destructive must be true or false"),
        ({"options": {"N": {"order": "last"}}}, "options, N, order must be a whole number"),
    ],
)
def test_fix_errors(fixes: Any, problem: str) -> None:
    assert problem in "\n".join(onboard.fix_errors(fixes))


# Writes down how it was called, so a test can prove that nothing drafted was passed to it.
FAKE_CLI = r"""#!/bin/sh
echo "$*" >> "${0}.log"
case "$*" in
  --version) echo "box version 1.0" ;;
  "topic --help") printf 'Usage:\n  box topic\n\nCommands:\n  read  R\n  delete  D\n' ;;
  "topic read --help") printf 'Usage:\n  box topic read TOPIC\n\nFlags:\n  -n, --num int  Stop\n'
    echo "  --pretty  Indent like $HOME/box.yaml" ;;
  "topic delete --help") printf 'Usage:\n  box topic delete\n' ;;
  "lost --help") echo "boom"; exit 3 ;;
  --help) printf 'Usage:\n  box\n\nCommands:\n  topic  Topics\n  lost  Fails\n' ;;
  *) echo "ACTED" ;;
esac
"""


LEFT_OUT = json.dumps({"left_out": {"box lost": "fails"}})


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder with the fake CLI, its config and room for its corrections."""
    exe = tmp_path / "box"
    exe.write_text(FAKE_CLI)
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setattr(onboard.nl2sh, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(onboard.nl2sh, "TOOLS", tmp_path)
    monkeypatch.setattr(onboard, "COMMANDS", tmp_path / "commands")
    (tmp_path / "box.yaml").write_text(json.dumps({"binaries": ["box"]}))
    (tmp_path / "commands").mkdir()
    return tmp_path


def test_read_generate_check_and_list_a_cli(box: Path, capsys: pytest.CaptureFixture[str]) -> None:
    written = []
    for _ in range(2):
        (box / "commands" / "box.yaml").unlink(missing_ok=True)
        assert onboard.read("box") == 0
        assert "failed: box lost: --help exited with 3" in capsys.readouterr().out
        assert onboard.write_table("box") == 1  # a page that failed is a gap
        assert "box lost: --help exited with 3" in capsys.readouterr().err
        assert onboard.check("box") == 1
        assert "incomplete: box lost: --help exited with 3" in capsys.readouterr().err
        (box / "commands" / "box.yaml").write_text(LEFT_OUT)
        assert onboard.write_table("box") == 0
        kept = [onboard.cache_file(kind, "box").read_bytes() for kind in ("help", "tables")]
        written.append(kept)
    assert written[0] == written[1]
    assert b"$HOME/box.yaml" in written[0][1]
    assert onboard.check("box") == 0
    out = capsys.readouterr().out
    assert "no independent source for this CLI" in out
    assert out.endswith("box: nothing found, but only its own help was checked\n")
    kept_help = onboard.cache_file("help", "box")
    lossy = json.loads(kept_help.read_text())
    lossy["commands"]["box topic read"]["usage"] = ["box topic read --lost TOPIC..."]
    before = kept_help.read_text()
    kept_help.write_text(json.dumps(lossy))
    assert onboard.check("box") == 1
    assert "usage not fully read: --lost TOPIC..." in capsys.readouterr().err
    kept_help.write_text(before)
    assert onboard.list_entries("box") == 0
    assert capsys.readouterr().out == (
        "box topic delete: D\n"
        "box topic read: R\n"
        "  TOPIC (text?, needed, repeats?)\n"
        "  NUM (int, needed?): Stop\n"
        "  pretty: Indent like $HOME/box.yaml\n"
        "2 commands, 3 parts, 0 shared; 2 values, 1 assumed text;"
        " unknown: 1 needed, 1 repeats (shown with a ?)."
        " A name in lower case is a switch.\n"
    )
    # only help and the version were ever asked for
    calls = set((box / "box.log").read_text().splitlines())
    assert all(call == "--version" or call.endswith("--help") for call in calls)
    assert not any("example" in call or "topic>" in call for call in calls)


def test_a_bad_correction_stops_read_before_the_cli_runs(box: Path) -> None:
    (box / "commands" / "box.yaml").write_text(json.dumps({"help": "-c id"}))
    with pytest.raises(SystemExit, match="simple words"):
        onboard.read("box")
    assert not (box / "box.log").exists()


def test_a_correction_that_names_nothing_stops_generate(
    box: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert onboard.read("box") == 0
    (box / "commands" / "box.yaml").write_text(json.dumps({"left_out": {"box gone": "x"}}))
    assert onboard.write_table("box") == 1
    assert "left_out names box gone" in capsys.readouterr().err
    assert not onboard.cache_file("tables", "box").exists()


# A Cobra CLI: `help` completes command names, a needed flag is listed alone until it is given, and
# flags are parsed but the command never runs.
FAKE_COBRA = r"""#!/bin/sh
echo "$*" >> "${0}.log"
case "$1" in __complete*) trap 'echo "Completion ended with directive: any"' 0 ;; esac
refuse() { echo ":0"; echo "[Debug] [Error] Error while parsing flags from args [$1]: $2"; exit 0; }
case "$*" in
  --version) echo "box version 1.0" ;;
  "--help"|"topic --help") name=${1%--help}
    if [ "$name" ]; then below="  read  R\n  make  M\n  pass  P"; else below="  topic  Topics"; fi
    printf "Usage:\n  box${name:+ $name}\n\nAvailable Commands:\n$below\n\n"
    echo 'Use "box [command] --help" for more information about a command.' ;;
  "topic read --help") printf 'Usage:\n  box topic read TOPIC\n\nFlags:\n  -n, --num int  Stop\n'
    printf '      --odd Weird   Its own type\n      --all   All\n' ;;
  "topic pass --help") printf 'Usage:\n  box topic pass\n' ;;
  "topic make --help") printf 'Usage:\n  box topic make\n\nFlags:\n      --size int   Size\n' ;;
  "__completeNoDesc help ") echo topic; echo ":4" ;;
  "__completeNoDesc help topic ") echo read; echo make; echo pass; echo ":4" ;;
  "__completeNoDesc help "*) echo ":4" ;;
  *--num=~*|*--size=~*) refuse x 'invalid argument "~" for "--n" flag: strconv.ParseInt: bad' ;;
  *--all=~*) refuse x 'invalid argument "~" for "--all" flag: strconv.ParseBool: bad' ;;
  "__completeNoDesc topic pass "*) printf -- '--help\n:4\n' ;;
  "__completeNoDesc "*--not-a-flag" --") refuse x "unknown flag: --not-a-flag" ;;
  "__completeNoDesc topic read "*--) printf -- '--num\n--odd\n--all\n--new\n--help\n:4\n' ;;
  "__completeNoDesc topic make --size=0 --") printf -- '--size\n--help\n:4\n' ;;
  "__completeNoDesc topic make --") printf -- '--size\n:4\n' ;;
  "__completeNoDesc "*--) printf -- '--help\n:4\n' ;;
  *) echo "ACTED" ;;
esac
"""


def test_check_compares_the_reader_and_the_table_with_the_cli_itself(
    box: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (box / "box").write_text(FAKE_COBRA)
    assert onboard.read("box") == 0
    assert onboard.write_table("box") == 0
    assert onboard.check("box") == 0
    out = capsys.readouterr().out
    # what the help reader missed, and what only the CLI's completion says
    assert "the reader: missing flag --new: box topic read" in out
    assert "the reader: needed unknown, it is True: box topic make --size" in out
    assert "the reader: type unknown, it is text: box topic read --odd" in out
    assert "not parsed, they take unknown flags: box topic pass\n" in out
    saved = json.loads(onboard.cache_file("help", "box").read_text())
    table = onboard.generate("box", saved, {}).table
    assert table["entries"]["box topic make"]["parts"]["SIZE"]["needed"] is True

    entries = table["entries"]
    read = entries["box topic read"]["parts"]
    del entries["box topic make"], read["NEW"]
    read["ODD"]["type"] = "int"
    read["NUM"] |= {"kind": "switch", "write": "--num"}
    val = onboard.nl2sh.Validators(None, True)
    saved["left_out"] = []
    errors, _ = onboard.examine(table, saved, str(box / "box"), val)
    assert errors == [
        "missing command: box topic make",
        "missing flag --new: box topic read",
        "wrong kind --num: switch, not value: box topic read",
        "wrong type --odd: int, not text: box topic read",
    ]
    log = (box / "box.log").read_text()
    calls = [c for c in log.splitlines() if c != "--version" and not c.endswith("--help")]
    # Cobra completes a word only after `help`, and everything else ends in a bare --
    assert all(c.startswith(("__completeNoDesc help ", "__completeNoDesc -")) or c.endswith(" --")
               for c in calls)  # fmt: skip
    assert calls


def test_a_flag_that_takes_the_made_up_one_as_its_value_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    val = onboard.nl2sh.Validators(None, True)
    monkeypatch.setattr(val, "_help", lambda *_: (0, "--config\n:4\nCompletion ended\n"))
    assert val.cobra_parse("/env/box", [["box", "--name"]]) == [("fail", "a flag lacks its value")]


def test_the_same_context_gives_the_same_line_in_any_order() -> None:
    values = {"NUM": "10", "TOPIC": ["b", "a"], "GROUP": "g", "PROFILE": "p"}
    switches = ["cache", "verbose", "follow"]
    table = generated().table
    lines = {
        onboard.build_line(table, "box topic read", dict(v), s).text
        for v in permutations(values.items())
        for s in permutations(switches)
    }
    assert len(lines) == 1
    assert "TOPIC=b TOPIC_2=a" in lines.pop()


@pytest.mark.parametrize(
    ("word", "type_", "good", "bad"),
    [
        ("int32", "int", "5", "five"),
        ("num", "int", "5", "5.5"),
        ("<seconds>", "float", "2.5", "soon"),
        ("duration", "duration", "1m30s", "90"),
        ("stringToString", "key=value", "a=b", "a"),
        ("datetime", "datetime", "2026-01-02T03:04:05", "yesterday"),
        ("<url>", "url", "https://example.com", "two words"),
        ("[a|b]", "choice", "a", "c"),
        ("FILENAME", "path", "any thing", None),
        ("WaitStrategy", "text", "any thing", None),
    ],
)
def test_every_value_has_a_type_from_the_list(
    word: str, type_: str, good: str, bad: str | None
) -> None:
    one = saved()
    one["commands"]["box topic edit"]["flags"].append(flag("--x", "", word))
    table = generated(help_=one).table
    part = table["entries"]["box topic edit"]["parts"]["X"]
    assert part["type"] == type_
    assert part.get("assumed", False) is (word == "WaitStrategy")
    onboard.build_line(table, "box topic edit", {"X": good})
    if bad:
        with pytest.raises(ValueError, match="X must be"):
            onboard.build_line(table, "box topic edit", {"X": bad})


def test_a_flag_that_repeats_its_name_states_no_type() -> None:
    usage = onboard.read_usage("", {})
    assert onboard.flag_facts(flag("--date", "", "DATE"), usage)["type"] is None
    assert onboard.flag_facts(flag("--duration", "", "duration"), usage)["type"] == "duration"


def test_reads_the_options_of_a_manual() -> None:
    text = "    -a, --all\n\t    See --none.\n    --out <file>\n    -h, --help <subject>\n"
    facts = onboard.manual_facts("box", text)["box"]
    assert {name: fact["kind"] for name, fact in facts.items()} == {
        "--all": "switch",
        "--out": "value",
    }


def one_parser(answers: dict[str, tuple[str, str | None]]) -> tuple[dict[str, Any], Any]:
    """A table with one command for each answer, and a parser that gives these answers."""
    record = {"kind": "value", "write": "--n {}", "type": "text", "needed": True, "repeats": None}
    entries = {name: {"purpose": "", "parts": {"N": dict(record)}} for name in answers}
    val = onboard.nl2sh.Validators(None, True)
    val.parse_all = lambda _, argvs: [answers[" ".join(argv[:2])] for argv in argvs]
    return {"root": "box", "options": {}, "apart": [], "entries": entries}, val


def test_only_a_refused_made_up_value_is_excused() -> None:
    made_up = "x_n"
    choice = f"argument COMMAND: invalid choice: '{made_up}' (choose from x, y)"
    table, val = one_parser(
        {
            "box a": ("ok", None),
            "box b": ("fail", "unknown flag: --b"),
            "box c": ("fail", f'invalid argument "{made_up}" for "-n" flag'),
            "box d": ("skipped", "timed out"),
            "box e": ("skipped", f"Invalid value for '--s': cannot load '{made_up}'"),
            "box f": ("fail", choice),
            "box g": ("fail", f"The directory '{made_up}' does not exist!"),
        }
    )
    _, errors, excused = onboard.refusals(table, [], "/env/bin/box", val)
    assert list(errors) == ["unknown flag: --b", "timed out", choice]
    assert [bodies[0][:5] for bodies in excused.values()] == ["box c", "box e", "box g"]


def test_a_skip_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    val = onboard.nl2sh.Validators(None, True)
    out = json.dumps(["OK", "FAIL no\nargs", "FAIL bad flag"])
    done = subprocess.CompletedProcess([], 0, f"noise\n{out}\n", "")
    monkeypatch.setattr(onboard.nl2sh.subprocess, "run", lambda *_, **__: done)
    assert val.parse_all("/env/bin/dbt", [["dbt"]] * 3) == [
        ("ok", None),
        ("skipped", "FAIL no args"),
        ("fail", "bad flag"),
    ]


def test_parsers_do_not_inherit_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MY_TOKEN", "secret")
    given = []

    def run(*_: Any, env: dict[str, str], **__: Any) -> Any:
        given.append(env)
        return subprocess.CompletedProcess([], 0, '["OK"]\n', "")

    monkeypatch.setattr(onboard.nl2sh.subprocess, "run", run)
    val = onboard.nl2sh.Validators(None, True)
    assert val.bash_syntax("true") is None
    assert val.parse_all("/env/bin/airflow", [["airflow", "version"]]) == [("ok", None)]
    assert val.parse_all("/env/bin/dbt", [["dbt", "run"]]) == [("ok", None)]
    assert len(given) == 3
    assert not any("MY_TOKEN" in env for env in given)


def test_a_generated_command_never_reaches_bash(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(onboard.nl2sh, "words_of", lambda *_: pytest.fail("ran bash eval"))
    table, val = one_parser({"box a": ("ok", None)})
    table["entries"]["box a"]["parts"]["N"]["write"] = "'--$(id)' {}"
    val.parse_all = lambda _, argvs: [("ok", None) for argv in argvs if argv == []]
    assert list(onboard.refusals(table, [], "/env/bin/box", val)[1]) == ["it can't be split safely"]


@pytest.mark.parametrize("path", CORRECTIONS, ids=lambda p: p.stem)
def test_committed_corrections(path: Path) -> None:
    fixes = onboard.load(path)
    assert onboard.fix_errors(fixes) == []
    # a reader of `list` must not see flags or variables
    commands = fixes.get("commands", {}).values()
    texts = [c.get("purpose", "") for c in commands]
    options = [fixes.get("options", {})]
    options += [c.get(kind, {}) for c in commands for kind in ("options", "arguments")]
    texts += [o.get("help", "") for group in options for o in group.values()]
    assert not [text for text in texts if " -" in text or "$" in text]


def test_corrections_for_programs_whose_help_says_too_little_or_too_much() -> None:
    num = {"type": "choice", "choices": ["1", "2"], "repeats": True, "together": True}
    fixes = {
        "short": True,
        "plain": {"box-stop.sh": "Stop the box"},
        "commands": {
            "box topic edit": {"keep": []},
            "box topic read": {"keep": ["NUM"], "options": {"NUM": num}},
        },
    }
    table, errors, *_ = generated(fixes)
    assert errors == []
    assert table["entries"]["box-stop.sh"] == {
        "purpose": "Stop the box",
        "destructive": True,
        "parts": {},
    }
    assert "box topic edit" not in table["entries"]
    read = table["entries"]["box topic read"]["parts"]
    assert (list(read), read["NUM"]["choices"]) == (["TOPIC", "NUM"], ["1", "2"])  # arguments stay
    line = onboard.build_line(table, "box topic read", {"TOPIC": "t", "NUM": ["1", "2"]})
    assert line.body == 'box topic read "$TOPIC" -n "$NUM" "$NUM_2"'


def test_reads_prose_before_the_flags_and_numbered_arguments_as_one_that_repeats() -> None:
    page = onboard.read_page("Usage: box MODE FILE...\nChange it.\n\n  -v, --verbose  Say so\n")
    assert [f["names"] for f in page["flags"]] == [["-v", "--verbose"]]
    found = onboard.read_usage("<id-1> [id-2] ... [id-n] [flags]", {})["arguments"]
    assert list(found) == ["ID"] and found["ID"]["repeats"] is True
