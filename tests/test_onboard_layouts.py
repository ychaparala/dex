"""Help in other layouts than the usual one, and what a CLI ships for its own completion."""

import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "training"))
import nl2sh
import onboard

from dex.table import build_line

GCLOUD = """NAME
    box jobs run - run a job

SYNOPSIS
    box jobs run (CLUSTER : --region=REGION) [--labels=[KEY=VALUE,...]]
        [BOX_WIDE_FLAG ...] [-- JOB_ARGS ...]

DESCRIPTION
    Run a job somewhere.

POSITIONAL ARGUMENTS
     Cluster resource - The cluster.

     CLUSTER
        ID of the cluster.

     --region=REGION
        Where it is.

FLAGS
     --labels=[KEY=VALUE,...]
        Labels. These work in this order:
        --filter, --limit.

     --old
        (DEPRECATED) An old switch.

     Another group - What stands further left is not about --old.

     --format=FORMAT, -f FORMAT; default="json"
        How to print.
"""

AWS = """NAME
       copy -

DESCRIPTION
       Copies a file, one of these:

       o one

SYNOPSIS
            copy
          <source> <target>
          [--acl <value>]

OPTIONS
       --acl (string)

       Who can read it. Possible values:

       +\x08o private

       +\x08o public-read

       --follow | --no-follow (boolean)

       Follow links.

AVAILABLE COMMANDS
       +\x08o now
"""

JOPT = """This tool reads topics.
Option                                   Description
------                                   -----------
--config <String: name=value>            Settings for the con-
                                           sumer.
--group <String: group id>               REQUIRED: The group.
--limit <Long: number>                   How many. (default: a.
                                           b.C)
--principal [String: principal]          Whose.
"""

ABSL = """Python script for a box.

USAGE: box.py [--global_flags] <command> [--command_flags] [args]

load       Load a file.

           Usage: load <table> <source>

           Examples:
             box.py load t f

           Flags for load:

           /usr/lib/box.py:
             -f,--format: <CSV|JS
               ON>: The format.
             --[no]replace: Erase what is there.
               (default: 'false')
             --label: A label;
               repeat this option to specify a list of values
             --rows: How many.
               (an integer)
"""


def page(text: str, path: str) -> tuple[list[str], dict[str, Any], dict[str, str]]:
    usual = nl2sh.usual_layout(text, path)
    read = onboard.read_page(usual)
    assert read["unparsed"] == []
    flags = {name: (f["value"], f["help"]) for f in read["flags"] for name in f["names"]}
    return nl2sh.usage_forms(usual), flags, read["commands"]


def test_reads_a_manual_page_with_flags_alone_on_their_line() -> None:
    usage, flags, _ = page(GCLOUD, "box jobs run")
    assert usage == ["box jobs run (CLUSTER) [--labels=[KEY=VALUE,...]] [flags] [-- JOB_ARGS ...]"]
    assert flags == {
        "--region": ("REGION", "Where it is."),
        "--labels": (
            "[KEY=VALUE,...]",
            "Labels. These work in this order: --filter, --limit.",
        ),
        "--old": (None, "(DEPRECATED) An old switch."),
        "--format": ("FORMAT", 'How to print. (default "json")'),
        "-f": ("FORMAT", 'How to print. (default "json")'),
    }


def test_reads_a_manual_page_with_types_in_brackets() -> None:
    usage, flags, commands = page(AWS, "box copy")
    assert usage == ["box copy <source> <target> [--acl <value>]"]
    assert flags["--acl"] == ("string", "Who can read it. One of: private, public-read")
    assert flags["--follow"] == flags["--no-follow"] == (None, "Follow links.")
    assert commands == {"now": ""}
    assert nl2sh.about(nl2sh.usual_layout(AWS, "aws s3 copy")) == "Copies a file, one of these"


def test_a_long_list_of_names_is_read_in_a_moment() -> None:
    # Tried in every way, 60 names would take longer than anyone can wait.
    text = GCLOUD.replace("     --old\n", f"     -0, {'A, ' * 60}a b\n\n     --old\n")
    assert page(text, "box jobs run") == page(GCLOUD, "box jobs run")


