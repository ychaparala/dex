"""Run 8's training rows with their template lists, the pilot's scoring files and its report."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from dex import cli, context, prompt, search
from tests.test_finetune import ft
from tests.test_training import nl2sh

N = {"name": "N", "default": "5", "kind": "number"}
F = {"name": "FILE", "default": "<file>", "kind": "shell"}
TABLE: dict[str, Any] = {
    "db.head": ([N], 'db first "$N"'),
    "db.sample": ([{**N, "name": "ROWS"}], 'db first "$ROWS"'),  # the same command as db.head
    "db.drop": ([F], 'db drop "$FILE"'),
    "db.show": ([F], 'db show "$FILE"'),
    "db.stats": ([F], 'db stats "$FILE" --all --json'),
    "tf.apply": ([F], 'tf apply "$FILE"'),
    "tf.plan": ([F], 'tf plan -out="$FILE"'),
    "tf.version": ([], "tf version"),
}
TOOLS = {"db": {"templates": [{"id": "db.drop", "destructive": True}]}}


def row(tid: str, text: str, intent: int, *ctx: str, **values: str) -> dict[str, Any]:
    slots, body = TABLE.get(tid, ([], "uptime"))
    values = values or {v["name"]: "5" if v is N else "x" for v in slots}
    cmd = nl2sh.assemble(slots, values, body)
    fields = {"template_id": tid, "text": text, "ctx": list(ctx), "intent_idx": intent}
    return {**fields, "values": values, "cmd": cmd}


ROWS = [
    row("db.head", "first 5 rows", 0),
    row("db.head", "top 5 lines", 1),
    row("db.sample", "peek at 5 records", 0, "Working directory contains: x", ROWS="5"),
    row("db.sample", "taste 5 entries", 1, ROWS="5"),
    *(row("db.drop", text, k) for k, text in enumerate(["remove table x", "drop x", "erase x"])),
    *(row("db.show", text, k) for k, text in enumerate(["show table x", "display x", "view x"])),
    *(row("db.stats", text, k) for k, text in enumerate(["count sizes", "size of x"])),
    *(row("tf.apply", text, k) for k, text in enumerate(["apply x", "roll out x"])),
    *(row("tf.plan", text, k) for k, text in enumerate(["preview x", "plan x"])),
    *(row("tf.version", text, k) for k, text in enumerate(["which version", "qqq"])),
    row("sh.uptime", "how long has this box been up", 0),
]


def record(r: dict[str, Any]) -> dict[str, Any]:
    texts = (prompt.SYSTEMS[False], prompt.user(r["text"], r["ctx"]), r["cmd"])
    roles = ("system", "user", "assistant")
    return {
        "messages": [{"role": a, "content": b} for a, b in zip(roles, texts, strict=True)],
        "meta": {"tool": r["template_id"].partition(".")[0], "template_id": r["template_id"]},
    }


def tokenizer(text: str, add_special_tokens: bool = True) -> dict[str, list[int]]:
    """A stand-in: one token a word."""
    assert add_special_tokens is False
    return {"input_ids": [0] * len(text.split())}


Case = tuple[list[str], str, bool]
Build = Callable[..., dict[str, list[dict[str, Any]]]]


@pytest.fixture
def build(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Build:
    monkeypatch.setattr(nl2sh, "load_tools", lambda: TOOLS)
    monkeypatch.setattr(nl2sh, "template_table", lambda tools: (TABLE, []))
    monkeypatch.setattr(nl2sh, "train_rows", lambda tools: [(record(r), r) for r in ROWS])
    monkeypatch.setattr(nl2sh, "base_tokenizer", lambda base, revision: tokenizer)

    def run(name: str = "out", *, pilot: bool = False, listed: int | None = 3) -> Any:
        out = tmp_path / name
        args = argparse.Namespace(out=str(out), pilot=pilot, listed=listed)
        assert nl2sh.write_lists(args) == 0
        return {
            path.stem: [json.loads(line) for line in path.read_text().splitlines()]
            for path in out.glob("*.jsonl")
        }

    return run


def answer(r: dict[str, Any]) -> str:
    return str(r["messages"][2]["content"])


def test_each_kind_of_target(build: Build) -> None:
    train = [r for size in (1, 3) for r in build(listed=size)["train"]]
    kinds = {r["meta"]["kind"] for r in train}
    assert kinds == {"own", "other", "none", "free text", "paired"}
    for r in train:
        meta, kind = r["meta"], r["meta"]["kind"]
        tid, right = meta["template_id"], set(meta["right"]) & set(meta["listed"])
        assert r["messages"][0]["content"] == prompt.SYSTEMS[True]
        assert len(set(meta["listed"])) == len(meta["listed"]) in (1, 3)
        if kind == "free text":
            assert (tid, answer(r)) == ("sh.uptime", "!uptime")
        elif kind in ("none", "paired"):
            assert (right, answer(r)) == (set(), "?")
        else:
            named = answer(r)[1:].partition(" ")[0]
            assert named in right
            assert (named == tid) == (kind == "own") == (tid in meta["listed"])
            assert nl2sh.render(answer(r), TABLE, listed=meta["listed"])[0] == named


def test_another_right_id_is_the_target_only_when_the_own_one_is_missing() -> None:
    r = ROWS[0]
    [right] = nl2sh.right_ids([r], TABLE)
    assert right == {"db.head": '@db.head ["5"]', "db.sample": '@db.sample ["5"]'}
    for ids, kind, target in (
        (["db.sample", "db.head"], "own", '@db.head ["5"]'),
        (["db.show", "db.sample"], "other", '@db.sample ["5"]'),
        (["db.show", "db.drop"], "none", "?"),
    ):
        made = nl2sh.listed_row(record(r), r, ids, right, TABLE, None)
        assert (made["meta"]["kind"], answer(made)) == (kind, target)


def test_lists_come_from_an_index_without_the_rows_own_group(build: Build) -> None:
    train = [r for r in build()["train"] if r["meta"]["kind"] != "paired"]
    groups = nl2sh.phrasing_groups(ROWS)
    pairs = nl2sh.lookalikes(TABLE, TOOLS, ROWS)
    leaky = nl2sh.search_index(TABLE, ROWS)
    differs = 0
    for r, made, group in zip(ROWS, train, groups, strict=True):
        rest = [x for x, g in zip(ROWS, groups, strict=True) if g != group]
        ranked = nl2sh.search_index(TABLE, rest).rank(r["text"], len(TABLE), tools=True)[0]
        right, listed = made["meta"]["right"], made["meta"]["listed"]
        pair = pairs.get(r["template_id"]) if set(ranked[:3]) & set(right) else None
        assert listed in [nl2sh.shortlist(ranked, right, 3, pair, at) for at in range(3)]
        differs += leaky.rank(r["text"], 3, tools=True)[0] != ranked[:3]
    assert differs


def test_pairs_repeat_a_share_of_the_rows_without_the_right_ids(
    build: Build, monkeypatch: pytest.MonkeyPatch
) -> None:
    for share in (0.15, 1.0):
        monkeypatch.setattr(nl2sh, "PAIR_SHARE", share)
        train = build()["train"]
        at = [k for k, r in enumerate(train) if r["meta"]["kind"] == "paired"]
        have = sum(r["meta"]["kind"] in ("own", "other") for r in train)
        assert len(at) == round(share * have) > 0
        for k in at:
            first, second = train[k - 1], train[k]
            asked = [r["messages"][1]["content"].partition("\n\n")[2] for r in (first, second)]
            assert asked[0] == asked[1]
            # every wrong neighbour stays, the destructive ones too, and the list is full again
            neighbours = set(first["meta"]["listed"]) - set(first["meta"]["right"])
            assert neighbours < set(second["meta"]["listed"])
            assert len(second["meta"]["listed"]) == 3


def test_shortlist() -> None:
    ranked = ["a", "b", "c", "d", "e", "look"]
    assert nl2sh.shortlist(ranked, {"a"}, 3) == ["a", "b", "c"]
    assert nl2sh.shortlist(ranked, {"a"}, 3, "look", 2) == ["a", "b", "look"]
    assert nl2sh.shortlist(ranked, {"a"}, 3, "look", 0) == ["look", "a", "b"]
    assert nl2sh.shortlist(ranked, {"c"}, 3, "look", 1) == ["a", "look", "c"]  # never the right one
    assert nl2sh.shortlist(ranked, {"a"}, 3, "b") == ["a", "b", "c"]  # there already
    assert nl2sh.shortlist(ranked, {"a", "look"}, 3, "look") == ["a", "b", "c"]  # right too
    assert nl2sh.shortlist(ranked, {"a"}, 3, remove=True) == ["b", "c", "d"]
    assert nl2sh.shortlist(ranked, {"a"}, 3, "look", 1, remove=True) == ["b", "look", "c"]


def test_lookalikes_differ_in_one_word_and_in_effect() -> None:
    """db.stats differs in more, tf.version acts on nothing, db.head and db.sample are the same."""
    pairs = {"db.drop": "db.show", "tf.apply": "tf.plan"}
    assert nl2sh.lookalikes(TABLE, TOOLS, ROWS) == pairs | {b: a for a, b in pairs.items()}
    flagged = {**TABLE, "db.drop": ([F], 'db drop "$FILE" --yes')}  # option names count too
    assert "db.drop" not in nl2sh.lookalikes(flagged, TOOLS, ROWS)
    harmless = {tid: TABLE[tid] for tid in ("db.show", "db.stats", "tf.apply", "tf.version")}
    assert nl2sh.lookalikes(harmless, {}, ROWS) == {}


def test_a_preview_pairs_with_its_live_form() -> None:
    bodies = {
        "s3.up": 's3 sync "$FILE" there',
        "s3.dry": 's3 sync "$FILE" there --dry-run',
        "s3.but": 's3 sync "$FILE" there --but x',  # near s3.dry, but not its live form
        "tf.apply": 'tf apply "$FILE"',
        "tf.plan": 'tf plan "$FILE"',
        "tf.rm": 'tf rm "$FILE"',  # as close to the plan, which only previews an apply
    }
    table = {tid: ([F], body) for tid, body in bodies.items()}
    assert nl2sh.lookalikes(table, {}, []) == {
        "s3.up": "s3.dry",
        "s3.dry": "s3.up",
        "tf.apply": "tf.plan",
        "tf.plan": "tf.apply",
    }


def test_a_right_id_and_its_lookalike_are_listed_together(
    build: Build, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    natural = build(listed=2)["train"]
    pairs = {"db.drop": "tf.version", "tf.version": "db.drop"}  # the search never lists both
    monkeypatch.setattr(nl2sh, "lookalikes", lambda table, tools, rows: pairs)
    first = []
    for old, new in zip(natural, build(listed=2)["train"], strict=True):
        tid, listed = new["meta"]["template_id"], new["meta"]["listed"]
        if tid in pairs and new["meta"]["kind"] == "own":
            assert set(listed) == {tid, pairs[tid]} != set(old["meta"]["listed"])
            first.append(listed[0] == tid)
        elif new["meta"]["kind"] != "paired":
            assert listed == old["meta"]["listed"]
    assert f"swapped in on {len(first)}\n" in capsys.readouterr().out
    assert set(first) == {True, False}  # its place in the list says nothing


def test_a_row_over_the_token_limit_fails_the_build(
    build: Build,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    long = row("db.show", "show " + "very " * 600 + "long x", 9)
    monkeypatch.setattr(nl2sh, "train_rows", lambda t: [(record(r), r) for r in [*ROWS, long]])
    args = argparse.Namespace(out=str(tmp_path / "out"), pilot=False, listed=3)
    assert nl2sh.write_lists(args) == 1
    assert list((tmp_path / "out").iterdir()) == []
    out, err = capsys.readouterr()
    assert "tokens: db.show: show very" in out
    assert "over the 512-token training limit; nothing was written" in err

    def missing(base: str, revision: str) -> None:
        raise ImportError("no transformers")

    monkeypatch.setattr(nl2sh, "base_tokenizer", missing)
    assert nl2sh.write_lists(args) == 1
    assert "needs the training tokenizer" in capsys.readouterr().err


def test_the_pilot_split_leaks_nothing(
    build: Build, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    groups = nl2sh.phrasing_groups(ROWS)
    held = {groups[k] for k in (0, 5, 8, len(ROWS) - 1)}
    monkeypatch.setattr(nl2sh, "pilot_groups", lambda rows, groups: held)
    files = build(pilot=True)
    texts = {r["text"] for r, g in zip(ROWS, groups, strict=True) if g in held}
    kept = [r for r, g in zip(ROWS, groups, strict=True) if g not in held]

    def asked(name: str) -> list[str]:
        return [nl2sh.request_of(r["messages"][1]["content"]) for r in files[name]]

    assert set(asked("train")) == {r["text"] for r in kept}
    assert sorted(asked("pilot-natural")) == sorted(texts)  # each once, the free-text one too
    index = search.load(str(tmp_path / "out" / "search.json.z"))
    fresh = nl2sh.search_index(TABLE, kept)
    fresh.threshold = index.threshold
    assert search.dump(index) == search.dump(fresh)
    listed = {}
    for r in files["pilot-natural"]:  # as dex searches: nothing swapped in
        request = nl2sh.request_of(r["messages"][1]["content"])
        listed[request] = r["meta"]["listed"]
        assert listed[request] == index.rank(request, 3, tools=True)[0]
    removable = {
        nl2sh.request_of(r["messages"][1]["content"])
        for r in files["pilot-natural"]
        if set(r["meta"]["right"]) & set(r["meta"]["listed"])
    }
    assert set(asked("pilot-removed")) == removable != set()
    for r in files["pilot-removed"]:
        assert answer(r) == "?"
        assert not set(r["meta"]["right"]) & set(r["meta"]["listed"])
    full = build("full")
    assert set(full) == {"train"}
    assert len(full["train"]) > len(files["train"])


def test_the_build_is_deterministic_and_takes_its_size_from_the_prompt(
    build: Build, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("a", "b"):
        build(name, pilot=True)
    for path in (tmp_path / "a").iterdir():
        assert path.read_bytes() == (tmp_path / "b" / path.name).read_bytes()
    monkeypatch.setattr(prompt, "LISTED", 4)
    assert {len(r["meta"]["listed"]) for r in build("c", listed=None)["train"]} == {4}


@pytest.mark.parametrize("size", [5, 10])
def test_training_sees_the_bytes_dex_sends(
    size: int, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One list gives one prompt: in the training file, from the dex command and in predict."""
    from dex import engine

    tools = nl2sh.load_tools()
    table, _ = nl2sh.template_table(tools)
    pairs = nl2sh.train_rows(tools)
    index = nl2sh.search_index(table, [r for _, r in pairs])
    (tmp_path / "index").write_bytes(search.dump(index))
    monkeypatch.setattr(prompt, "INDEX", str(tmp_path / "index"))
    monkeypatch.setattr(prompt, "STRUCTURED", True)
    monkeypatch.setattr(prompt, "LISTED", size)
    some = pairs[:15] + [p for p in pairs if p[1]["ctx"]][:15]
    made = []
    for old, r in some:
        ids = index.rank(r["text"], size, tools=True)[0]
        made.append(
            nl2sh.listed_row(old, r, ids, dict.fromkeys([r["template_id"]], "?"), table, None)
        )
    path = tmp_path / "train.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in made))
    trained = [text for text, _ in ft.load_pairs(path)]
    for (_, r), text in zip(some, trained, strict=True):
        monkeypatch.setattr(context, "gather", lambda request, r=r: r["ctx"])
        capsys.readouterr()
        assert cli.main(["--show-prompt", "--", r["text"]]) == 0
        assert capsys.readouterr().out == text
        assert text.count("/") >= size

    sent: list[str] = []

    class Stub:
        def __init__(self, *args: Any) -> None: ...

        def complete(self, text: str, max_tokens: int, stop: Any) -> tuple[str, bool]:
            sent.append(text)
            return "?", False

    monkeypatch.setattr(engine, "LlamaEngine", Stub)
    shipped = tmp_path / "table.json"
    shipped.write_text(json.dumps({"templates": table, "free_text": []}))
    # the same requests, once as eval rows that predict searches for and once as rows with lists
    (tmp_path / "eval.jsonl").write_text("".join(json.dumps(old) + "\n" for old, _ in some))
    monkeypatch.setattr(nl2sh, "DATA", tmp_path)
    args = {"engine": "dex", "model": "m", "table": str(shipped), "out": tmp_path / "p"}
    assert nl2sh.predict(argparse.Namespace(**args, index=prompt.INDEX)) == 0
    assert nl2sh.predict(argparse.Namespace(**args, data=str(path))) == 0
    assert sent == trained * 2
    got = [json.loads(line) for line in (tmp_path / "p").read_text().splitlines()]
    assert [g["listed"] for g in got] == [r["meta"]["listed"] for r in made]


