"""The model's answer, the values it may bring, and the tables dex ships."""

from __future__ import annotations

import json
import re
import zlib
from pathlib import Path
from typing import Any

import pytest
import ship_tables

from dex import parse, table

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
    ],
)
def test_a_value_the_request_lacks(name: str, value: str, request_: str, kept: bool) -> None:
    want = value if kept else table.placeholder(name)
    assert table.ground({name: value}, PARTS, request_) == {name: want}


def test_repeated_values_share_one_placeholder() -> None:
    values = {"TOPIC": ["a1", "b1", "orders"]}
    assert table.ground(values, PARTS, "read orders") == {"TOPIC": ["<topic>", "orders"]}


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