def test_reads_columns_of_options_and_descriptions() -> None:
    usage, flags, _ = page(JOPT, "box.sh")
    assert usage == ["box.sh [options]"]
    assert flags == {
        "--config": ("key=value", "Settings for the con-sumer."),
        "--group": ("String", "[required] The group."),
        "--limit": ("Integer", "How many. (default: a.b.C)"),
        "--principal": ("[String]", "Whose."),
    }


def test_reads_absl_flags() -> None:
    assert page(ABSL, "box")[2] == {"load": "Load a file."}
    usage, flags, _ = page(ABSL, "box load")
    assert usage == ["box load <table> <source>"]
    assert flags["-f"] == flags["--format"] == ("VALUE", "The format. One of: CSV, JSON")
    assert flags["--replace"][0] is flags["--noreplace"][0] is None
    assert flags["--label"] == ("VALUE", "A label; (repeatable)")
    assert flags["--rows"] == ("int", "How many. (an integer)")


GIT = {
    "box": "usage: box [--dir=<path>] [-p | --paginate] <command> [<args>]\n",
    "box list": "Main Commands\n   log    Show the log\n   stash  Keep changes\n   other  No\n",
    "box log": "usage: box log [<options>] [--] [<path>...]\n\n"
    "    -q, --[no-]quiet      say less\n"
    "    --[no-]touching-texts it has one space\n"
    "    --[no-]author <who>   by this author\n\n"
    "More\n    --[no-]stat           with numbers\n",
    "box stash": "usage: box stash list\n   or: box stash [push [-a | --all] [<path>...]]\n"
    "   or: box stash (yes|no) [<when>]\n",
}


