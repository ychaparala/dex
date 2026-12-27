"""The pilot's answer format, its row checks and the chat file finetune.py reads."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from dex import prompt

TRAINING = Path(__file__).resolve().parent.parent / "training"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("pilot", TRAINING / "pilot.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pilot = _load()


def part(kind: str, write: str, **facts: Any) -> dict[str, Any]:
    return {"kind": kind, "write": write, "type": "text", "repeats": False, **facts}


TOPIC = part("positional", "{}", repeats=True, needed=True, order=1)
LIMIT = part("value", "--num {}", type="int")
CONSUME = {"TOPIC": TOPIC, "NUM": LIMIT, "meta-only": part("switch", "--meta-only")}
TABLES = {
    "rpk": {
        "options": {"PROFILE": part("value", "--profile {}"), "verbose": part("switch", "-v")},
        "apart": [],
        "entries": {
            "rpk topic": {"parts": {}},
            "rpk topic consume": {"parts": CONSUME},
        },
    }
}


def row(request: str, command: str | None = "rpk topic consume", **given: Any) -> dict[str, Any]:
    switches = given.pop("switches", [])
    return {"request": request, "command": command, "values": given, "switches": switches}


@pytest.mark.parametrize(
    ("example", "text"),
    [
        (
            row("", TOPIC=["orders", "payments"], NUM="10", switches=["meta-only"]),
            "rpk topic consume TOPIC=orders TOPIC=payments NUM=10 meta-only",
        ),
        (
            row("", TOPIC="it's a=b ?", PROFILE="", switches=["verbose"]),
            """rpk topic consume TOPIC='it'"'"'s a=b ?' PROFILE='' verbose""",
        ),
        (row("", TOPIC="<topic>"), "rpk topic consume TOPIC=<topic>"),
    ],
)
def test_an_answer_reads_back(example: dict[str, Any], text: str) -> None:
    assert pilot.write_answer(example, TABLES) == text
    assert {"request": "", **(pilot.read_answer(text, TABLES) or {})} == example


def test_an_unclear_request_is_a_question_mark() -> None:
    assert pilot.write_answer(row("hm", None), TABLES) == "?"
    assert pilot.read_answer(" ?\n", TABLES) is None


@pytest.mark.parametrize(
    "text",
    [
        "",
        "ls TOPIC=a",
        "rpk nope",
        "rpk topic consume TOPIC='a",
        "rpk topic consume TOPIC=a SPEED=3",
        "rpk topic consume TOPIC=a loud",
        "rpk topic consume TOPIC=a NUM=ten",
        "rpk topic consume TOPIC=a NUM=1 NUM=2",
    ],
)
def test_a_wrong_answer_is_refused(text: str) -> None:
    with pytest.raises(ValueError):
        pilot.read_answer(text, TABLES)


def test_values_come_from_the_request() -> None:
    assert pilot.unsaid("10", "first ten of orders") == []
    assert pilot.unsaid("30s", "wait 30 seconds") == []
    assert pilot.unsaid("1", "first 10") == ["1"]
    assert pilot.unsaid("orders", "read payments") == ["orders"]
    assert pilot.unsaid("HEAD", "undo the last commit") == []
    assert pilot.unsaid("^Oslo$", "city is Oslo") == pilot.unsaid(":", "log in") == []
    assert pilot.unsaid("-1", "logs since 10m") == []
    assert pilot.unsaid("-1", "logs of api") == ["-1"]
    assert pilot.unsaid("a.csv <join-condition>", "join a.csv") == []
    assert pilot.unsaid("Name=vpc-id,Values=vpc-1", "subnets of vpc-1") == []
    assert pilot.unsaid("Name=vpc-id,Values=vpc-1", "subnets of vpc-2") == ["vpc-1"]


def test_bad_rows_are_named() -> None:
    good = row("read orders", TOPIC="orders")
    assert [*pilot.problems([good, row("hm", None), row("read", TOPIC="<topic>")], TABLES)] == []
    found = [*pilot.problems([good, row("Read orders!", TOPIC="orders", NUM="5")], TABLES)]
    assert found == ["duplicate: Read orders!", "not in the request: 5: Read orders!"]
    assert "no command" in next(pilot.problems([row("x", "rpk nope")], TABLES))


def test_finetune_reads_the_chat_file(tmp_path: Path) -> None:
    path = tmp_path / "train.jsonl"
    path.write_text(json.dumps(pilot.chat(row("read orders", TOPIC="orders"), TABLES)) + "\n")
    [(text, target)] = pilot.ft.load_pairs(path)
    assert text == (
        f"<|im_start|>system\n{pilot.ft.COMPACT}<|im_end|>\n"
        f"<|im_start|>user\n{prompt.user('read orders')}<|im_end|>\n<|im_start|>assistant\n"
    )
    assert target == "rpk topic consume TOPIC=orders<|im_end|>"


def test_dev_rows_are_not_trained_on() -> None:
    train, dev = ({row["request"] for row in pilot.rows(name)} for name in ("train", "dev"))
    assert len(dev) >= 464
    assert not train & dev


def test_a_table_is_found_by_each_of_its_programs(tmp_path: Path) -> None:
    table = {"tool": "box", "entries": {"box-a.sh": {}, "box-b.sh": {}, "box-b.sh list": {}}}
    (tmp_path / "box.json").write_text(json.dumps(table))
    (tmp_path / "rpk.json").write_text(json.dumps(TABLES["rpk"]))
    found = pilot.by_program(tmp_path)
    assert {n: t.get("tool") for n, t in found.items()} == {
        "box-a.sh": "box",
        "box-b.sh": "box",
        "rpk": None,
    }


def test_sql_keywords_need_no_request() -> None:
    asked = "how many rows in orders since 2024"
    query = "select count(*) from orders where day > 2024 limit 5"
    assert pilot.unsaid(query, asked, "QUERY") == ["day", "5"]
    assert "select" in pilot.unsaid(query, asked, "TOPIC")
    assert pilot.unsaid("tables", "drop it", "COMMAND") == ["tables"]
    assert pilot.unsaid(r"\dt sales.*", "psql which tables are there", "COMMAND") == ["sales."]


def test_the_words_of_a_filter_and_a_script_need_no_request() -> None:
    asked = "jq: ids in users.json where age > 30"
    assert pilot.unsaid(".[] | select(.age > 30) | .email", asked, "FILTER") == ["email"]
    assert "select" in pilot.unsaid("select(.age)", asked, "TOPIC")
    assert pilot.unsaid("s/foo/bar/g", "replace foo with bar in a.txt", "SCRIPT") == []
    assert pilot.unsaid("10,20p", "print lines 10 to 20", "SCRIPT") == []
    assert pilot.unsaid("s/foo/baz/", "replace foo with bar", "SCRIPT") == ["baz"]
    assert pilot.unsaid("+100M", "files over 100 MB") == []


def test_training_and_the_quick_check_ask_alike() -> None:
    sys.path.insert(0, str(TRAINING))
    import quick

    example = row("read orders", TOPIC="orders")
    system, user, _ = (m["content"] for m in pilot.chat(example, TABLES)["messages"])
    assert quick.question("read orders", True) == pilot.ft.render(system, user)
