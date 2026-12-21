"""The template search, its index file, and how the training code builds and measures it."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import zlib
from pathlib import Path
from typing import Any

import pytest

from dex import search
from tests.test_training import nl2sh

VAR = {"name": "N", "default": "5", "kind": "number"}
TABLE = {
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


@pytest.mark.parametrize(
    "data",
    [
        None,
        b"not compressed",
        zlib.compress(b"not json"),
        zlib.compress(b"[]"),
        zlib.compress(b'{"ids":[],"words":{},"names":{}}'),
        zlib.compress(b'{"ids":[1],"words":{},"names":{"a":{"a":1}}}'),
        zlib.compress(b'{"ids":["a.b"],"words":{"a":[0]},"names":{"a":{"a":1}}}'),
        zlib.compress(b'{"ids":["a.b"],"words":{"a":[7,1]},"names":{"a":{"a":1}}}'),
        zlib.compress(b'{"ids":["a.b"],"words":{"a":[0,"x"]},"names":{"a":{"a":1}}}'),
        zlib.compress(b'{"ids":["a.b"],"words":{},"names":{"a":{}}}'),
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
    held = nl2sh.pilot_groups(groups)
    assert held == nl2sh.pilot_groups(reversed(groups))
    assert len(held) == round(0.2 * len(groups))
    assert {tid for tid, _ in set(groups) - held} == {tid for tid, _ in groups}


def test_right_ids_are_the_templates_that_can_write_the_command() -> None:
    """Another template counts if the row's values make it the same command and fit its slots."""
    table = {**TABLE, "duckdb.word": ([{**VAR, "name": "W"}], 'duckdb -c "from t limit $W!"')}
    rows = [row("duckdb.head", "first 5 rows", N="5"), row("kcat.list", "metadata")]
    assert nl2sh.right_ids(rows, table) == [{"duckdb.head", "duckdb.sample"}, {"kcat.list"}]
    odd = row("duckdb.head", "first few rows", N="few")  # no number, so only its own id is left
    assert nl2sh.right_ids([odd], table) == [{"duckdb.head"}]


def test_index_and_misses_commands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(nl2sh, "load_tools", lambda: {})
    monkeypatch.setattr(nl2sh, "template_table", lambda tools: (TABLE, []))
    monkeypatch.setattr(nl2sh, "train_rows", lambda tools: [({}, r) for r in ROWS])
    groups = nl2sh.phrasing_groups(ROWS)
    held = nl2sh.pilot_groups(groups)
    assert held
    out = tmp_path / "index"
    for pilot in (False, True):
        assert nl2sh.write_index(argparse.Namespace(out=str(out), pilot=pilot)) == 0
        kept = [r for r, g in zip(ROWS, groups, strict=True) if not (pilot and g in held)]
        assert out.read_bytes() == search.dump(nl2sh.search_index(TABLE, kept))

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
