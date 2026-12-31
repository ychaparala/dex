"""The model's answer, the values it may bring, and the tables dex ships."""

from __future__ import annotations

import json
import random
import re
import shlex
import subprocess
import zlib
from pathlib import Path
from typing import Any

import pytest
import ship_tables

from dex import parse, safety, table

TOPIC: dict[str, Any] = {
    "kind": "positional",
    "write": "{}",
    "type": "text",
    "repeats": True,
    "order": 1,
}
FORMAT: dict[str, Any] = {
    "kind": "value", "write": "-f {}", "type": "choice", "choices": ["json"], "repeats": None,
}  # fmt: skip
PARTS = {"TOPIC": TOPIC, "FORMAT": FORMAT}
TABLE = {"options": {}, "apart": [], "entries": {"box read": {"parts": PARTS}}}


def shipped() -> dict[str, dict[str, Any]]:
    """Every shipped table by name."""
    files = sorted(Path(table.TABLES).glob("*.json.z"))
    return {f.name.removesuffix(".json.z"): table._read(str(f)) for f in files}


@pytest.mark.parametrize(
    "character",
    [
        *"\n\r\t\x00\x1b\x7f\x85\xad\u2028\ud800\u202e\u200b\u200d\u2060\u2066\ufeff",
        "\U000e0041",
    ],
)
def test_unreadable_characters_are_refused(character: str) -> None:
    with pytest.raises(ValueError, match="TOPIC holds characters that can't be seen"):
        table.build_line(TABLE, "box read", {"TOPIC": f"a{character}b"})
    with pytest.raises(ValueError, match="one line of readable text"):
        table.read_answer(f"box read TOPIC='a{character}b'", {"box": TABLE}.get)


def test_other_scripts_are_fine() -> None:
    assert table.build_line(TABLE, "box read", {"TOPIC": "é 😀"}).values == {"TOPIC": "é 😀"}


@pytest.mark.parametrize(
    ("name", "value", "request_", "kept"),
    [
        ("TOPIC", "orders", "read Orders", True),
        ("TOPIC", "orders", "read payments", False),
        ("TOPIC", "3", "partition three", True),
        ("TOPIC", "4", "the fourth one", True),
        ("TOPIC", "configmaps", "show config maps", True),
        ("TOPIC", "pods", "the pod x", True),
        ("TOPIC", "/dev/null", "throw it away", True),
        ("TOPIC", "<topic>", "read it", True),
        ("FORMAT", "json", "machine readable", True),  # one of the choices
        ("SQL", "select * from orders limit 5", "five orders", True),
        ("SQL", "select * from cakes", "best seller", False),
        ("SQL", ".tables", "what is in it", True),
        ("SPEED", "fast", "read it", False),  # build_line refuses the name
        ("TOPIC", "TBD", "create a topic, name TBD", False),  # a value left for later
        ("TOPIC", "later", "read a topic, name later", False),
        ("TOPIC", "topic", "read the topic, topic to come", False),
    ],
)
def test_a_value_the_request_lacks(name: str, value: str, request_: str, kept: bool) -> None:
    want = value if kept else table.placeholder(name)
    assert table.ground({name: value}, PARTS, request_) == {name: want}


def test_repeated_values_share_one_placeholder() -> None:
    values = {"TOPIC": ["a1", "b1", "orders"]}
    assert table.ground(values, PARTS, "read orders") == {"TOPIC": ["<topic>", "orders"]}


@pytest.mark.parametrize("value", ["", " "])
def test_an_empty_value_is_only_kept_for_an_option_that_isnt_needed(value: str) -> None:
    parts = {**PARTS, "SUFFIX": {**FORMAT, "choices": []}, "GROUP": {**FORMAT, "needed": True}}
    values = {"TOPIC": value, "SUFFIX": value, "GROUP": value}
    want = {"TOPIC": "<topic>", "SUFFIX": value, "GROUP": "<group>"}
    assert table.ground(values, parts, "delete the topic") == want
    assert table.ground({"TOPIC": ["orders", value]}, parts, "delete orders") == {
        "TOPIC": ["orders", "<topic>"]
    }