class Help:
    """Validators whose CLI answers with the pages above; `log` lines go to stderr."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp

    def _help(self, exe: str, args: list[str], page: bool = False) -> tuple[int, str]:
        name = " ".join([exe, *args[:-1]] if args[-1] == "-h" else [exe, "list"])
        return (129, GIT[name]) if name in GIT else (1, "not in a repository")


def test_reads_git_style_help_and_subcommands_from_usage_lines(tmp_path: Path) -> None:
    fixes = {"help": "{} -h", "list": "help -a", "only": ["box log", "box stash"]}
    assert onboard.fix_errors(fixes) == []
    val: Any = Help(tmp_path)
    tree = onboard.read_cli({"box": "box"}, val, fixes)
    assert [n for n, p in tree.items() if "failed" in p] == []
    made = onboard.generate("box", {"version": "1", "commands": tree, "parser": None}, fixes)
    assert (made.errors, made.gaps) == ([], [])
    entries = made.table["entries"]
    names = ["log", "stash list", "stash no", "stash push", "stash yes"]
    assert list(entries) == [f"box {name}" for name in names]
    log = entries["box log"]["parts"]
    assert log["AUTHOR"]["write"] == "--author {}"
    assert log["no-author"]["kind"] == log["stat"]["kind"] == "switch"
    assert log["touching-texts"]["help"] == "it has one space"
    assert "all" in entries["box stash push"]["parts"]
    line = build_line(made.table, "box log", {"PATH_VALUE": "a", "DIR": "x"}, ["quiet"])
    assert line.body == 'box --dir="$DIR" log --quiet "$PATH_VALUE"'


def test_an_optional_argument_before_a_double_dash_is_left_out() -> None:
    row = {"kind": "positional", "type": "text", "needed": None, "repeats": None}
    parts = {
        "REF": {**row, "write": "{}", "order": 1},
        "FILE": {**row, "write": "-- {}", "order": 2},
    }
    entry = {"purpose": "", "parts": parts}
    table = {"root": "box", "options": {}, "apart": [], "entries": {"box": entry}}
    assert build_line(table, "box", {"FILE": "f"}).body == 'box -- "$FILE"'


def test_a_log_line_on_stderr_is_no_part_of_a_page(tmp_path: Path) -> None:
    exe = tmp_path / "box"
    exe.write_text("#!/bin/sh\necho 12:00 loading >&2\n[ $1 = --help ] && echo usage: box\n")
    exe.chmod(0o755)
    val = nl2sh.Validators(None, True)
    assert val._help(str(exe), ["--help"], page=True)[1] == "usage: box\n"
    assert "loading" in val._help(str(exe), ["--other"], page=True)[1]


def shipped(folder: Path, exe: str, name: str) -> tuple[str, Path]:
    data = folder / "completion" / exe / name
    data.parent.mkdir(parents=True)
    return str(folder / "bin" / exe), data


def test_reads_the_index_that_aws_completes_from(tmp_path: Path) -> None:
    exe, data = shipped(tmp_path, "aws", "ac.index")
    with sqlite3.connect(data) as db:
        db.execute("create table command_table (command, parent)")
        db.execute(
            "create table param_table"
            " (argname, type_name, command, parent, nargs, positional_arg, required)"
        )
        rows = [("aws", ""), ("s3", "aws"), ("cp", "aws.s3")]
        db.executemany("insert into command_table values (?, ?)", rows)
        params = [
            ("region", "string", "aws", "", None, "0", 0),
            ("paths", "string", "cp", "aws.s3", "2", "1", 1),
            ("size", "long", "cp", "aws.s3", None, "0", 1),
            ("outfile", "string", "cp", "aws.s3", None, "0", 1),
        ]
        db.executemany("insert into param_table values (?, ?, ?, ?, ?, ?, ?)", params)
    facts = nl2sh.Validators(None, True).parameters(exe)
    assert facts and [facts[n]["group"] for n in ("aws", "aws s3", "aws s3 cp")] == [1, 1, 0]
    paths, size, outfile, region = facts["aws s3 cp"]["params"]
    assert (paths["names"], paths["repeats"], paths["needed"]) == ([], True, True)
    assert (size["names"], size["type"], size["needed"]) == (["--size"], "int", True)
    assert (outfile["names"], region["names"]) == ([], ["--region"])
    assert (region["repeats"], region["needed"]) == (False, False)


def test_reads_the_tree_that_gcloud_completes_from(tmp_path: Path) -> None:
    exe, data = shipped(tmp_path, "gcloud", "gcloud_completions.py")
    below = {"commands": {}, "flags": {"--kind": ["a", "b"]}, "positionals": {}}
    tree = {"commands": {"run": below}, "flags": {"--quiet": "bool", "--version": "bool"}}
    data.write_text(f"# a comment\nTREE = {tree!r}\n")
    facts = nl2sh.Validators(None, True).parameters(exe)
    assert facts
    rows = {p["names"][0]: (p["switch"], p["choices"]) for p in facts["gcloud run"]["params"]}
    assert rows == {"--quiet": (True, None), "--kind": (False, ["a", "b"])}


@pytest.mark.parametrize("name", ["GROUPS", "UID", "PPID", "FUNCNAME"])
def test_names_that_bash_sets_are_reserved(name: str) -> None:
    assert nl2sh.reserved_name(name)


def test_a_flag_that_shares_a_short_name_keeps_its_own_facts() -> None:
    base: dict[str, Any] = {
        "needed": False,
        "repeats": False,
        "hidden": False,
        "help": "",
        "choices": None,
    }
    base |= {"switch": False, "default": None}
    params = [
        {**base, "names": ["--from", "-f"], "dest": "from", "type": "datetime"},
        {**base, "names": ["--file", "-f"], "dest": "file", "type": "path"},
    ]
    flags = [{"names": [*p["names"]][::-1], "value": "X", "help": "x"} for p in params]
    page = {"help": "Run", "usage": ["box"], "flags": flags, "unparsed": [], "group": False}
    parser = {"box": {"help": "Run", "group": False, "hidden": False, "params": params}}
    saved = {"version": "1", "commands": {"box": page}, "parser": parser}
    parts = onboard.generate("box", saved, {}).table["entries"]["box"]["parts"]
    assert {n: p["type"] for n, p in parts.items()} == {"FROM": "datetime", "FILE": "path"}


def test_reads_sqlite_and_mysql_flags() -> None:
    page = """Usage: box [OPTIONS] [FILE]
OPTIONS include:
  -A, --all-the-boxes Open all of them.
  -[no]header         turn headers on or off
  -,, --second[=name] Password of the second factor.
  --                  no options after this
