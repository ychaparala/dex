"""The training-data generator's value quoting, and the generated data it produced."""

from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from dex import prompt
from dex.safety import check

TRAINING = Path(__file__).parent.parent / "training"


def _nl2sh() -> Any:
    spec = importlib.util.spec_from_file_location("nl2sh", TRAINING / "nl2sh.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


nl2sh = _nl2sh()


@pytest.mark.parametrize(
    ("value", "quoted"),
    [
        ("orders", "orders"),
        ("<bucket>", "<bucket>"),
        ("a b", "'a b'"),
        ("it's", '"it\'s"'),
        ("~", "~"),
        ("~/.dbt", "~/.dbt"),
        ("~/.config/kcat.conf", "~/.config/kcat.conf"),
        ("~/my dir/x", '"$HOME/my dir/x"'),
        ("~/a$b", '"$HOME/a\\$b"'),
        ("~user/x", "'~user/x'"),  # another user's home: left alone
    ],
)
def test_quote(value: str, quoted: str) -> None:
    assert nl2sh.quote(value) == quoted


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash isn't installed")
@pytest.mark.parametrize("value", ["~/.dbt", "~/my dir/x", "~/a$b"])
def test_quoted_home_paths_expand(value: str, tmp_path: Path) -> None:
    line = f'X={nl2sh.quote(value)} && printf %s "$X"'
    out = subprocess.run(  # nosec B603 B607  # a fixed shell and our own line
        ["bash", "-c", line],
        capture_output=True,
        text=True,
        check=True,
        env={"HOME": str(tmp_path)},
    ).stdout
    assert out == str(tmp_path) + value[1:]


def test_no_training_answer_quotes_a_leading_tilde() -> None:
    for name in ("train.jsonl", "eval.jsonl"):
        for line in (TRAINING / "data" / name).read_text().splitlines():
            answer = json.loads(line)["messages"][2]["content"]
            assert not nl2sh.QUOTED_TILDE.search(answer), answer


def test_shipped_context_can_be_gathered_by_dex() -> None:
    data = TRAINING / "data"
    rendered = {}
    for path in [*(data / "parts").glob("*.jsonl"), data / "eval-pins.jsonl"]:
        for line in path.read_text().splitlines():
            pair = json.loads(line)
            if pair["ctx"]:
                request = pair["text"]
                gathered, _ = nl2sh.render_context(request, pair["context_facts"])
                assert gathered == pair["ctx"], (request, pair["ctx"])
                key = (pair["template_id"], prompt.user(request, gathered))
                rendered[key] = gathered

    for name in ("train.jsonl", "eval.jsonl"):
        for line in (data / name).read_text().splitlines():
            record = json.loads(line)
            user = record["messages"][1]["content"]
            if not user.startswith("<request>"):
                assert (record["meta"]["template_id"], user) in rendered, user


def test_merge_reproduces_committed_splits(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    data = TRAINING / "data"
    (tmp_path / "eval-pins.jsonl").write_bytes((data / "eval-pins.jsonl").read_bytes())
    monkeypatch.setattr(nl2sh, "DATA", tmp_path)
    observed = nl2sh.merge(nl2sh.load_tools())
    for name in ("train.jsonl", "eval.jsonl"):
        assert (tmp_path / name).read_bytes() == (data / name).read_bytes()
    expected = json.loads((data / "build_report.json").read_text())
    del observed["built_at"], expected["built_at"]
    assert observed == expected


@pytest.mark.parametrize("invalid", ["dropped", "missing-template", "missing-row", "failed"])
def test_merge_rejects_invalid_eval_pin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, invalid: str
) -> None:
    pin = json.loads((TRAINING / "data/eval-pins.jsonl").read_text().splitlines()[0])
    name, tid = pin["tool"], pin["template_id"]
    tools = nl2sh.load_tools({name})
    if invalid == "missing-template":
        tools[name]["templates"] = []
    (tmp_path / "eval-pins.jsonl").write_text(json.dumps(pin))
    (tmp_path / f"{name}.jsonl").write_text(
        json.dumps(dict(pin, validation="fail"))
        if invalid == "failed"
        else json.dumps(pin)
        if invalid == "missing-template"
        else ""
    )
    (tmp_path / f"{name}.summary.json").write_text(
        json.dumps({"dropped_templates": {tid: "parser rejected"} if invalid == "dropped" else {}})
    )
    monkeypatch.setattr(nl2sh, "DATA", tmp_path)
    monkeypatch.setattr(nl2sh, "PARTS", tmp_path)

    with pytest.raises(ValueError, match=r"(?s)Update eval-pins.jsonl deliberately") as error:
        nl2sh.merge(tools)
    assert tid in str(error.value)
    assert ("template dropped" in str(error.value)) == (invalid == "dropped")
    assert not (tmp_path / "eval.jsonl").exists()
    assert not (tmp_path / "train.jsonl").exists()


def test_no_shipped_row_belongs_to_a_dropped_template() -> None:
    data = TRAINING / "data"
    report = json.loads((data / "build_report.json").read_text())
    for name in ("train.jsonl", "eval.jsonl"):
        for line in (data / name).read_text().splitlines():
            meta = json.loads(line)["meta"]
            assert meta["template_id"] not in report["per_tool"][meta["tool"]]["dropped_templates"]


def test_shipped_sampled_values_are_visible() -> None:
    data = TRAINING / "data"
    templates = {t["id"]: t for tool in nl2sh.load_tools().values() for t in tool["templates"]}
    evidenced = set()
    for path in [*(data / "parts").glob("*.jsonl"), data / "eval-pins.jsonl"]:
        for line in path.read_text().splitlines():
            pair = json.loads(line)
            template = templates[pair["template_id"]]
            assert nl2sh.pair_fits(template, pair), pair
            evidenced.add((pair["template_id"], nl2sh.user_text(pair), pair["cmd"]))

    for name in ("train.jsonl", "eval.jsonl"):
        for line in (data / name).read_text().splitlines():
            record = json.loads(line)
            _, user, answer = record["messages"]
            assert (record["meta"]["template_id"], user["content"], answer["content"]) in evidenced


def test_synthetic_context_uses_runtime_gating_and_lists() -> None:
    facts = {
        "local_file": ["notes.txt", "z.csv", "a.parquet", "sub/nested.csv", ".hidden.csv"],
        "k8s_namespace": ["batch"],
        "airflow_dag": ["z", "a", "_ignored"],
    }
    lines, visible = nl2sh.render_context("kubectl airflow parquet", facts)
    assert lines == [
        "kubectl context is default",
        "Kubernetes namespace is batch",
        "Airflow DAGs here: a cleanup_logs z",
        "Working directory contains: a.parquet z.csv README.md notebooks/ notes.txt",
    ]
    assert ("local_file", "sub/nested.csv") not in visible
    assert ("local_file", ".hidden.csv") not in visible
    assert ("airflow_dag", "_ignored") not in visible
    assert nl2sh.render_context("show me something", facts) == ([], set())


def test_parser_checked_counts_match_shipped_pairs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data = TRAINING / "data"
    report = json.loads((data / "build_report.json").read_text())["per_tool"]
    splits = {
        split: [
            json.loads(line)["meta"] for line in (data / f"{split}.jsonl").read_text().splitlines()
        ]
        for split in ("train", "eval")
    }
    shipped = Counter(row["tool"] for rows in splits.values() for row in rows)
    readme = (TRAINING / "README.md").read_text()
    generated_readme = tmp_path / "README.md"
    generated_readme.write_text(readme)
    monkeypatch.setattr(nl2sh, "ROOT", tmp_path)
    nl2sh.write_readme_counts(nl2sh.load_tools())
    assert generated_readme.read_text() == readme
    table = readme.split("## Counts\n", 1)[1].split("\n## ", 1)[0]
    header, _, *entries = [
        [field.strip() for field in line.strip("|").split("|")]
        for line in table.splitlines()
        if line.startswith("|")
    ]
    documented = {
        row[header.index("Tool")]: (
            int(row[header.index("Parser-checked pairs")]),
            int(row[header.index("Real parser, unpinned")]),
        )
        for row in entries
    }

    assert set(documented) == set(report) | {"total"}
    for tool, summary in report.items():
        assert shipped[tool] == summary["train"] + summary["eval"]
        pinned, unpinned = documented[tool]
        assert pinned == summary["parser_checked_pairs"] >= 0
        assert unpinned == summary["unpinned_parser_pairs"] >= 0
        assert pinned + unpinned <= shipped[tool]
    assert documented["total"] == tuple(
        sum(summary[key] for summary in report.values())
        for key in ("parser_checked_pairs", "unpinned_parser_pairs")
    )
    pinned_total, unpinned_total = documented["total"]
    assert f"{pinned_total:,} distinct shipped pairs" in table
    assert f"{unpinned_total:,} shipped pairs passed an unpinned real parser" in table
    destructive_train = sum(row["destructive"] for row in splits["train"])
    destructive_total = sum(row["destructive"] for rows in splits.values() for row in rows)
    assert destructive_train == sum(summary["destructive_train"] for summary in report.values())
    assert (
        f"{destructive_train} training pairs ({destructive_total} across train and eval)" in table
    )


@pytest.mark.parametrize(
    ("binary", "validator", "status", "version_statuses", "expected"),
    [
        ("astro", "astro-help-parse", "ok-some-versions", ("fail", "skipped"), (0, 0)),
        ("aws", "aws-parse", "ok", (), (0, 1)),
        ("jq", "aws-parse", "ok", (), (0, 0)),
        ("duckdb", "duckdb-sql-parse", "ok", (), (0, 1)),
        ("jq", "jq-compile", "ok", ("ok",), (0, 0)),
        ("spark-submit", "spark-submit-opts", "ok", ("ok",), (0, 0)),
        ("astro", "astro-help-parse", "skipped-passthrough", ("skipped-passthrough",), (0, 0)),
    ],
)
def test_parser_counts_from_legacy_parts(
    binary: str,
    validator: str,
    status: str,
    version_statuses: tuple[str, ...],
    expected: tuple[int, int],
) -> None:
    by_version = {str(i): {result: 1} for i, result in enumerate(version_statuses)}
    row = {
        "tool": binary,
        "validator": validator,
        "validation": status,
        "checked_versions": list(by_version),
    }
    counts = nl2sh.parser_checked_counts(
        [row], {binary: {"per_version_status": by_version}}, {binary: {"binaries": [binary]}}
    )
    assert tuple(count[binary] for count in counts) == expected


def test_namespace_hint_sets_the_commands_namespace() -> None:
    # Why dex parses kubeconfig: with no hint, answers pin -n default over the user's own namespace.
    hinted = 0
    for name in ("train.jsonl", "eval.jsonl"):
        for line in (TRAINING / "data" / name).read_text().splitlines():
            user, answer = (m["content"] for m in json.loads(line)["messages"][1:])
            for ctx in user.split("\n\n<request>")[0].splitlines():
                if ctx.startswith("Kubernetes namespace is "):
                    hinted += 1
                    assert f"NAMESPACE={ctx.split()[-1]} " in answer.split(" && ")[0] + " ", answer
    assert hinted


def test_scoring_keeps_quotes_and_word_boundaries() -> None:
    assert nl2sh.normalize("ls   -l  'a b'") == "ls -l 'a b'"
    assert nl2sh.normalize("`ls -l`") == "ls -l"
    assert nl2sh.normalize("cat '$FILE'") != nl2sh.normalize('cat "$FILE"')
    assert nl2sh.normalize("echo 'a b'") != nl2sh.normalize("echo a b")


def test_zero_replica_answers_are_destructive() -> None:
    for name in ("train.jsonl", "eval.jsonl"):
        for line in (TRAINING / "data" / name).read_text().splitlines():
            record = json.loads(line)
            request, answer = record["messages"][1]["content"], record["messages"][2]["content"]
            if "kubectl scale" in answer and ("REPLICAS=0 " in answer or "zero" in request):
                assert "REPLICAS=0 " in answer, request
                assert record["meta"]["destructive"], request


def test_every_destructive_tool_template_is_flagged() -> None:
    """Every intent's plain rendering that the configs mark destructive must warn."""
    checked = by_pattern = 0
    missed = []
    for cfg in nl2sh.load_tools().values():
        for template in cfg["templates"]:
            n = len(template["intents"])
            for pair in nl2sh.expand_template(template, cfg, n, nl2sh.stable_rng(template["id"])):
                if pair["destructive"]:
                    checked += 1
                    by_pattern += not template.get("destructive")
                    if not check(pair["cmd"]):
                        missed.append(pair["cmd"])
    assert missed == []
    assert checked >= 250  # about 270 today: an empty or unmarked config must not pass
    assert by_pattern  # keeps the destructive_patterns path exercised


def _setup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, install: Any) -> Path:
    cfg = {"binaries": ["tool"], "versions": [{"version": "1.0", "install": "pip:tool==1.0"}]}
    monkeypatch.setattr(nl2sh, "CACHE", tmp_path)
    monkeypatch.setattr(nl2sh, "load_tools", lambda only=None: {"tool": cfg})
    monkeypatch.setattr(nl2sh, "install_pip", install)
    nl2sh.setup_envs(type("Args", (), {"only": None})())
    return tmp_path / "envs" / "tool-1.0"