def test_an_empty_value_of_every_destructive_command_becomes_a_placeholder() -> None:
    seen = 0
    for data in shipped().values():
        for command, entry in data["entries"].items():
            for name, part in table.parts_of(data, command).items():
                held = part["kind"] == "positional" or part.get("needed")
                if entry.get("destructive") and held and part["kind"] != "switch":
                    answer = table.answer_line(f"{command} {name}=", "delete it")
                    assert answer and answer[1].values[name] == table.placeholder(name), command
                    seen += 1
    assert seen > 50


def test_a_program_no_table_has() -> None:
    assert table.load("../programs") is None
    with pytest.raises(ValueError, match="no known tool"):
        table.answer_line("../programs x", "x")


# The design's list. A new field here needs the maintainer's word: it ships.
PART_FIELDS = {
    "kind", "write", "type", "choices", "needed", "repeats", "order", "early", "together", "omit",
    "raw", "destructive",
}  # fmt: skip


def test_the_shipped_tables_hold_no_other_field_and_no_vendor_text() -> None:
    """Only names, the way each is written, and choices: nothing with the CLI's own sentences."""
    tables = shipped()
    assert tables
    for name, data in tables.items():
        assert data.keys() == {"options", "apart", "entries"}, name
        groups = [data["options"]]
        for command, entry in data["entries"].items():
            assert entry.keys() <= {"parts", "apart", "flags_first", "destructive"}, command
            assert re.fullmatch(r"\S+( \S+){0,7}", command), command
            groups.append(entry["parts"])
        for part_name, part in (item for group in groups for item in group.items()):
            assert part.keys() <= PART_FIELDS, (name, part_name)
            assert part["kind"] in ("positional", "value", "switch")
            assert part["type"] in ("text", "choice", "path", *table.VALID)
            assert re.fullmatch(r"(-- )?\S+( \{\})?", part["write"]), part["write"]
            shape = r"\S+" if part["kind"] == "switch" else r"[A-Z][A-Z0-9_]*"
            assert re.fullmatch(shape, part_name), part_name
            assert not any(re.search(r"\s", choice) for choice in part.get("choices", []))
            facts = {k: v for k, v in part.items() if k not in ("kind", "type", "write", "choices")}
            assert all(v is None or type(v) in (bool, int) for v in facts.values()), part_name


def test_duckdb_reads_its_options_before_it_runs_the_query() -> None:
    """`duckdb -c "select 1" -json` prints a box: it runs -c before it gets to -json."""
    data = shipped()["duckdb"]
    for name in ("COMMAND", "F", "COMMAND_VALUE"):
        for switches in (["json"], ["line", "noheader"], ["readonly"]):
            values = {"FILENAME": "a.db", name: "x", "SEPARATOR": ";", "NULLVALUE": "-"}
            words = table.build_line(data, "duckdb", values, switches).body.split()
            write = data["entries"]["duckdb"]["parts"][name]["write"].split()[0]
            assert words.index(write) == len(words) - 2


def test_every_shipped_command_builds_a_line_dex_accepts() -> None:
    programs = {}
    for name, data in shipped().items():
        for command in data["entries"]:
            programs[command.split()[0]] = name
            line = table.build_line(data, command, {}).text
            assert parse.parse(line).line == line
            for part_name, part in table.parts_of(data, command).items():
                switch = part["kind"] == "switch"
                values = {} if switch else {part_name: table.placeholder(part_name)}
                table.build_line(data, command, values, [part_name] if switch else [])
    assert table._read(table.PROGRAMS) == programs


