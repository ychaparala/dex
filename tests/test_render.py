"""Structured answers: only an exact one becomes a command, whatever the model wrote."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys

import pytest

from dex import parse, safety
from dex.render import KINDS, RefusedError, Table, render


def slot(name: str, kind: str = "shell", default: str = "<x>") -> dict[str, str]:
    return {"name": name, "default": default, "kind": kind}


TABLE: Table = {
    "t.version": ([], "t --version"),
    "t.copy": ([slot("SRC"), slot("DEST")], 't cp "$SRC" "$DEST"'),
    "t.note": ([slot("NOTE", default="")], 't note "$NOTE"'),
    "t.note.sql": ([slot("NOTE", "sql", "")], "t -c \"select '$NOTE'\""),
    "t.rm": ([slot("DIR")], 'rm -rf "$DIR"'),
    **{f"t.{kind}": ([slot("V", kind)], f't {kind} "$V"') for kind in KINDS},
}


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ('@t.copy ["a.csv","<dest>"]', ("t.copy", 'SRC=a.csv DEST=<dest> && t cp "$SRC" "$DEST"')),
        (
            '@t.copy [ "a b", "it\'s" ] \n',
            ("t.copy", 'SRC=\'a b\' DEST="it\'s" && t cp "$SRC" "$DEST"'),
        ),
        (
            '@t.copy ["\\ud83d\\ude00","é"]',
            ("t.copy", "SRC='😀' DEST='é' && t cp \"$SRC\" \"$DEST\""),
        ),
        ("@t.version []", ("t.version", "t --version")),
        ('@t.note [""]', ("t.note", "NOTE='' && t note \"$NOTE\"")),
        ('@t.note.sql [""]', ("t.note.sql", "NOTE='' && t -c \"select '$NOTE'\"")),
        ("!df -h /", (None, "df -h /")),
        ("!@t.version []", (None, "@t.version []")),
        ("!! -f x", (None, "! -f x")),
    ],
)
def test_accepted(answer: str, expected: tuple[str | None, str]) -> None:
    assert render(answer, TABLE) == expected


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("", "no @ or ! tag"),
        ("df -h /", "no @ or ! tag"),
        (' @t.copy ["a","b"]', "no @ or ! tag"),
        ('`@t.copy ["a","b"]`', "no @ or ! tag"),
        ("!", "no command"),
        ("! \n", "no command"),
        ("@", "id is unknown"),
        ('@unknown ["x"]', "id is unknown"),
        ("@unknown FILE=x && rm -rf /", "id is unknown"),
        ('@T.COPY ["a","b"]', "id is unknown"),
        ('@t.copy["a","b"]', "id is unknown"),
        ('@t.copy\t["a","b"]', "one line of plain text"),
        ("@t.copy", "one JSON array"),
        ('@t.copy ["a","b"', "one JSON array"),
        ('@t.copy ["a","b"] && rm -rf /', "one JSON array"),
        ('@t.copy ["a"]["b"]', "one JSON array"),
        ("@t.copy ['a','b']", "one JSON array"),
        ("@t.copy SRC=a DEST=b", "one JSON array"),
        ('@t.copy {"SRC":"a","DEST":"b"}', "one JSON array"),
        ('@t.copy "ab"', "one JSON array"),
        ("@t.copy NaN", "one JSON array"),
        ('@t.copy ["a","b"]\nrm -rf /', "one line of plain text"),
        ('@t.copy ["a",\n"b"]', "one line of plain text"),
        ('@t.copy ["a","b\x00"]', "one line of plain text"),
        ('@t.copy ["a","b\ud800"]', "one line of plain text"),
        ("@t.copy []", "takes 2 values, not 0"),
        ('@t.copy ["a"]', "takes 2 values, not 1"),
        ('@t.copy ["a","b","c"]', "takes 2 values, not 3"),
        ('@t.version ["a"]', "takes 0 values, not 1"),
        ('@t.copy ["a",1]', "DEST isn't a string"),
        ('@t.copy ["a",null]', "DEST isn't a string"),
        ('@t.copy ["a",["b"]]', "DEST isn't a string"),
        ('@t.copy ["a",""]', "DEST is empty"),
        *(
            (f'@t.copy ["a","b{escape}"]', "DEST holds control characters")
            for escape in (
                *("\\n", "\\r", "\\t", "\\u0000", "\\u001b[2J", "\\u007f", "\\u0085", "\\u2028"),
                *("\\ud800", "\\udc00", "\\ude00\\ud83d", "\\ud83d\\ud83d\\ude00", "\\u202e"),
            )
        ),
    ],
)
def test_refused(answer: str, reason: str) -> None:
    with pytest.raises(RefusedError, match=reason):
        render(answer, TABLE)


@pytest.mark.parametrize(
    "answer",
    [
        "@t.copy " + "[" * 200_000,
        "@t.copy " + "[" * 200_000 + "]" * 200_000,
        '@t.copy ["a",' + '{"a":' * 100_000,
        "@t.copy [" + "9" * 100_000 + ',"b"]',
        '@t.copy ["' + "\\" * 1_000_001 + '"]',
        "@" + "x" * 1_000_000,
        '@t.sql ["' + "$" * 1_000_000 + '$("]',
    ],
)
def test_huge_or_deep_answers_are_refused(answer: str) -> None:
    with pytest.raises(RefusedError):
        render(answer, TABLE)


@pytest.mark.parametrize("answer", ['@t.copy ["a","b"]', "!df -h /"])
def test_a_cut_off_answer_is_refused(answer: str) -> None:
    with pytest.raises(RefusedError, match="cut off"):
        render(answer, TABLE, truncated=True)


SPLICED = ["a' or 1=1", 'a"b', "a;b", "a`id`", "$(id)", "a\\"]


@pytest.mark.parametrize(
    ("kind", "good", "bad"),
    [
        ("shell", ["a b", *SPLICED], []),
        ("sql", ["orders/2025-*.csv", "a > 1", "s3://<bucket>/<key>", "é"], SPLICED),
        ("jq", [".a.b", "user#42", "$v"], SPLICED),
        ("glob", ["exports/*.csv", "a b"], SPLICED),
        (
            "number",
            ["20", "-1", "0.5"],
            ["1 -- x", "1e3", "\u0661", "20; drop table t", "s3://<n>"],
        ),
        ("unquoted", ["data-prod", "arn:aws:iam::1:role/x"], ["a b", "*", "~", "$X", *SPLICED]),
    ],
)
def test_slot_kinds(kind: str, good: list[str], bad: list[str]) -> None:
    for value in [*good, "<value>"]:
        assert render(f"@t.{kind} {json.dumps([value])}", TABLE)[0] == f"t.{kind}", value
    for value in bad:
        with pytest.raises(RefusedError, match=f"V isn't safe as {kind}"):
            render(f"@t.{kind} {json.dumps([value])}", TABLE)


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash isn't installed")
@pytest.mark.parametrize(
    "value",
    [
        "$HOME",
        "$(id)",
        "`id`",
        "a'b\"c",
        "'; id; '",
        "\\",
        "a\\'b",
        '{"a": "b c"}',
        "a && b",
        "~x y",
    ],
)
def test_a_shell_value_reaches_the_command_unchanged(value: str) -> None:
    table: Table = {"echo": ([slot("V")], 'printf %s "$V"')}
    line = render(f"@echo {json.dumps([value])}", table)[1]
    assert parse.parse(line).line == line
    out = subprocess.run(  # nosec B603 B607  # a fixed shell; the value is what's under test
        ["bash", "-c", line], capture_output=True, text=True, check=True
    ).stdout
    assert out == value


def test_a_rendered_destructive_command_still_warns() -> None:
    assert safety.check(render('@t.rm ["build"]', TABLE)[1])


def test_import_stays_light() -> None:
    slow = ("pathlib", "typing", "contextlib", "subprocess", "shutil", "importlib.util")
    code = (
        f"import sys\nfor m in {slow!r}: sys.modules.pop(m, None)\n"
        "import dex.render\nprint(' '.join(sys.modules))"
    )
    out = subprocess.run(  # nosec B603
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout
    assert not set(slow) & set(out.split())