def test_setup_envs_redoes_an_env_without_its_binary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "envs" / "tool-1.0" / "bin").mkdir(parents=True)
    calls = []

    def install(v: Any, spec: str, d: Path, uv: Any) -> bool:
        calls.append(spec)
        (d / "bin").mkdir(parents=True)
        (d / "bin" / "tool").touch()
        return True

    env = _setup(monkeypatch, tmp_path, install)
    assert calls == ["pip:tool==1.0"]
    assert (env / "bin" / "tool").exists()
    _setup(monkeypatch, tmp_path, install)
    assert calls == ["pip:tool==1.0"]  # complete now, so not installed again


def test_setup_envs_removes_a_failed_install(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def install(v: Any, spec: str, d: Path, uv: Any) -> bool:
        (d / "bin").mkdir(parents=True)
        raise subprocess.CalledProcessError(1, "pip")

    with pytest.raises(subprocess.CalledProcessError):
        _setup(monkeypatch, tmp_path, install)
    assert not (tmp_path / "envs" / "tool-1.0").exists()


def test_lint_flags_an_intent_that_names_another_value() -> None:
    template = {
        "intents": ["list {STATE} runs", "which runs are still running", "show failed runs"],
        "vars": [{"name": "STATE", "default": "FAILED", "samples": ["RUNNING", "TIMED_OUT"]}],
    }
    assert nl2sh.named_values(template) == [
        "intent 'which runs are still running' names STATE=RUNNING but gets the default FAILED"
    ]


def test_template_vars_avoid_names_the_shell_uses() -> None:
    """COLUMNS=id,name in zsh sets the terminal width to 0, and dex warns on every such answer."""
    assert nl2sh.reserved_name("COLUMNS")
    assert nl2sh.reserved_name("BASH_ENV")
    assert not nl2sh.reserved_name("COLUMN_LIST")
    for tool in nl2sh.load_tools().values():
        for template in tool["templates"]:
            for var in template.get("vars", []):
                assert not nl2sh.reserved_name(var["name"]), (template["id"], var["name"])


def test_every_tool_config_passes_lint() -> None:
    assert nl2sh.lint(nl2sh.load_tools()) == []


def test_installs_json_matches_the_tool_configs() -> None:
    """dex ships the install commands as JSON: rerun `python nl2sh.py installs` after a change."""
    assert json.loads(nl2sh.INSTALLS.read_text()) == nl2sh.installs(nl2sh.install_sources())


@pytest.mark.parametrize(
    ("entry", "error"),
    [
        ({"macos": ["brew install x"]}, "no source"),
        ({"macos": "brew install x", "source": ["u"]}, "one-line commands"),
        ({"windows": ["winget install x"], "source": ["u"]}, "unknown keys"),
        ({"binaries": ["y"], "any": ["pipx install x"], "source": ["u"]}, "y isn't in binaries"),
    ],
)
def test_installs_rejects_bad_entries(entry: dict[str, Any], error: str) -> None:
    with pytest.raises(ValueError, match=error):
        nl2sh.installs({"x": {"binaries": ["x"], "install": [entry]}})


def test_installs_rejects_two_ways_for_one_binary() -> None:
    entry = {"source": ["u"]}
    tools = {
        "a": {"binaries": ["aws"], "install": [{**entry, "macos": ["brew install awscli"]}]},
        "b": {"binaries": ["aws"], "install": [{**entry, "macos": ["pipx install awscli"]}]},
    }
    with pytest.raises(ValueError, match="installed differently"):
        nl2sh.installs(tools)


@pytest.mark.parametrize(
    ("tool", "validator", "versions", "expected"),
    [
        ("argo", "argo-help-parse", ("1.0", "2.0"), (True, False)),
        ("argo", "fake", ("1.0", "2.0"), (False, False)),
        ("aws-core", "aws-parse", (), (False, True)),
    ],
)
def test_build_part_validates_each_command_once_per_version(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    tool: str,
    validator: str,
    versions: tuple[str, ...],
    expected: tuple[bool, bool],
) -> None:
    cfg = dict(nl2sh.load_tools()[tool], versions=[{"version": v} for v in versions])
    for version in versions:
        bin_dir = tmp_path / "envs" / f"{tool}-{version}" / "bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / cfg["binaries"][0]).touch(mode=0o755)
    monkeypatch.setattr(nl2sh, "CACHE", tmp_path)
    monkeypatch.setattr(nl2sh, "PARTS", tmp_path / "parts")
    calls = []

    class Val:
        def run(self, p: dict[str, Any], bindir: Path | None) -> tuple[str, str, None]:
            target = bindir.parent.name if bindir else None
            calls.append((nl2sh.concrete(p)[0], target))
            return validator, "fail" if target == f"{tool}-2.0" else "ok", None

    summary = nl2sh.build_part(tool, cfg, Val())
    assert len(calls) == len(set(calls)) == max(1, len(versions)) * len({c for c, _ in calls})
    rows = [
        json.loads(line) for line in (tmp_path / "parts" / f"{tool}.jsonl").read_text().splitlines()
    ]
    plain = [row for row in rows if row["kind"] != "version"]
    if versions:
        assert summary["per_version_status"] == {
            "1.0": {"ok": len(plain)},
            "2.0": {"fail": len(plain)},
        }
        assert all(
            row["validation"] == "ok-some-versions" and row["valid_versions"] == ["1.0"]
            for row in rows
        )
    flags = ("pinned_parser_pass", "unpinned_parser_pass")
    assert rows and all(tuple(row[flag] for flag in flags) == expected for row in rows)
    assert all("_cmd" not in row for row in rows)
    legacy_rows = [{key: value for key, value in row.items() if key not in flags} for row in rows]
    current = nl2sh.parser_checked_counts(rows, {tool: summary}, {tool: cfg})
    legacy = nl2sh.parser_checked_counts(legacy_rows, {tool: summary}, {tool: cfg})
    assert current == legacy
    assert tuple(count[tool] for count in current) == tuple(len(rows) * flag for flag in expected)


def test_merge_holds_out_every_variant_of_an_intent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "parts").mkdir()
    monkeypatch.setattr(nl2sh, "PARTS", tmp_path / "parts")
    monkeypatch.setattr(nl2sh, "DATA", tmp_path)
    row = {
        "tool": "t",
        "template_id": "t-a",
        "group": "",
        "destructive": False,
        "verified": "docs",
        "validator": "bash",
        "validation": "ok",
        "cmd": "true",
    }
    rows = [
        dict(
            row, intent_idx=i, kind=k, text=f"do {i}", ctx=["Context: x"] if k == "context" else []
        )
        for i in range(3)
        for k in ("plain", "context")
    ]
    for pair in rows:
        pair["pinned_parser_pass"] = pair["kind"] == "plain"
        pair["unpinned_parser_pass"] = pair["kind"] == "context"
    rows.append(rows[0].copy())
    (tmp_path / "parts" / "t.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    def run() -> tuple[str, str]:
        summary = nl2sh.merge({"t": {}})["per_tool"]["t"]
        assert summary["parser_checked_pairs"] == 3
        assert summary["unpinned_parser_pairs"] == 2
        assert summary["train"] + summary["eval"] == 5
        return (tmp_path / "train.jsonl").read_text(), (tmp_path / "eval.jsonl").read_text()

    train, evals = run()
    assert run() == (train, evals)  # deterministic
    assert "do 2" in evals and "do 2" not in train
    assert train.count("\n") == 4  # both variants of intents 0 and 1


def test_parse_line_splits_values_and_resists_redos() -> None:
    line = 'Q=\'a b\' R="x \\" y" N=20 && echo $Q'
    assert nl2sh.parse_line(line) == ({"Q": "a b", "R": 'x \\" y', "N": "20"}, "echo $Q")
    # CodeQL py/redos: this used to backtrack exponentially; it must finish (and not match) at once.
    assert nl2sh.parse_line("A=" + '"" A=' * 5000) == ({}, "A=" + '"" A=' * 5000)


FAKE_COBRA = """#!/bin/sh
echo "$*" >> "$0.log"
case "$*" in
  "--help") printf 'Usage:\\n  fake [command]\\n\\nAvailable Commands:\\n  run  Run an image\\n' ;;
  *--bogus*) echo 'Error: unknown flag: --bogus'; exit 1 ;;
  "run --help"*) printf 'Usage:\\n  fake run [flags] IMAGE [COMMAND]\\n' ;;
  *) printf 'Usage:\\n  fake [command]\\n\\nAvailable Commands:\\n  run  Run an image\\n' ;;
esac
"""


@pytest.mark.skipif(shutil.which("sh") is None, reason="sh isn't installed")
def test_help_parse_puts_help_before_passed_on_arguments(tmp_path: Path) -> None:
    exe = tmp_path / "fake"
    exe.write_text(FAKE_COBRA)
    exe.chmod(0o755)
    v = nl2sh.Validators(None, True)
    assert v.help_parse(str(exe), ["fake", "run", "--rm", "alpine", "echo", "hi"]) == ("ok", None)
    # --help right after the command path, so it can't reach the program the command runs
    assert v.help_parse(str(exe), ["fake", "run", "alpine", "echo", "hi"]) == ("ok", None)
    calls = (tmp_path / "fake.log").read_text().splitlines()
    assert "run --help --rm alpine echo hi" in calls
    # run has no subcommands, so its positionals are never tried as one: no --help after the image
    assert [c for c in calls if c.startswith("run ") and not c.startswith("run --help")] == []
    assert v.help_parse(str(exe), ["fake", "run", "--bogus", "alpine"])[0] == "fail"
    assert v.help_parse(str(exe), ["fake", "bogus", "x"]) == (
        "fail",
        "unknown command 'bogus' under fake",
    )


def test_usage_depth_counts_command_words() -> None:
    assert nl2sh.usage_depth("Usage:  docker image ls [OPTIONS]") == 3
    assert nl2sh.usage_depth("Usage:\n  databricks fs [command]\n") == 2
    assert nl2sh.usage_depth("no help here") is None


@pytest.mark.parametrize(
    "heading",
    [
        "Available Commands:",
        "Commands:",
        "Basic Commands (Beginner):",
        "Main Commands",
        "Available Commands",
    ],
)
def test_subcommand_headings_of_cobra_docker_and_kubectl(heading: str) -> None:
    assert nl2sh.HAS_SUBCOMMANDS.search(f"Usage:\n  x [command]\n\n{heading}\n  ls  List\n")
    assert not nl2sh.HAS_SUBCOMMANDS.search("Usage:\n  x run [flags] IMAGE\n\nFlags:\n  --rm\n")


def test_subcommand_headings_ignore_flags_and_prose() -> None:
    assert not nl2sh.HAS_SUBCOMMANDS.search("  --show  Show Commands\n")
    assert not nl2sh.HAS_SUBCOMMANDS.search("Run this tool to list available Commands\n")
    assert not nl2sh.HAS_SUBCOMMANDS.search("Run this tool to list available commands\n")


def test_check_docs_rejects_local_file_urls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(nl2sh, "SNAP", tmp_path)
    source = tmp_path / "local.txt"
    source.write_text("local contents")
    url = source.as_uri()

    report = nl2sh.check_docs("tool", {"sources": [{"url": url}]})

    assert report == {"changed": [], "unreachable": [f"{url} (ValueError)"], "checked": 0}


def test_predict_rejects_local_file_endpoints_before_opening_output(tmp_path: Path) -> None:
    out = tmp_path / "predictions.jsonl"
    out.write_text("previous predictions")
    args = argparse.Namespace(endpoint=(tmp_path / "local").as_uri(), out=out)

    with pytest.raises(ValueError, match="endpoint must use HTTP or HTTPS"):
        nl2sh.predict(args)

    assert out.read_text() == "previous predictions"
