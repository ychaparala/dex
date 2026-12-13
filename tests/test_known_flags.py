"""The known-flags tables: what they name and what they let through."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dex import known_flags


@pytest.mark.parametrize(
    ("line", "named"),
    [
        (
            'airflow connections delete "$CONN_ID" -c "$CONN_TYPE"',
            "airflow 2.10.5/3.4.0 table has no -c for connections delete",
        ),
        ("dbt commit --full-refresh", "dbt 1.9.11/1.12.7 table has no subcommand commit"),
        ("dbt run --full-run --forever", "has no --full-run or --forever for run"),
        (
            "cat x | databricks states put a b",
            "databricks 0.299.2/1.28.0 table has no subcommand states",
        ),
        ("argo cron flip x", "has no subcommand flip for cron"),
        ("dbt nope", "dbt 1.9.11/1.12.7 table has no subcommand nope"),
        ("airflow tasks states-for-run d r", "has no subcommand states-for-run for tasks"),
        (
            "P=x && databricks clusters list -o json --profile=$P",
            None,
        ),  # short aliases, --opt=value, global flags
        ("databricks --profile P clusters frob", None),
        ("dbt --nope", None),  # an option before the path: words unknown
        ("dbt run -xvf", None),  # a cluster
        ("dbt run - --", None),
        ("dbt run -- --full-run", None),  # after --, every word is positional
        # shortcut: no arity knowledge, so a value that looks like a flag is still named
        ("dbt run --vars '--full-run'", "has no --full-run for run"),
        ("airflow dags list | jq -r .", None),
        ("kubectl get pods --nope", None),  # not covered
        ("/opt/bin/dbt run --nope", None),  # a path, never a table file name
        ("dbt run 'unclosed", None),
        ("", None),
    ],
)
def test_problem(line: str, named: str | None) -> None:
    got = known_flags.problem(line)
    assert (got is None) if named is None else (got is not None and named in got)


def test_unreadable_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "dbt.json").write_text(json.dumps({"versions": ["1"]}))  # no paths
    monkeypatch.setattr(known_flags, "_DIR", str(tmp_path))
    known_flags._table.cache_clear()
    try:
        assert known_flags.problem("dbt run --nope") is None
        assert known_flags.problem("airflow nope") is None  # missing
    finally:
        known_flags._table.cache_clear()