def test_shipping_tables_drops_everything_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    vendor = {"help": "SECRET", "default": "SECRET", "assumed": True}
    entry = {"purpose": "SECRET", "same_as": "box", "destructive": True, "apart": [["a", "b"]]}
    full = {
        "tool": "box",
        "version": "SECRET",
        "root": "box",
        "options": {"FORMAT": FORMAT | vendor},
        "apart": [],
        "entries": {
            "box read": {**entry, "parts": {"TOPIC": TOPIC | vendor}},
            "crate": {**entry, "parts": {}},
        },
    }
    source, out = tmp_path / "in", tmp_path / "out"
    source.mkdir()
    out.mkdir()
    (source / "box.json").write_text(json.dumps(full))
    (out / "gone.json.z").write_bytes(b"")
    monkeypatch.setattr(table, "TABLES", str(out))
    monkeypatch.setattr(table, "PROGRAMS", str(tmp_path / "programs"))
    monkeypatch.setattr("sys.argv", ["ship_tables.py", str(source)])
    ship_tables.main()
    assert "1 tables, 2 programs" in capsys.readouterr().out
    assert [f.name for f in out.iterdir()] == ["box.json.z"]
    assert b"SECRET" not in zlib.decompress((out / "box.json.z").read_bytes())
    kept = {"destructive": True, "apart": [["a", "b"]]}
    assert table.load("crate") == {
        "options": {"FORMAT": FORMAT},
        "apart": [],
        "entries": {
            "box read": {**kept, "parts": {"TOPIC": TOPIC}},
            "crate": {**kept, "parts": {}},
        },
    }
    (source / "other.json").write_text(json.dumps(full))
    with pytest.raises(SystemExit, match="box is in two tables: box and other"):
        ship_tables.main()
    assert (out / "box.json.z").exists()  # nothing was replaced
    monkeypatch.setattr("sys.argv", ["ship_tables.py", str(tmp_path / "none")])
    with pytest.raises(SystemExit, match="usage"):
        ship_tables.main()


PILOT = Path(ship_tables.__file__).parent / "pilot"
DOLLAR_LIMIT = "select '$1', `a`, \"b\\c\" from t where a !~ 'x!y' and b != 1 limit 3;"


TOKEN = re.compile(
    r"""(?P<single>'[^']*')|(?P<double>"(?:[^"\\]|\\.)*")|(?P<hole>(?<==)<[a-z0-9][a-z0-9-]*>(?=\s))"""
    r"|(?P<home>(?<==)~(?=[/\s]))|(?P<and> && )|(?P<space> )|(?P<plain>[A-Za-z0-9_./:@%+,=-]+)"
)
INSIDE = re.compile(r"""\\(["\\$`])|\$([A-Z][A-Z0-9_]*)|(!(?=[ =])|[^"\\$`!])""")


def shell_words(line: str) -> list[str]:
    """The words a line gives its program, read without a shell. HOME stays ``~``.

    Fails on everything else a shell would act on, also the ``!`` that recalls a command at a
    prompt.
    """
    values = {"HOME": "~"}
    words, at = [""], 0
    while at < len(line):
        token = TOKEN.match(line, at)
        assert token, f"a shell would act on {line[at : at + 20]!r} in {line!r}"
        at, kind, text = token.end(), token.lastgroup, token[0]
        if kind == "and":
            values |= dict(word.split("=", 1) for word in words)
            words = [""]
        elif kind == "space":
            words.append("")
        elif kind == "double":
            end = 1
            while end < len(text) - 1:
                piece = INSIDE.match(text, end)
                assert piece, f"a shell would act on {text[end:]!r} in {line!r}"
                words[-1] += values[piece[2]] if piece[2] else piece[1] or piece[3]
                end = piece.end()
        else:
            words[-1] += text[1:-1] if kind == "single" else text
    return words


def meant(line: table.Line) -> list[str]:
    """The words the program should get: each ``"$NAME"`` of the body is its value."""
    return [
        re.sub(r'"\$(\w+)"', lambda name: line.values[name[1]], w) for w in line.body.split(" ")
    ]


