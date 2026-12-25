"""The template search, its index file, and how the training code builds and measures it."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import zlib
from pathlib import Path
from typing import Any

import pytest

from dex import prompt, search
from dex.render import Table
from tests.test_training import nl2sh

VAR = {"name": "N", "default": "5", "kind": "number"}
TABLE: Table = {
    "kafka.topics.list": ([], "kafka-topics.sh --list"),
    "kafka.topics.delete": ([], "kafka-topics.sh --delete"),
    "kcat.list": ([], "kcat -L"),
    "duckdb.head": ([VAR], 'duckdb -c "from t limit $N"'),
    "duckdb.sample": ([{**VAR, "name": "ROWS"}], 'duckdb -c "from t limit $ROWS"'),
    "duckdb.tables": ([], 'duckdb -c "show tables"'),
}


def row(tid: str, text: str, intent: int = 0, **values: str) -> dict[str, Any]:
    variables, body = TABLE.get(tid, ([], "uptime"))
    return {
        "tool": tid.partition(".")[0],
        "template_id": tid,
        "text": text,
        "ctx": [],
        "intent_idx": intent,
        "values": values,
        "cmd": nl2sh.assemble(variables, values, body),
    }


ROWS = [
    row("kafka.topics.list", "show all topics", 0),
    row("kafka.topics.list", "which topics exist on kafka", 1),
    row("kafka.topics.delete", "drop a topic", 0),
    row("kcat.list", "broker metadata via kcat", 0),
    row("kcat.list", "kafka cluster metadata", 1),
    row("duckdb.head", "first 5 rows", 0, N="5"),
    row("duckdb.head", "first 20 rows", 0, N="20"),
    row("duckdb.sample", "peek at 7 records", 0, ROWS="7"),
    row("duckdb.tables", "show the tables", 0),
    row("shell-utils.uptime", "how long has this box been up", 0),
]


@pytest.fixture
def index() -> search.Index:
    return nl2sh.search_index(TABLE, ROWS)  # type: ignore[no-any-return]


def test_ranks_the_likeliest_templates(index: search.Index) -> None:
    ids, best = index.rank("Which TOPICS exist?", 2)
    assert (ids[0], len(ids)) == ("kafka.topics.list", 2)
    assert best > 0
    everything, _ = index.rank("which topics exist", 99)
    assert sorted(everything) == sorted(TABLE)
    assert everything[:2] == ids
    # an id and a body count too, not only the requests
    assert set(index.rank("limit", 2)[0]) == {"duckdb.head", "duckdb.sample"}


@pytest.mark.parametrize("tools", [False, True])
def test_no_known_word_scores_zero_and_ranks_by_id(index: search.Index, tools: bool) -> None:
    assert index.rank("zzz", 3, tools=tools) == (sorted(TABLE)[:3], 0)


def test_the_tool_score_lifts_the_likelier_tool(index: search.Index) -> None:
    request = "show the topics with kcat"  # one duckdb template has most words, but no other does
    plain, best = index.rank(request, 2)
    boosted, same = index.rank(request, 2, tools=True)
    assert plain == ["duckdb.tables", "kafka.topics.list"]
    assert boosted == ["kafka.topics.list", "duckdb.tables"]
    assert best == same  # the score means the same in both searches


def test_a_name_inside_a_longer_word_is_not_the_tool(index: search.Index) -> None:
    assert index.named("run Kafka, then kcat.") == {"kafka", "kcat"}
    assert index.named("kafka-python my-kafka kcat.conf") == set()


def test_index_bytes_do_not_depend_on_order_and_load_back(tmp_path: Path) -> None:
    data = search.dump(nl2sh.search_index(TABLE, ROWS))
    turned = dict(reversed(TABLE.items()))
    assert search.dump(nl2sh.search_index(turned, reversed(ROWS))) == data
    path = tmp_path / "index"
    path.write_bytes(data)
    loaded = search.load(str(path))
    assert search.dump(loaded) == data
    for r in ROWS:
        for tools in (False, True):
            built = nl2sh.search_index(TABLE, ROWS).rank(r["text"], 6, tools=tools)
            assert loaded.rank(r["text"], 6, tools=tools) == built


def test_left_out_ranks_as_if_the_rows_were_never_there() -> None:
    """The word counts, lengths and tool names all lose them, and get them back."""
    out, rest = ROWS[3:5], ROWS[:3] + ROWS[5:]
    index, fresh = nl2sh.search_index(TABLE, ROWS), nl2sh.search_index(TABLE, rest)
    before = search.dump(index)
    with nl2sh.left_out(index, out):
        assert search.dump(index) != before
        assert index.lengths == fresh.lengths
        assert index.names["kafka"]["kcat"] == 0  # a request for kcat had said kafka
        for r in ROWS:
            for tools in (False, True):
                assert index.rank(r["text"], 6, tools=tools) == fresh.rank(
                    r["text"], 6, tools=tools
                )
        with pytest.raises(ZeroDivisionError), nl2sh.left_out(index, ROWS[:1]):
            raise ZeroDivisionError
        assert index.lengths == fresh.lengths
    assert search.dump(index) == before


GOOD = {
    "ids": ["a.b"],
    "values": [0],
    "threshold": 1.5,
    "words": {"a": [0, 1]},
    "names": {"a": {"a": 1}},
}
BAD_FIELDS: dict[str, tuple[object, ...]] = {
    "values": ([], [0, 0], [-1], [True], ["1"], {"0": 1}, 1),
    "threshold": ("1", True, [], {}),
}


def test_the_smallest_good_index_loads(tmp_path: Path) -> None:
    """So each bad one below fails for its own fault."""
    (tmp_path / "index").write_bytes(zlib.compress(json.dumps(GOOD).encode()))
    index = search.load(str(tmp_path / "index"))
    assert (index.values, index.threshold) == ([0], 1.5)


@pytest.mark.parametrize(
    "data",
    [
        None,
        b"not compressed",
        zlib.compress(b"not json"),
        zlib.compress(b"[]"),
        *(
            zlib.compress(json.dumps({**GOOD, key: bad}).encode() if bad is not None else b"{}")
            for key, values in BAD_FIELDS.items()
            for bad in values
        ),
        zlib.compress(b'{"ids":[],"values":[],"threshold":1,"words":{},"names":{}}'),
        zlib.compress(b'{"ids":[1],"values":[0],"threshold":1,"words":{},"names":{"a":{"a":1}}}'),
        zlib.compress(
            b'{"ids":["a.b"],"values":[0],"threshold":1,"words":{"a":[0]},"names":{"a":{"a":1}}}'
        ),
        zlib.compress(
            b'{"ids":["a.b"],"values":[0],"threshold":1,"words":{"a":[7,1]},"names":{"a":{"a":1}}}'
        ),
        zlib.compress(
            b'{"ids":["a.b"],"values":[0],"threshold":1,"words":{"a":[0,"x"]},"names":{"a":{"a":1}}}'
        ),
        zlib.compress(b'{"ids":["a.b"],"values":[0],"threshold":1,"words":{},"names":{"a":{}}}'),
        zlib.compress(
            b'{"ids":"ab","values":[0,0],"threshold":1,"words":{},"names":{"a":{"a":1}}}'
        ),
        zlib.compress(
            b'{"ids":["a.b"],"values":[0],"threshold":1,"words":{"a":[-1,1]},"names":{"a":{"a":1}}}'
        ),
        zlib.compress(
            b'{"ids":["a.b"],"values":[0],"threshold":1,"words":{"a":[0,0]},"names":{"a":{"a":1}}}'
        ),
        zlib.compress(
            b'{"ids":["a.b"],"values":[0],"threshold":1,"words":{"a":[0,1.5]},"names":{"a":{"a":1}}}'
        ),
        zlib.compress(
            b'{"ids":["a.b"],"values":[0],"threshold":1,"words":{"a":{}},"names":{"a":{"a":1}}}'
        ),
    ],
)
def test_a_missing_or_broken_index_is_a_clear_error(tmp_path: Path, data: bytes | None) -> None:
    path = tmp_path / "index"
    if data is not None:
        path.write_bytes(data)
    with pytest.raises(search.SearchError, match="dex's search index can't be read"):
        search.load(str(path))


def test_search_brings_no_slow_import() -> None:
    slow = ("pathlib", "typing", "contextlib", "subprocess", "shutil", "importlib.util")
    code = (
        f"import sys\nfor m in {slow!r}: sys.modules.pop(m, None)\n"
        "from dex import search\nprint(*sys.modules)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "dex.search" in out.stdout.split()
    assert not set(slow) & set(out.stdout.split())


def test_the_threshold_is_the_score_95_percent_reach(monkeypatch: pytest.MonkeyPatch) -> None:
    index = nl2sh.search_index(TABLE, ROWS)
    rows = [row("kcat.list", str(k)) for k in range(40)] + [row("shell-utils.uptime", "-1")]
    monkeypatch.setattr(index, "rank", lambda text, n: ([], float(text) + 0.129))
    groups = [(r["template_id"], k) for k, r in enumerate(rows)]
    assert nl2sh.threshold(index, rows, groups) == 2.12  # 38 of 40; the free-text row is no part


def test_phrasing_groups_join_an_intent_and_near_duplicates() -> None:
    rows = [
        row("kcat.list", "alpha beta", 0),
        row("kcat.list", "gamma delta", 0),  # the same intent
        row("kcat.list", "gamma delta 5", 1),  # most of the last one's words
        row("kcat.list", "something else entirely", 2),
        row("kafka.topics.list", "alpha beta", 0),  # another template
    ]
    k, t = "kcat.list", "kafka.topics.list"
    assert nl2sh.phrasing_groups(rows) == [(k, 0), (k, 0), (k, 0), (k, 3), (t, 4)]


def test_pilot_groups_are_fixed_and_leave_every_template_one() -> None:
    groups = [(f"t{i}", n) for i in range(50) for n in range(1 + i % 6)]
    rows = [{"text": f"{tid} w{n}"} for tid, n in groups]
    held = nl2sh.pilot_groups(rows, groups)
    assert held == nl2sh.pilot_groups(rows[::-1], groups[::-1])
    assert len(held) == round(0.2 * len(groups))
    assert {tid for tid, _ in set(groups) - held} == {tid for tid, _ in groups}


def test_the_pilot_split_keeps_the_same_request_on_one_side() -> None:
    """Whatever the template, word order and numbers; sharing only some words joins nothing."""
    groups = [(f"{side}{i}", n) for i in range(50) for n in range(3) for side in "ab"]
    rows = [
        {"text": f"w{i} x{n} 5" if side == "a" else f"7 X{n}, w{i}"}
        for i in range(50)
        for n in range(3)
        for side in "ab"
    ]
    units = nl2sh.split_units(rows, groups)
    assert units["a4", 1] == units["b4", 1] == {("a4", 1), ("b4", 1)}
    held = nl2sh.pilot_groups(rows, groups)
    assert len(held) == 60
    assert {(tid[1:], n) for tid, n in held if tid[0] == "a"} == {
        (tid[1:], n) for tid, n in held if tid[0] == "b"
    }
    # a chain of same requests is one unit, and one that holds a template's every group stays in
    chained = nl2sh.split_units(
        [{"text": t} for t in ("p", "p", "q", "q")], [("a", 0), ("b", 1), ("b", 1), ("c", 3)]
    )
    assert chained["a", 0] == chained["c", 3] == {("a", 0), ("b", 1), ("c", 3)}
    assert nl2sh.pilot_groups([{"text": "p"}] * 2, [("a", 0), ("b", 1)]) == set()


def test_right_ids_are_the_templates_that_can_write_the_command() -> None:
    """Another template counts if the row's values make it the same command and fit its slots."""
    table = {**TABLE, "duckdb.word": ([{**VAR, "name": "W"}], 'duckdb -c "from t limit $W!"')}
    rows = [row("duckdb.head", "first 5 rows", N="5"), row("kcat.list", "metadata")]
    assert nl2sh.right_ids(rows, table) == [
        {"duckdb.head": '@duckdb.head ["5"]', "duckdb.sample": '@duckdb.sample ["5"]'},
        {"kcat.list": "@kcat.list []"},
    ]
    odd = row("duckdb.head", "first few rows", N="few")  # its slot takes only a number
    assert nl2sh.right_ids([odd], table) == [{}]


