from __future__ import annotations

import json
from pathlib import Path

import pytest

from dex import deletes, safety

UPLOAD = 'databricks fs cp -r "$LOCAL_DIR" "$REMOTE_PATH" --overwrite'
HEAD = "LOCAL_DIR=./fixtures REMOTE_PATH=dbfs:/Volumes/main/bronze/files/"


def shipped() -> list[dict[str, object]]:
    rows: list[dict[str, object]] = json.loads(Path(deletes._FILE).read_text())
    return rows


def test_every_shipped_template_comes_back_unchanged() -> None:
    rows = shipped()
    assert len(rows) > 100
    for row in rows:
        names = [n for n, _ in row["vars"]]  # type: ignore[attr-defined]
        line = " ".join(f"{n}=<x>" for n in names) + f" && {row['body']}" if names else row["body"]
        assert deletes.fix(str(line)) == (line, [])


def test_rebuilds_a_value_on_a_boolean_flag() -> None:
    line = f'{HEAD} OVERWRITE=true && {UPLOAD} "$OVERWRITE"'
    assert deletes.fix(line) == (f"{HEAD} && {UPLOAD}", ["$OVERWRITE", "OVERWRITE=true"])


def test_a_variable_the_model_left_unset_becomes_a_placeholder() -> None:
    line = f'LOCAL_DIR=./fixtures && {UPLOAD} "$EXTRA"'
    new, removed = deletes.fix(line)
    assert new == f"LOCAL_DIR=./fixtures REMOTE_PATH=<remote-path> && {UPLOAD}"
    assert removed == ["$EXTRA"]


@pytest.mark.parametrize(
    "line",
    [
        # A redirect or a DROP isn't the template's delete.
        'SPARK_MASTER=local[4] APP=app.py && spark-submit --master "$SPARK_MASTER" "$APP" > run.log',
        'H=localhost U=root DB=shop && mysql -h "$H" -u "$U" -p "$DB" -e "DROP TABLE orders"',
        # Would add -r, turning a download into an upload.
        "databricks fs cp dbfs:/tmp/x.csv ./x.csv --overwrite",
        'SRC=dbfs:/tmp/x.csv DST=./x.csv && databricks fs cp "$SRC" "$DST" --overwrite',
        # Reversed variables.
        f'{HEAD} && databricks fs cp -r "$REMOTE_PATH" "$LOCAL_DIR" --overwrite',
        # Would drop literals.
        "aws s3 sync s3://b/p ./out --delete",
        "kubectl scale deployment/web --replicas=0 -n prod",
        # A pipe the request may have asked for.
        f"{HEAD} && {UPLOAD} | tee cp.log",
        # Two templates share the command.
        'JOB_ID=abc SAVEPOINT_DIR=hdfs:///s && flink stop --job-id "$JOB_ID" -d "$SAVEPOINT_DIR"',
        'BUCKET=b KEY=k && aws s3 rm "s3://$BUCKET/$KEY" --recursive',
        # Doesn't split.
        f"{HEAD} && {UPLOAD} 'unclosed",
    ],
)
def test_leaves_what_it_cant_settle(line: str) -> None:
    assert deletes.fix(line) == (line, [])


def test_every_rebuild_is_shipped_and_still_warns() -> None:
    new, _ = deletes.fix(f'{HEAD} OVERWRITE=true && {UPLOAD} "$OVERWRITE"')
    assert UPLOAD in {str(r["body"]) for r in shipped()}
    assert safety.check(new)


def test_no_list_no_change(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    deletes.by_path.cache_clear()
    monkeypatch.setattr(deletes, "_FILE", str(tmp_path / "missing.json"))
    line = f'{HEAD} OVERWRITE=true && {UPLOAD} "$OVERWRITE"'
    assert deletes.fix(line) == (line, [])
    (tmp_path / "bad.json").write_text("[{}]")
    monkeypatch.setattr(deletes, "_FILE", str(tmp_path / "bad.json"))
    deletes.by_path.cache_clear()
    assert deletes.fix(line) == (line, [])
    deletes.by_path.cache_clear()


def test_path() -> None:
    assert deletes.path('airflow tasks clear "$DAG_ID" --yes') == ("airflow", "tasks", "clear")
    assert deletes.path("aws s3 rm s3://b/k | tee x") == ("aws", "s3", "rm")
    assert deletes.path("'unclosed") == ()