@pytest.mark.parametrize(
    "line",
    [
        "a $(b)",
        "a `b`",
        "a > b",
        "a; b",
        "a | b",
        "a *",
        'a "`b`"',
        'a "$(b)"',
        'a "!b"',
        "a !b",
        "A='b",
    ],
)
def test_the_parser_refuses_what_a_shell_would_act_on(line: str) -> None:
    with pytest.raises(AssertionError, match="a shell would act on"):
        shell_words(line)


def sql_line(query: str, **others: str) -> table.Line:
    """A line as build_line writes it for a command that takes a query."""
    values = {**others, "SQL": query}
    return table.Line(values, " ".join(["box", *(f'--{n}="${n}"' for n in values)]), False)


@pytest.mark.parametrize(
    ("query", "line"),
    [
        (
            "select * from 'sales.parquet' limit 20",
            "FILE=sales.parquet LIMIT=20 && box --SQL=\"select * from '$FILE' limit $LIMIT\"",
        ),
        (
            "copy (select * from 'a.csv') to 's3://b/<day>/c' (format parquet)",
            "FILE=a.csv FILE_2='s3://b/<day>/c' && "
            "box --SQL=\"copy (select * from '$FILE') to '$FILE_2' (format parquet)\"",
        ),
        (
            "select * from 'my a.csv' x join 'my a.csv' y using (id)",
            "FILE='my a.csv' && box --SQL=\"select * from '$FILE' x join '$FILE' y using (id)\"",
        ),
        (
            DOLLAR_LIMIT,
            'LIMIT=3 && box --SQL="select \'\\$1\', \\`a\\`, \\"b\\\\c\\" from t where a '
            """\"'!'\"~ 'x\"'!'\"y' and b != 1 limit $LIMIT;\"""",
        ),
    ],
)
def test_files_and_the_final_limit_of_a_query_come_first(query: str, line: str) -> None:
    assert table.values_first(sql_line(query)).text == line


@pytest.mark.parametrize(
    "query",
    [
        "select id from users where total > 5",  # nothing to take out
        "select * from t where name like '%.csv' or tag = 'v1.0' or mail = 'a@example.com'",
        "select * from t limit <n>",
        "select * from t limit 5 offset 10",
        "select * from (select * from t limit 5) x",
        "select 1 -- from 'a.csv' limit 5",
        """select "x 'a.csv' limit 5""" + '"',
        "select * from 'it''s.csv' limit 5",  # a single quote in the value
        "select * from '~/a.csv' limit 5",  # FILE=~/a.csv would expand
        "the 'a.csv' file limit 5",  # not a query
    ],
)
def test_a_query_that_stays_whole(query: str) -> None:
    line = sql_line(query)
    assert table.values_first(line).text == line.text


def test_a_name_that_is_taken_leaves_the_query_whole() -> None:
    line = sql_line("select * from 'a.csv' limit 5", LIMIT="9")
    assert table.values_first(line).text == line.text
    two = sql_line("select * from 'a.csv'", SQL_2="select * from 'b.csv'")
    assert table.values_first(two).values == {"FILE": "b.csv", "SQL": "select * from 'a.csv'"}


def test_only_a_part_that_holds_a_query_is_split() -> None:
    line = table.Line({"NOTE": "select * from 'a.csv'"}, 'box "$NOTE"', False)
    assert table.values_first(line).text == line.text


def training_queries() -> list[str]:
    """Every query in the training rows, and some that are hard to quote."""
    rows = [
        json.loads(text)
        for file in sorted(PILOT.glob("*.jsonl"))
        for text in file.read_text("utf-8").splitlines()
    ]
    found = [
        query
        for row in rows
        for name, value in (row.get("values") or {}).items()
        if table.QUERY.fullmatch(name)
        for query in ([value] if isinstance(value, str) else value)
    ]
    hard = [
        DOLLAR_LIMIT,
        "select '$(id)', '${HOME}', '\\\\', '\\!', '!!', '!e', '!\"' from 'a b.csv' limit 2",
        "select '`id`' from 's3://b/$x/!!/`y`.csv' where a!=1 or !b limit 2",
        "\\copy t to 'out.csv' csv",
    ]
    return [*dict.fromkeys([*found, *hard])]