def test_a_list_with_only_another_right_id_is_no_miss(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Counted by hand: with own.a's one phrasing out, only same.b is listed for it."""
    others: dict[str, Any] = {f"other.t{i:02}": ([], f"prog{i}") for i in range(12)}
    table = {
        "own.a": ([VAR], 'zip "$N"'),
        "same.b": ([{**VAR, "name": "ROWS"}], 'zip "$ROWS"'),
        "zz.c": ([VAR], 'tar "$N"'),
        **others,
    }

    def make(tid: str, text: str, intent: int, **values: str) -> dict[str, Any]:
        cmd = nl2sh.assemble(table[tid][0], values, table[tid][1])
        return {**row("kcat.list", text, intent, **values), "template_id": tid, "cmd": cmd}

    rows = [make("own.a", "squash 5", 0, N="5"), make("same.b", "squash hard 5", 0, ROWS="5")]
    rows += [make("zz.c", "qqq 9", 0, N="9")]  # no list can hold it: nothing else knows its words
    rows += [make(tid, f"filler{i}", 0) for i, tid in enumerate(others)]
    monkeypatch.setattr(nl2sh, "ALSO_RIGHT", os.devnull)
    monkeypatch.setattr(nl2sh, "load_tools", lambda: {})
    monkeypatch.setattr(nl2sh, "template_table", lambda tools: (table, []))
    monkeypatch.setattr(nl2sh, "train_rows", lambda tools: [({}, r) for r in rows])
    held = ("other.t11", len(rows) - 1)
    monkeypatch.setattr(nl2sh, "pilot_groups", lambda rows, groups: {held})
    assert nl2sh.search_misses(argparse.Namespace(out=None)) == 0
    # A filler alone knows its word, so its list is the first ids in order: t00 to t04 at 5,
    # t00 to t09 at 10. own.a and same.b always find each other, so only their own ids are absent.
    counts = [re.split(r"  +", line) for line in capsys.readouterr().out.splitlines()[2:6]]
    counted = [(re.findall(r"\d+", " ".join(c))[:4], c[-1]) for c in counts]
    at_5, at_10 = (["5", "14", "7", "7"], "9"), (["10", "14", "12", "2"], "4")
    assert counted == [at_5, at_10, at_5, at_10]


def test_index_and_misses_commands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(nl2sh, "ALSO_RIGHT", os.devnull)
    monkeypatch.setattr(nl2sh, "load_tools", lambda: {})
    monkeypatch.setattr(nl2sh, "template_table", lambda tools: (TABLE, []))
    monkeypatch.setattr(nl2sh, "train_rows", lambda tools: [({}, r) for r in ROWS])
    groups = nl2sh.phrasing_groups(ROWS)
    held = nl2sh.pilot_groups(ROWS, groups)
    assert held
    out = tmp_path / "index"
    for pilot in (False, True):
        assert nl2sh.write_index(argparse.Namespace(out=str(out), pilot=pilot)) == 0
        kept = [r for r, g in zip(ROWS, groups, strict=True) if not (pilot and g in held)]
        index = nl2sh.search_index(TABLE, kept)
        assert index.values == [len(TABLE[tid][0]) for tid in index.ids]
        kept_groups = [g for g in groups if not (pilot and g in held)]
        # each covered request's best score with its group's rows gone; under 20 rows, the lowest
        lowest = min(
            nl2sh.search_index(
                TABLE, [r for r, h in zip(kept, kept_groups, strict=True) if h != g]
            ).rank(row["text"], 1)[1]
            for row, g in zip(kept, kept_groups, strict=True)
            if g[0] in TABLE
        )
        index.threshold = math.floor(lowest * 100) / 100
        assert out.read_bytes() == search.dump(index)

    assert nl2sh.search_misses(argparse.Namespace(out=str(tmp_path / "misses"))) == 0
    records = [json.loads(line) for line in (tmp_path / "misses").read_text().splitlines()]
    assert sorted(r["request"] for r in records) == sorted(
        r["text"] for r in ROWS if r["template_id"] in TABLE
    )
    for r in records:
        group = tuple(r["group"])
        assert r["pilot"] == (group in held)
        left = [x for x, g in zip(ROWS, groups, strict=True) if g != group and g not in held]
        fresh = nl2sh.search_index(TABLE, left)
        assert fresh.rank(r["request"], 10) == (r["plain"], r["best"])
        assert fresh.rank(r["request"], 10, tools=True) == (r["boosted"], r["best"])
    assert "own id absent" in capsys.readouterr().out

    monkeypatch.setattr(nl2sh, "template_table", lambda tools: (TABLE, ["a bad table"]))
    assert nl2sh.write_index(argparse.Namespace(out=None, pilot=False)) == 1
    assert nl2sh.search_misses(argparse.Namespace(out=None)) == 1
    assert capsys.readouterr().out.endswith("a bad table\na bad table\n")


def test_the_list_shows_each_command_and_cuts_only_the_longest() -> None:
    bodies = {"a.b": "short", "a.c": "x" * 500 + " --dry-run", "a.d": "y" * 700, "a.e": "z" * 100}
    table: Table = {tid: ([VAR], body) for tid, body in bodies.items()}
    assert search.lines(["a.e", "a.b"], table) == ["a.e/1 " + "z" * 100, "a.b/1 short"]  # as ranked
    shown = search.lines(list(table), table)
    assert [shown[0], shown[3]] == ["a.b/1 short", "a.e/1 " + "z" * 100]
    assert len(shown[1]) == len(shown[2])
    assert prompt.LIST_CHARS - 1 <= sum(map(len, shown)) <= prompt.LIST_CHARS
    assert re.fullmatch(r"a\.c/1 x+\.\.\.x+ --dry-run", shown[1])
    with pytest.raises(search.SearchError, match="don't match"):
        search.lines(["a.gone"], table)


def test_every_shipped_template_can_be_listed() -> None:
    """One line each with nothing in it that reads as a cut, and the longest ones still fit."""
    table, _ = nl2sh.template_table(nl2sh.load_tools())
    for tid, (slots, body) in table.items():
        assert search.lines([tid], table) == [f"{tid}/{len(slots)} {body}"]
        assert "\n" not in body
        assert "..." not in body
    longest = sorted(table, key=lambda tid: len(tid) + len(table[tid][1]))[-prompt.LISTED :]
    assert sum(map(len, search.lines(longest, table))) <= prompt.LIST_CHARS