"""
    read = onboard.read_page(page)
    assert [f["names"] for f in read["flags"]] == [
        ["-A", "--all-the-boxes"],
        ["-header"],
        ["-noheader"],
        ["--second"],
    ]
    assert read["unparsed"] == ["--                  no options after this"]


def saved(flags: list[dict[str, Any]]) -> dict[str, Any]:
    box = {"help": "Boxes", "usage": ["box [OPTIONS]"], "flags": flags, "unparsed": []}
    return {"version": "1", "parser": None, "commands": {"box": box | {"group": False}}}


def test_corrections_give_a_type_and_keep_a_password_out() -> None:
    flags = nl2sh.read_flags("--port=#  Port number") + nl2sh.read_flags("--password[=name]  Ask")
    fixes: dict[str, Any] = {"switches": ["--password"], "options": {"PORT": {"type": "int"}}}
    table, errors, _, _ = onboard.generate("box", saved(flags), fixes)
    parts = table["entries"]["box"]["parts"]
    assert not errors and {n: p["type"] for n, p in parts.items()} == {
        "PORT": "int",
        "password": "bool",
    }
    assert "assumed" not in parts["PORT"]
    fixes["options"]["PORT"]["type"] = "integer"
    assert onboard.generate("box", saved(flags), fixes).errors == [
        "PORT: no type is called integer"
    ]


def test_asks_each_programs_own_parser(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        nl2sh.Validators,
        "cobra_parse",
        lambda self, exe, argvs: [(Path(exe).name, argv[1]) for argv in argvs],
    )
    val = nl2sh.Validators(None, True)
    argvs = [["cut", "1"], ["sort", "2"], ["cut", "3"], ["look", "4"]]
    found = val.parse_all("/bin/cut", argvs)
    assert found == [("cut", "1"), ("sort", "2"), ("cut", "3"), ("look", "4")]


def test_choices_of_a_field_are_not_those_of_the_whole_value() -> None:
    usage = onboard.read_usage("", {})
    flag = {"names": ["--steps"], "value": "list", "help": "Steps. Type -> (string) One of: A, B"}
    assert not onboard.flag_facts(flag, usage)["choices"]
    flag["help"] = "The key. One of: AES256, aws:kms"
    assert onboard.flag_facts(flag, usage)["choices"] == ["AES256", "aws:kms"]


@pytest.mark.parametrize("repeated", ["!, ", "A, ", "A ", ",, "])
def test_manual_flags_resist_redos(repeated: str) -> None:
    # CodeQL py/redos: this used to backtrack exponentially; it must finish, with no flag, at once.
    text = "NAME\n    box - a box\n\nFLAGS\n -0, " + repeated * 20000 + "!  x\n     Text.\n"
    assert "Options:" not in nl2sh.usual_layout(text, "box")
    text = "NAME\n    box - a box\n\nFLAGS\n     --a=A, B, -c [D, ...]; default=1\n        Text.\n"
    assert "--a=A, B, -c [D, ...]  Text. (default 1)" in nl2sh.usual_layout(text, "box")


GSUTIL = """NAME
  box cp - Copy files

SYNOPSIS
  box cp [-n] src dst

DESCRIPTION
  Copies.

OPTIONS
  -n    Keep what is there
"""

BOOST = """Main options:
  -q [ --query ] arg (=1)  What to run
  --port arg               The port
  --echo                   Print it
"""

FLINK = """  Syntax: run [OPTIONS] <jar>
  "run" action options:
     -c,--class <name>   The class
"""


@pytest.mark.parametrize(
    ("text", "path", "flags"),
    [
        (GSUTIL, "box cp", [(["-n"], None)]),
        (BOOST, "box", [(["-q", "--query"], "VALUE"), (["--port"], "VALUE"), (["--echo"], None)]),
        (FLINK, "box run", [(["-c", "--class"], "<name>")]),
        ("Flags:\n  -r, --raw[=true|false]   No quotes\n", "box", [(["-r", "--raw"], None)]),
    ],
)
def test_reads_a_two_column_manual_boost_and_commons_cli(text: str, path: str, flags: Any) -> None:
    page = onboard.read_page(nl2sh.usual_layout(text, path))
    assert [(f["names"], f["value"]) for f in page["flags"]] == flags