def test_both_forms_give_the_program_the_same_query() -> None:
    lines = [sql_line(query) for query in training_queries()]
    assert sum(table.values_first(line).text != line.text for line in lines) > 100
    for line in lines:
        assert shell_words(line.text) == meant(line)
        assert shell_words(table.values_first(line).text) == meant(line)


HOSTILE = [
    "$(id)", "`id`", "${HOME}", "$HOME", '"', "'", "\\", "!!", "!x", "!", "; id", "&& id", "| id",
    ">f", " ", "~/a", "~", "=ls", "'a.csv'", "'s3://b/$x'", " limit 5", "select * from ", "*",
    "{a,b}", "#", "<t>", "é", "%s",
]  # fmt: skip


def test_no_value_can_leave_its_quotes() -> None:
    pick = random.Random(1)
    built = 0
    for data in shipped().values():
        for command in pick.sample(sorted(data["entries"]), min(60, len(data["entries"]))):
            parts = table.parts_of(data, command)
            names = [n for n, p in parts.items() if p["kind"] != "switch"]
            names = pick.sample(names, min(3, len(names)))
            queries = [n for n in parts if table.QUERY.fullmatch(n)]
            values = {n: "".join(pick.choices(HOSTILE, k=4)) for n in names}
            values |= {n: "select 'a.csv'" + "".join(pick.choices(HOSTILE, k=4)) for n in queries}
            try:
                line = table.build_line(data, command, values)
            except ValueError:
                continue
            built += 1
            for form in (line, table.values_first(line)):
                assert shell_words(form.text) == meant(line)
                assert parse.parse(form.text).line == form.text
            assert safety.check(line.text) == safety.check(table.values_first(line).text)
    assert built > 200


def test_both_forms_get_the_same_warnings() -> None:
    more = [
        "drop table a; select 1 limit 5",
        "copy (select 1) to 'a.csv'",
        "delete from 'a.db' limit 1",
    ]
    for query in [*training_queries(), *more]:
        old = sql_line(query)
        new = table.values_first(old)
        assert safety.check(new.text, new.values) == safety.check(old.text, old.values), query
        assert parse.parse(new.text).line == new.text
        assert re.findall("<[a-z-]+>", new.text) == re.findall("<[a-z-]+>", old.text)
        assert shlex.split(new.text)


def test_an_answer_with_a_query_puts_its_values_first() -> None:
    programs = table._read(table.PROGRAMS)
    program = next(p for p in programs if "COMMAND" in parts_with_no_group(p))
    query = "select * from 'sales.parquet' limit 20"
    answer = table.answer_line(
        f"{program} COMMAND={shlex.quote(query)}", "first 20 rows of sales.parquet"
    )
    assert answer
    assert answer[1].values == {"FILE": "sales.parquet", "LIMIT": "20"}


def parts_with_no_group(program: str) -> dict[str, Any]:
    """The parts of a program that is a command itself."""
    data = table.load(program)
    return table.parts_of(data, program) if data and program in data["entries"] else {}


def test_a_placeholder_is_quoted_so_the_shell_writes_no_file(tmp_path: Path) -> None:
    line = table.Line({"FILE": "<file>", "LIMIT": "10"}, 'printf "%s %s" "$FILE" "$LIMIT"', False)
    assert line.text == 'FILE=\'<file>\' LIMIT=10 && printf "%s %s" "$FILE" "$LIMIT"'
    assert parse.parse(line.text).line == line.text
    run = subprocess.run(["bash", "-c", line.text], cwd=tmp_path, capture_output=True, text=True)
    assert (run.stdout, [*tmp_path.iterdir()]) == ("<file> 10", [])