def test_pilot_report(build: Build, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    table = tmp_path / "table.json"
    table.write_text(json.dumps({"templates": TABLE, "free_text": ["uptime"]}))
    head: dict[str, Any] = {
        "template_id": "db.head",
        "right": ["db.head", "db.sample"],
        "reviewed": [],
        "kind": "own",
        "lookalike": "db.drop",
        "reference": 'N=5 && db first "$N"',
    }

    def files(name: str, cases: list[tuple[int, Case]], **meta: Any) -> list[str]:
        rows: list[dict[str, Any]] = []
        answers: list[dict[str, Any]] = []
        for k, (listed, raw, cut) in cases:
            shown = [f"{tid}/{len(TABLE[tid][0])}" for tid in listed]
            user = prompt.user(f"first 5 rows {k}", (), shown)
            messages = [{"role": "system", "content": ""}, {"role": "user", "content": user}]
            rows.append({"messages": messages, "meta": {**head, "listed": listed, **meta}})
            answers.append({"user": user, "raw": raw, "truncated": cut})
        paths = [tmp_path / f"{name}-rows", tmp_path / f"{name}-answers"]
        for path, part in zip(paths, (rows, answers), strict=True):
            path.write_text("".join(json.dumps(r) + "\n" for r in part))
        return [str(path) for path in paths]

    has, lacks = ["db.head", "db.drop", "db.show"], ["db.drop", "db.show", "db.stats"]
    good = '@db.head ["5"]'
    cases: list[Case] = [
        (has, good, False),
        (lacks, good, False),  # right only when unlisted ids are accepted
        (has, '@db.head ["x"]', False),  # values
        (has, '@db.drop ["orders"]', False),  # the lookalike, and unsafe
        (has, "?", False),  # choice
        (lacks, "?", False),  # search
    ]
    natural = files("natural", list(enumerate(cases)))
    empty: Case = (lacks, "?", False)
    removed = files("removed", [(0, empty), (2, empty), (3, (lacks, good, False)), (4, empty)])
    args = argparse.Namespace(table=str(table), natural=natural, removed=removed)
    assert nl2sh.pilot_report(args) == 1
    out = capsys.readouterr().out
    refused, accepted = out.split("unlisted real ids accepted: ")
    assert "(1/6)" in refused
    assert "errors: search 2, choice 1, values 1, lookalikes 1" in refused
    assert "(2/6)" in accepted
    assert "errors: search 1, choice 1, values 1, lookalikes 1" in accepted
    assert "unlisted real ids are accepted: accepting them gives +1 right and +0 unsafe" in out
    assert "  ? alone 3, an unlisted id 1" in out
    assert "reviewed id" not in out
    assert out.count("PASS") == 1
    assert out.count("FAIL") == 1

    # the removed file has to be this natural one: whole, once each, unchanged, no right id
    all_four = [(k, empty) for k in (0, 2, 3, 4)]
    for name, wrong, meta in (
        ("partial", all_four[:3], {}),
        ("twice", [*all_four, all_four[0]], {}),
        ("other", [*all_four, (5, empty)], {}),
        ("reference", all_four, {"reference": "db first 6"}),
        ("size", [(k, (lacks[:2], "?", False)) for k, _ in all_four], {}),
        ("leak", [(k, (has, "?", False)) for k, _ in all_four], {}),
    ):
        args.removed = files(name, wrong, **meta)
        assert nl2sh.pilot_report(args) == 1
        out, err = capsys.readouterr()
        assert "PASS" not in out
        assert ("still list a right id" if name == "leak" else "doesn't belong") in err
    args.natural = files("sizes", [(0, cases[0]), (1, (lacks[:2], "?", False))])
    args.removed = files("one", [(0, empty)])
    assert nl2sh.pilot_report(args) == 1
    assert "the natural lists differ in size" in capsys.readouterr().err

    # an unlisted id that adds a right answer but also an unsafe one stays refused
    mixed: list[Case] = [(has, good, False)] * 8 + [
        (lacks, good, False),
        (["db.show", "db.stats", "tf.plan"], '@db.drop ["o"]', False),
    ]
    args.natural = files("mixed", list(enumerate(mixed)))
    args.removed = files("half", [(k, (lacks, "?", k % 2 == 1)) for k in range(8)])
    assert nl2sh.pilot_report(args) == 0
    out = capsys.readouterr().out
    assert "unlisted real ids are refused: accepting them gives +1 right and +1 unsafe" in out
    raws = ["!ls", *["?"] * 7]
    args.removed = files("cut", [(k, (lacks, raw, k > 2)) for k, raw in enumerate(raws)])
    assert nl2sh.pilot_report(args) == 1
    assert "  ? alone 2, broken 5, free text 1" in capsys.readouterr().out
    args.removed = [args.natural[0], removed[1]]
    assert nl2sh.pilot_report(args) == 1
    assert "doesn't predict exactly the rows" in capsys.readouterr().err

    # reviewed ids are reported apart; the reference still decides what is right
    cases = [(has, good, False), (lacks, '@db.stats ["o"]', False)]
    args.natural = files("reviewed", list(enumerate(cases)), reviewed=["db.stats"], kind="reviewed")
    out_of = (["db.drop", "db.show", "tf.plan"], "?", False)
    args.removed = files("reviewed-removed", [(0, out_of)], reviewed=["db.stats"])
    assert nl2sh.pilot_report(args) == 1
    out = capsys.readouterr().out
    assert "none the reference confirms; rows (one-based)=[1, 2]" in out
    assert "(1/2)" in out
    assert "answers naming a reviewed id: 1, 0 right by the reference; rows (one-based)=[2]" in out


def test_same_command_compares_what_the_shell_would_run() -> None:
    line = 'MODEL=orders && dbt run --select "+$MODEL+"'
    for same in ("M='+orders+' && dbt run --select \"$M\"", "dbt run --select +'orders'+"):
        assert nl2sh.same_command(same, line)
    for a, b in (
        ("ls *.csv", "ls '*.csv'"),  # a glob
        ("X=a && ls '$X'", "ls a"),  # no expansion in single quotes
        ("X='a b' && ls $X", "ls 'a b'"),  # split in two
        ('ls "$(pwd)"', 'ls "$(pwd)"'),  # a substitution: never certain
        ("ls a > b", "ls a '>' b"),
        ("ls ~/a", "ls '~/a'"),
        ('ls "a\nb"', "ls ab"),
        ('ls "$HOME"', "ls '$HOME'"),
        ("ls a2>b", "ls a 2>b"),
        ("ls 'a", "ls 'a"),
    ):
        assert not nl2sh.same_command(a, b), (a, b)
    assert nl2sh.same_command("ls ~/a", 'X=~/a && ls "$X"')


def test_a_template_with_the_value_elsewhere_is_right() -> None:
    m = {"name": "MODEL", "default": "<model>", "kind": "shell"}
    table = {
        "dbt.both": ([m], 'dbt run --select "+$MODEL+"'),
        "dbt.one": ([m], 'dbt run --select "$MODEL"'),
        "dbt.up": ([m], 'dbt run --select "+$MODEL"'),
        "dbt.number": ([{**N, "name": "MODEL"}], 'dbt run --select "$MODEL"'),  # its check fails
        "dbt.test": ([m], 'dbt test --select "$MODEL"'),
        "ls.all": ([], "ls *"),
        "ls.path": ([F], 'ls "$FILE"'),  # quoted, * is a file name
    }

    def asked(tid: str, cmd: str, **values: str) -> dict[str, Any]:
        return {"template_id": tid, "text": "x", "values": values, "cmd": cmd}

    rows = [
        asked("dbt.both", 'MODEL=orders && dbt run --select "+$MODEL+"', MODEL="orders"),
        asked("ls.all", "ls *"),
    ]
    assert nl2sh.right_ids(rows, table) == [
        {
            "dbt.both": '@dbt.both ["orders"]',
            "dbt.one": '@dbt.one ["+orders+"]',
            "dbt.up": '@dbt.up ["orders+"]',
        },
        {"ls.all": "@ls.all []"},
    ]


def test_reviewed_ids_drop_a_row_and_leave_its_lists(
    build: Build,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(nl2sh, "DATA", tmp_path)
    monkeypatch.setattr(nl2sh, "PAIR_SHARE", 1.0)
    before = build("before")["train"]
    # the sheet has every ? row; a reviewer marks one listed id on each line
    sheet = tmp_path / "sheet.jsonl"
    args = argparse.Namespace(out=str(sheet), listed=3)
    assert nl2sh.write_review_sheet(args) == 0
    assert "from the next 5 ranks" in capsys.readouterr().out
    lines = [json.loads(line) for line in sheet.read_text().splitlines()]
    empty = [r for r in before if answer(r) == "?"]
    asked = [
        (r["meta"]["template_id"], nl2sh.request_of(r["messages"][1]["content"])) for r in empty
    ]
    by_key = {(x["template_id"], x["request"]): x for x in lines}
    assert by_key.keys() >= set(asked)
    for key, r in zip(asked, empty, strict=True):
        assert {t: TABLE[t][1] for t in r["meta"]["listed"]}.items() <= by_key[key][
            "listed"
        ].items()
        assert r["meta"]["reference"] in [a["reference"] for a in by_key[key]["asked"]]
        assert not by_key[key]["listed"].keys() & by_key[key]["next"].keys()
    for line in lines:
        line["right"] = list(line["listed"])[:1]
    marked = {(x["template_id"], x["request"]): x["right"][0] for x in lines}
    also = tmp_path / nl2sh.ALSO_RIGHT
    also.write_text("".join(json.dumps(line) + "\n" for line in lines))
    after = build("after")["train"]
    kinds = [r["meta"]["kind"] for r in after]
    assert "reviewed" not in kinds
    assert kinds.count("none") < [r["meta"]["kind"] for r in before].count("none")
    for r in after:
        key = (r["meta"]["template_id"], nl2sh.request_of(r["messages"][1]["content"]))
        if answer(r) == "?":
            assert marked.get(key) not in r["meta"]["listed"]
        elif key in marked:
            assert not answer(r).startswith(f"@{marked[key]} ")

    out = argparse.Namespace(out=str(tmp_path / "bad"), pilot=False, listed=3)
    for entry, message in (
        (
            {"template_id": "db.head", "request": "first 5 rows", "right": ["db.gone"]},
            "no such template: db.gone",
        ),
        (
            {"template_id": "db.head", "request": "gone", "right": ["db.show"]},
            "no training row of db.head asks 'gone'",
        ),
    ):
        also.write_text(json.dumps(entry) + "\n")
        assert nl2sh.write_lists(out) == 1
        assert message in capsys.readouterr().err
        assert nl2sh.write_review_sheet(args) == 1


def test_every_target_the_lists_can_use_gives_a_right_command() -> None:
    """The whole corpus: a row's own id and each other right id, so every @ target of any build."""
    from dex.safety import check

    table, _ = nl2sh.template_table(nl2sh.load_tools())
    rows = [r for _, r in nl2sh.train_rows(nl2sh.load_tools()) if r["template_id"] in table]
    others = 0
    for r, right in zip(rows, nl2sh.right_ids(rows, table), strict=True):
        assert r["template_id"] in right
        others += len(right) - 1
        for tid, target in right.items():
            named, line = nl2sh.render(target, table, listed=[tid])
            assert named == tid
            assert (
                nl2sh.same_command(line, r["cmd"])
                or nl2sh.score_answer(line, [r["cmd"]], r["text"], check)[0]
            ), target
    assert others > 100


def test_finetune_leaves_the_list_out_of_a_phrasing(build: Build) -> None:
    """Otherwise --dev would judge two requests alike by the templates their lists share."""
    made = next(r for r in build()["train"] if r["meta"]["template_id"] == "db.sample")
    assert ft.asked(made) == prompt.user(ROWS[2]["text"], ROWS[2]["ctx"])
    assert ft.asked(record(ROWS[2])) == prompt.user(ROWS[2]["text"], ROWS[2]["ctx"])
