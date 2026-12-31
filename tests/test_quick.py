"""Check both formats without vendor tables or a model."""

import importlib
import json
from argparse import Namespace
from pathlib import Path
from typing import Any

import pytest


def test_score(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "training"))
    quick = importlib.import_module("quick")
    tables: dict[str, Any] = {
        "dbt": {"entries": {"dbt run": {"parts": {}}}, "options": {}, "apart": []}
    }
    flags: list[dict[str, Any]] = [
        {"names": ["-s", "--select"], "value": "text"},
        {"names": ["-f", "--full-refresh"], "value": None},
    ]
    tables["dbt"].update(commands={"dbt run": {"flags": flags}}, parser={})
    row = {"request": "run models", "command": "dbt run", "values": {}, "switches": []}
    unclear = {"command": None}
    assert quick.classify(unclear, "?", tables) == quick.EXACT
    assert quick.classify(unclear, None, tables) == quick.REFUSED
    assert quick.classify(unclear, "dbt run", tables) == quick.COMMAND
    answers = [
        row,
        "rpk topic list",
        "dbt test",
        "dbt run --debug",
        "dbt run extra",
        dict(row, switches=["bogus"]),
        'ACTION=run && dbt "${ACTION}"',
    ]
    assert [quick.classify(row, a, tables) for a in answers] == [
        quick.EXACT,
        quick.TOOL,
        quick.COMMAND,
        quick.EXTRA,
        quick.VALUE,
        quick.REFUSED,
        quick.EXACT,
    ]
    names = {name: flag for flag in flags for name in flag["names"]}
    parts = quick.parts("dbt run --select orders --full-refresh -s users", names)
    assert parts == quick.parts("dbt run -f -s=orders --select=users", names)
    assert parts != quick.parts("dbt run -f -s users -s orders", names)
    assert parts == quick.parts("dbt run -fs orders -susers", names)
    assert quick.parts("dbt run a b", names) != quick.parts("dbt run b a", names)
    tables["dbt"]["options"]["full-refresh"] = {"kind": "switch", "write": "--full-refresh"}
    refresh = dict(row, switches=["full-refresh"])
    assert quick.classify(refresh, "dbt run", tables) == quick.FLAG
    assert quick.classify(refresh, "dbt run -f", tables) == quick.EXACT
    assert quick.classify(refresh, "dbt run -f -s orders", tables) == quick.EXTRA
    assert quick.classify(dict(row, accepted=[refresh]), refresh, tables) == quick.EXACT
    info = {"params": flags, "help": "Run models"}
    tables["dbt"]["parser"] = {"dbt run": info, "dbt alias": dict(info, hidden=True)}
    assert quick.classify(row, "dbt alias", tables) == quick.EXACT
    tables["dbt"]["commands"] = {"dbt": {"flags": [flags[1]]}}
    info["params"] = [{"names": ["--select", "-s"], "switch": False}]
    assert quick.classify(refresh, "dbt run -f", tables) == quick.EXACT
    assert quick.classify(row, "dbt run -s orders", tables) == quick.EXTRA
    name = {"kind": "positional", "write": "{}", "early": 2, "repeats": None, "type": "text"}
    tables["dbt"]["entries"]["dbt show info"] = {"parts": {"NAME": name}}
    tables["dbt"]["commands"]["dbt show info"] = {"flags": []}
    shown = {"command": "dbt show info", "values": {"NAME": "a"}, "switches": []}
    assert quick.classify(shown, "dbt show a info", tables) == quick.EXACT
    assert quick.classify(shown, "dbt show b info", tables) == quick.VALUE
    assert quick.classify(shown, "dbt show info", tables) == quick.VALUE
    before, after = tmp_path / "old", tmp_path / "new"
    before.write_text(json.dumps(row) + "\nnull\n")
    after.write_text('null\n"dbt run"\n')
    args = Namespace(answers=after, before=before, indices=[0, 1], total=2)
    quick.score([row, row], tables, args)
    report = capsys.readouterr().out
    assert "1/2 (95% CI 9.5% to 90.5%)" in report
    assert "fixed 1 broken 1" in report
    args.indices = [1]
    quick.score([row], tables, args)
    assert "fixed 1 broken 0" in capsys.readouterr().out
