from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from dex import (
    __version__,
    cli,
    client,
    deletes,
    engine,
    install,
    prompt,
    render,
    search,
    server,
    templates,
)
from tests.conftest import LIBGOMP, Dirs, FakeEngine, fail_import


@pytest.fixture(autouse=True)
def installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every CLI counts as installed, and uv's and pipx's folders are on PATH."""
    monkeypatch.setattr(install, "which", lambda name: True)
    monkeypatch.setattr(install, "_on_path", lambda directory: True)


SHIPPED_BODIES = templates.bodies


@pytest.fixture(autouse=True)
def no_template_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """No unknown-template warning, as with no list shipped; the trained fixture restores it."""
    monkeypatch.setattr(templates, "bodies", frozenset)


@pytest.fixture(autouse=True)
def written_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """The written-out format, whichever one ships; the structured fixture switches to the other."""
    monkeypatch.setattr(prompt, "STRUCTURED", False)


@pytest.fixture
def trained(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(templates, "bodies", SHIPPED_BODIES)


@pytest.fixture
def model(dirs: Dirs, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = dirs.write("model.gguf", "not a real model")
    monkeypatch.setenv("DEX_MODEL", str(path))
    return path


def answer(monkeypatch: pytest.MonkeyPatch, text: str, truncated: bool = False) -> list[str]:
    """Make the model answer ``text``; returns the prompts it was sent."""
    prompts: list[str] = []

    def fake(request: str, lines: list[str], quiet: bool) -> tuple[str, bool, list[str], list[str]]:
        sent, listed, tools = cli._prompt(request, lines)
        prompts.append(sent)
        return text, truncated, listed, tools

    monkeypatch.setattr(cli, "_generate", fake)
    return prompts


@pytest.mark.parametrize(
    ("args", "flags", "words"),
    [
        (["peek", "at", "x"], set(), ["peek", "at", "x"]),
        (["-q", "--no-context", "list", "-l"], {"quiet", "no_context"}, ["list", "-l"]),
        (["--", "-rf", "files"], set(), ["-rf", "files"]),
        (["find", "files", "-mtime", "+7"], set(), ["find", "files", "-mtime", "+7"]),
        (["-", "x"], set(), ["-", "x"]),
    ],
)
def test_parse_args(args: list[str], flags: set[str], words: list[str]) -> None:
    opts = cli.parse_args(args)
    assert opts.flags == flags
    assert opts.words == words


def test_parse_args_init() -> None:
    assert cli.parse_args(["--init", "zsh"]).init == "zsh"
    assert cli.parse_args(["--init=zsh"]).init == "zsh"


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--vers"], "unknown option"),
        (["--init"], "needs a shell"),
        (["--init", "fish"], "supports zsh"),
    ],
)
def test_parse_args_errors(args: list[str], message: str) -> None:
    with pytest.raises(cli.UsageError, match=message):
        cli.parse_args(args)


def test_help_and_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--help"]) == 0
    assert "usage: dex" in capsys.readouterr().out
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out == f"dex {__version__}\n"


def test_init(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--init", "zsh"]) == 0
    assert capsys.readouterr().out.startswith("# dex zsh integration:")


def test_usage_errors(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([]) == 2
    assert cli.main(["--nope"]) == 2
    err = capsys.readouterr().err
    assert "say what you want" in err
    assert "try 'dex --help'" in err


def test_show_prompt(dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    monkeypatch.setenv("AWS_PROFILE", "etl")
    assert cli.main(["--show-prompt", "list", "s3", "buckets"]) == 0
    out = capsys.readouterr().out
    assert "AWS profile in use is etl\n\n<request>\nlist s3 buckets\n</request>" in out
    assert out.endswith("<|im_start|>assistant\n")
    assert cli.main(["--show-prompt", "--no-context", "list", "s3", "buckets"]) == 0
    assert "AWS profile" not in capsys.readouterr().out


def test_prints_the_command(dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    prompts = answer(monkeypatch, "```bash\nFILE=a.csv && duckdb -c \"from '$FILE'\"\n```")
    assert cli.main(["peek", "at", "a.csv"]) == 0
    out, err = capsys.readouterr()
    assert out == "FILE=a.csv && duckdb -c \"from '$FILE'\"\n"
    assert err == ""
    assert "<request>\npeek at a.csv\n</request>" in prompts[0]


def test_missing_cli_gets_a_hint(dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setattr(install, "which", lambda name: name not in ("duckdb", "csvlook"))
    line = "FILE=a.csv && duckdb -c \"from '$FILE'\" | csvlook"
    answer(monkeypatch, line)
    assert cli.main(["peek", "at", "a.csv"]) == 0
    out, err = capsys.readouterr()
    assert out == line + "\n"
    assert err == (
        "dex: duckdb not found, install with: brew install duckdb\n"
        "dex: csvlook not found, install with: uv tool install csvkit\n"
    )
    assert cli.main(["-q", "peek", "at", "a.csv"]) == 0
    assert capsys.readouterr().err == ""


def test_missing_cli_dex_does_not_know_gets_no_hint(
    dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(install, "which", lambda name: name != "mlr")
    answer(monkeypatch, "mlr --icsv head a.csv")
    assert cli.main(["peek", "at", "a.csv"]) == 0
    assert capsys.readouterr() == ("mlr --icsv head a.csv\n", "")


def test_missing_cli_with_only_an_install_page(
    dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setattr(install, "which", lambda name: name != "helm")
    answer(monkeypatch, "helm list")
    assert cli.main(["show", "releases"]) == 0
    assert capsys.readouterr().err == (
        "dex: helm not found, see https://helm.sh/docs/intro/install/ to install it\n"
    )


class Terminal:
    """stdin with a typed answer, seen as a terminal."""

    def __init__(self, reply: str | BaseException) -> None:
        self.reply = reply

    def isatty(self) -> bool:
        return True

    def readline(self) -> str:
        if isinstance(self.reply, BaseException):
            raise self.reply
        return self.reply


@pytest.fixture
def asking(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """duckdb is missing and offered; returns the CLIs dex installed."""
    ran: list[str] = []
    monkeypatch.setattr(cli, "_asking", lambda: True)
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setattr(install, "which", lambda name: name != "duckdb" or bool(ran))
    monkeypatch.setattr(install, "_user_level", lambda command: True)

    def run(command: str) -> int:
        ran.append("duckdb")
        return 0

    monkeypatch.setattr(install, "run", run)
    answer(monkeypatch, "duckdb -c x")
    return ran


QUESTION = "dex: duckdb isn't installed. Install it with: brew install duckdb"
QUESTION += " (Homebrew may update other packages)? [y/N] "


@pytest.mark.usefixtures("dirs")
def test_install_offer_yes_installs_then_answers(
    asking: list[str], monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr("sys.stdin", Terminal("y\n"))
    assert cli.main(["peek"]) == 0
    assert asking == ["duckdb"]
    assert capsys.readouterr() == ("duckdb -c x\n", QUESTION)  # installed, so no hint


@pytest.mark.usefixtures("dirs")
@pytest.mark.parametrize("reply", ["\n", "no\n", "", KeyboardInterrupt()])
def test_install_offer_anything_else_is_no(
    asking: list[str], monkeypatch: pytest.MonkeyPatch, capsys: Any, reply: Any
) -> None:
    monkeypatch.setattr("sys.stdin", Terminal(reply))
    assert cli.main(["peek"]) == 0
    assert asking == []
    out, err = capsys.readouterr()
    assert out == "duckdb -c x\n"
    assert err.startswith(QUESTION)
    assert err.endswith("dex: duckdb not found, install with: brew install duckdb\n")


@pytest.mark.usefixtures("dirs")
@pytest.mark.parametrize(
    ("result", "said"),
    [
        (5, "install failed (exit 5)"),
        (KeyboardInterrupt(), "install stopped"),
        (OSError("bad interpreter"), "install failed: bad interpreter"),
    ],
)
def test_install_offer_failure_still_answers(
    asking: list[str], monkeypatch: pytest.MonkeyPatch, capsys: Any, result: Any, said: str
) -> None:
    def run(command: str) -> int:
        if isinstance(result, BaseException):
            raise result
        return int(result)

    monkeypatch.setattr(install, "run", run)
    monkeypatch.setattr("sys.stdin", Terminal("y\n"))
    assert cli.main(["peek"]) == 0
    out, err = capsys.readouterr()
    assert out == "duckdb -c x\n"
    assert f"dex: {said}\n" in err
    assert err.endswith("dex: duckdb not found, install with: brew install duckdb\n")


def test_asking_only_in_the_zsh_integration_at_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin", Terminal(""))
    monkeypatch.setattr("sys.stderr", Terminal(""))
    monkeypatch.setenv("DEX_ASK", "1")
    assert cli._asking()
    monkeypatch.setenv("DEX_ASK", "0")
    assert not cli._asking()
    monkeypatch.setenv("DEX_ASK", "1")
    monkeypatch.setattr(Terminal, "isatty", lambda self: False)
    assert not cli._asking()


@pytest.mark.usefixtures("dirs")
def test_quiet_never_asks(asking: list[str], monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    monkeypatch.setattr("sys.stdin", Terminal("y\n"))
    assert cli.main(["-q", "peek"]) == 0
    assert capsys.readouterr() == ("duckdb -c x\n", "")
    assert asking == []


def test_destructive(dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    answer(monkeypatch, "rm -rf ./out")
    assert cli.main(["clean", "out"]) == 3
    out, err = capsys.readouterr()
    assert out == "rm -rf ./out\n"
    assert "looks destructive (rm)" in err
    assert cli.main(["-q", "clean", "out"]) == 3
    assert capsys.readouterr().err == ""


def test_in_place_edit_with_a_backup_still_warns(
    dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    line = 'OLD=a NEW=b FILE=config.yaml && sed -i.bak "s/$OLD/$NEW/g" "$FILE"'
    answer(monkeypatch, line)
    assert cli.main(["replace", "a", "with", "b", "in", "config.yaml"]) == 3
    out, err = capsys.readouterr()
    assert out == line + "\n"
    assert "looks destructive (in-place edit)" in err


def test_delete_in_its_trained_form(
    dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    head = "LOCAL_DIR=./fixtures REMOTE_PATH=dbfs:/a/"
    body = 'databricks fs cp -r "$LOCAL_DIR" "$REMOTE_PATH" --overwrite'
    answer(monkeypatch, f'{head} OVERWRITE=true && {body} "$OVERWRITE"')
    assert cli.main(["upload", "a", "folder"]) == 3
    out, err = capsys.readouterr()
    assert out == f"{head} && {body}\n"
    assert err.splitlines()[:2] == [
        "dex: changed this to the form dex was trained on for databricks fs cp"
        ' (removed "$OVERWRITE" OVERWRITE=true); read it first',
        "dex: warning: this looks destructive (overwrite mode). Read it before you run it.",
    ]
    assert cli.main(["-q", "upload", "a", "folder"]) == 3
    assert capsys.readouterr() == (f"{head} && {body}\n", "")


def test_delete_kept_for_another_model(
    model: Path, dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    line = 'LOCAL_DIR=./a REMOTE_PATH=dbfs:/a/ && databricks fs cp -r "$LOCAL_DIR" "$REMOTE_PATH"'
    line += ' --overwrite "$LOCAL_DIR"'
    answer(monkeypatch, line)
    assert cli.main(["upload", "a", "folder"]) == 3
    assert capsys.readouterr().out == line + "\n"


def test_delete_rebuild_that_wont_parse_is_dropped(
    dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    from dex import deletes

    answer(monkeypatch, "rm -rf ./out")
    monkeypatch.setattr(deletes, "fix", lambda line: ("A=1", ["x"]))
    assert cli.main(["clean", "out"]) == 3
    assert capsys.readouterr().out == "rm -rf ./out\n"


def test_placeholders(dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    answer(monkeypatch, 'ID=<cluster-id> && aws emr describe-cluster --cluster-id "$ID"')
    assert cli.main(["describe", "my", "cluster"]) == 0
    assert "fill in <cluster-id> before you run it" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("line", "hint"),
    [
        ('PG_URI=postgresql://h/db && psql "$PG_URI"', ""),
        (
            'psql "$PG_URI"',
            "set $PG_URI before you run it; it isn't set in the command or exported",
        ),
        (
            'psql "$HOME_DB"',
            "set $HOME_DB before you run it; it isn't set in the command or exported",
        ),
        ("echo \"$RANDOM $HOME ${X:-d} \\$Z\" '$Y'", ""),
        ("echo $'$Y'", ""),
        ("cd /tmp && X=1 && echo $X", ""),
        ('for f in *.csv; do wc -l "$f"; done', ""),
        ('ls | while IFS= read -r line; do echo "$line"; done', ""),
        (
            'curl "u=$A_USER&p=$A_PASS"',
            "set $A_USER and $A_PASS before you run it; they aren't set in the command or exported",
        ),
        (
            'echo "$A $B $C $A"',
            "set $A, $B and $C before you run it; they aren't set in the command or exported",
        ),
        (
            'F=<sql-file> && psql "$PG_URI" -f "$F"',
            "fill in <sql-file> and set $PG_URI before you run it;"
            " $PG_URI isn't set in the command or exported",
        ),
        (
            'F=<f> && echo "$A $B"',
            "fill in <f> and set $A and $B before you run it;"
            " $A and $B aren't set in the command or exported",
        ),
    ],
)
def test_unset_variable_hint(
    dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any, line: str, hint: str
) -> None:
    for name in ("PG_URI", "HOME_DB", "X", "Y", "Z", "A_USER", "A_PASS", "A", "B", "C"):
        monkeypatch.delenv(name, raising=False)
    answer(monkeypatch, line)
    assert cli.main(["do", "it"]) == 0
    out, err = capsys.readouterr()
    assert out == line + "\n"
    assert ("dex: " + hint + "\n" if hint else "") in err
    assert "isn't set" in err or "aren't set" in err if hint else "set in the command" not in err


def test_unset_variable_hint_exported_quiet_and_destructive(
    dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    line = 'F=db.dump && pg_restore -d "$PG_URI" --clean --if-exists --no-owner "$F"'
    monkeypatch.delenv("PG_URI", raising=False)
    answer(monkeypatch, line)
    assert cli.main(["replace", "tables"]) == 3
    err = capsys.readouterr().err
    assert "looks destructive" in err and "set $PG_URI before you run it" in err
    assert cli.main(["-q", "replace", "tables"]) == 3
    assert capsys.readouterr().err == ""
    monkeypatch.setenv("PG_URI", "postgresql://h/db")
    assert cli.main(["replace", "tables"]) == 3
    assert "PG_URI" not in capsys.readouterr().err


def test_errors_exit_1(dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    answer(monkeypatch, "echo hi", truncated=True)
    assert cli.main(["say", "hi"]) == 1
    assert "dex: the answer was cut off" in capsys.readouterr().err
    answer(monkeypatch, "echo \x1b]0;pwned\x07")
    assert cli.main(["say", "hi"]) == 1
    assert "\x1b" not in capsys.readouterr().err


def test_model_missing(dirs: Dirs, no_model_package: None, capsys: Any) -> None:
    assert cli.main(["say", "hi"]) == 1
    assert "no model is installed" in capsys.readouterr().err


def test_missing_libgomp_in_process(
    model: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setenv("DEX_IDLE", "0")
    monkeypatch.setenv("DEX_THREADS", "1")
    (tmp_path / "os-release").write_text("ID=debian\n")
    monkeypatch.setattr(engine, "OS_RELEASE", (str(tmp_path / "os-release"),))
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setattr("os.geteuid", lambda: 1000)
    fail_import(monkeypatch, LIBGOMP)
    assert cli.main(["say", "hi"]) == 1
    assert capsys.readouterr().err == (
        "dex: missing system library libgomp.so.1. "
        "Run 'sudo apt-get install libgomp1' where dex runs, then retry.\n"
    )


def test_interrupt(dirs: Dirs, monkeypatch: pytest.MonkeyPatch) -> None:
    def stop(request: str, lines: list[str], quiet: bool) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_generate", stop)
    assert cli.main(["say", "hi"]) == 130


def test_unexpected_errors_propagate(dirs: Dirs, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(request: str, lines: list[str], quiet: bool) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(cli, "_generate", boom)
    with pytest.raises(RuntimeError):
        cli.main(["say", "hi"])


@pytest.mark.parametrize(("value", "minutes"), [("", 15.0), ("0", 0.0), (" 2.5 ", 2.5)])
def test_idle(monkeypatch: pytest.MonkeyPatch, value: str, minutes: float) -> None:
    monkeypatch.setenv("DEX_IDLE", value)
    assert cli._idle_minutes() == minutes


def test_idle_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEX_IDLE", "1e12")
    assert cli._idle_minutes() == cli.MAX_IDLE_MINUTES


@pytest.mark.parametrize(
    ("value", "threads"), [("", "auto"), ("0", "auto"), ("x", "auto"), ("4", "4")]
)
def test_threads(monkeypatch: pytest.MonkeyPatch, value: str, threads: str) -> None:
    monkeypatch.setenv("DEX_THREADS", value)
    assert cli._threads() == threads


@pytest.mark.parametrize("value", ["soon", "-1", "inf", "nan"])
def test_idle_bad(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("DEX_IDLE", value)
    with pytest.raises(cli.UsageError, match="DEX_IDLE"):
        cli._idle_minutes()


def test_generate_through_the_warm_process(
    model: Path, monkeypatch: pytest.MonkeyPatch, runtime: Path
) -> None:
    seen: dict[str, Any] = {}

    def call(path: str, payload: dict[str, Any], command: list[str]) -> dict[str, Any]:
        seen.update(path=path, payload=payload, command=command)
        return {"text": "echo hi", "truncated": False}

    monkeypatch.setattr(client, "call", call)
    assert cli._generate("list it", ["A is b"], quiet=False) == ("echo hi", False, [], [])
    assert seen["payload"] == {
        "idle": 15.0,
        "prompt": prompt.render(prompt.user("list it", ["A is b"])),
        "max_tokens": 200,
        "stop": ["\n\n", "</request>"],
    }
    assert Path(seen["path"]).parent == runtime / "dex"
    assert seen["command"][1:4] == ["-P", "-m", "dex.server"]


def test_generate_in_process(model: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEX_IDLE", "0")
    monkeypatch.setenv("DEX_THREADS", "2")
    fake = FakeEngine("ls")
    made: list[tuple[str, int, str]] = []

    def make(path: str, threads: int, http_socket: str) -> FakeEngine:
        made.append((path, threads, http_socket))
        return fake

    monkeypatch.setattr(engine, "LlamaEngine", make)
    assert cli._generate("list it", ["A is b"], quiet=False) == ("ls", False, [], [])
    assert made[0][:2] == (str(model), 2)
    assert fake.prompts == [prompt.render(prompt.user("list it", ["A is b"]))]


def test_generate_falls_back_when_the_dir_is_unusable(
    model: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    def unusable(model: str, threads: str) -> str:
        raise client.UnusableDirError("/tmp/dex-1 isn't a private directory owned by you")

    monkeypatch.setattr(client, "socket_path", unusable)
    monkeypatch.setattr(engine, "LlamaEngine", lambda *a: FakeEngine("ls"))
    assert cli._generate("list it", [], quiet=False) == ("ls", False, [], [])
    assert "loading the model in this process instead" in capsys.readouterr().err


def test_stop(monkeypatch: pytest.MonkeyPatch, runtime: Path) -> None:
    (runtime / "dex").mkdir(mode=0o700)
    for name in ("a.sock", "a.http.sock", "a.lock", "b.sock"):
        (runtime / "dex" / name).write_text("")
    sent: list[str] = []

    def call(path: str, payload: dict[str, Any], command: None, timeout: float) -> dict[str, Any]:
        sent.append(Path(path).name)
        assert payload == {"op": "stop"}
        raise client.ServerNotRunningError("the model process isn't running")

    monkeypatch.setattr(client, "call", call)
    assert cli.main(["--stop"]) == 0
    assert sent == ["a.sock", "b.sock"]


@pytest.mark.parametrize(
    ("source", "text"),
    [
        ("env", "no-such-cli x"),
        ("package", "no-such-cli x"),
        ("split", "no-such-cli x"),
        ("package", "!no-such-cli x"),  # the structured format, both modes
        ("package", "@no.such []"),
    ],
)
def test_request_path_imports_stay_light(
    dirs: Dirs, monkeypatch: pytest.MonkeyPatch, source: str, text: str
) -> None:
    """Startup time is a feature: keep slow modules off the request path."""
    import subprocess
    import sys

    if source == "env":
        expected = dirs.write("model.gguf", "not a real model")
        monkeypatch.setenv("DEX_MODEL", str(expected))
    else:  # the default path: find the model in the installed dex_model package
        package = dirs.home / "site" / "dex_model"
        package.mkdir(parents=True)
        if source == "package":
            (package / "__init__.py").write_text("")
            expected = package / "dex.gguf"
        else:  # the parts from dex-model-1 and dex-model-2, in a namespace package
            (package / "dex-0.1.0-00002-of-00002.gguf").write_text("not a real model")
            expected = package / "dex-0.1.0-00001-of-00002.gguf"
        expected.write_text("not a real model")
        monkeypatch.setenv("PYTHONPATH", str(package.parent))

    slow = (
        "pathlib",
        "typing",
        "contextlib",
        "subprocess",
        "shutil",
        "xllamacpp",
        "importlib.util",
    )
    code = (
        "import sys\n"
        # a venv's site hook may load one first; forget it, so only dex can bring it back
        f"for m in {slow!r}: sys.modules.pop(m, None)\n"
        "from dex import cli, client, prompt\n"
        f"prompt.STRUCTURED = {text.startswith(('!', '@'))}\n"
        # a CLI nobody has, so the install table is read too
        "used = []\n"
        "def call(path, payload, command):\n"
        # both load only after the model has answered
        "    assert not {'dex.render', 'dex.search', 'dex.templates'} & set(sys.modules)\n"
        "    used.append(command[command.index('--model') + 1])\n"
        f"    return {{'text': {text!r}, 'truncated': False, 'listed': ['no.such']}}\n"
        "client.call = call\n"
        "cli.main(['--', 'first', 'rows', 'of', 'a.parquet', 'in', 's3', 'and', 'kafka'])\n"
        "print(' '.join(used))\n"
        "print(' '.join(sorted(sys.modules)))\n"
    )
    out = subprocess.run(  # nosec B603
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout
    lines = out.splitlines()
    assert lines[-2] == str(expected)
    loaded = set(lines[-1].split())
    for module in slow:
        assert module not in loaded, module


UNTRAINED = "dex: dex wasn't trained on this exact command; check it before you run it\n"


@pytest.mark.parametrize(
    ("line", "warned"),
    [
        ('GCS_PATH=gs://b && gcloud storage ls --tree "$GCS_PATH"', True),  # off-template
        ("abctl version", False),  # a bare template body
        ("abctl version --json", True),
        ("abctl  version", True),  # compared exactly
    ],
)
def test_untrained_command(
    trained: None, dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any, line: str, warned: bool
) -> None:
    answer(monkeypatch, line)
    assert cli.main(["do", "it"]) == 0
    out, err = capsys.readouterr()
    assert out == line + "\n"
    assert err == (UNTRAINED if warned else "")


def test_untrained_on_template_with_values(
    trained: None, dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    answer(monkeypatch, "MSG='a && b' GCS_PATH=gs://b/x && gcloud storage ls \"$GCS_PATH\"")
    assert cli.main(["list", "it"]) == 0
    assert capsys.readouterr().err == ""


def test_untrained_quiet_custom_model_or_no_list(
    trained: None, dirs: Dirs, model: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    answer(monkeypatch, "abctl version --json")
    assert cli.main(["do", "it"]) == 0  # DEX_MODEL is set by the model fixture
    assert capsys.readouterr().err == ""
    monkeypatch.delenv("DEX_MODEL")
    assert cli.main(["-q", "do", "it"]) == 0
    assert capsys.readouterr().err == ""
    dirs.write("bad.txt").write_bytes(b"abctl version\n\xff\n")
    for unreadable in ("missing.txt", "bad.txt", "."):  # absent, not UTF-8, a directory
        monkeypatch.setattr(templates, "_FILE", str(dirs.home / unreadable))
        SHIPPED_BODIES.cache_clear()
        try:
            assert cli.main(["do", "it"]) == 0
        finally:
            SHIPPED_BODIES.cache_clear()
        assert capsys.readouterr() == ("abctl version --json\n", "")


NO_FLAG = (
    "dex: dex's dbt 1.9.11/1.12.7 table has no --full-run for run; check it before you run it\n"
)


def test_unknown_flag_named_in_place_of_untrained(
    trained: None, dirs: Dirs, model: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    answer(monkeypatch, "dbt run --full-run")
    assert (
        cli.main(["do", "it"]) == 0
    )  # a custom model: no template list, but the tables describe the tools
    assert capsys.readouterr() == ("dbt run --full-run\n", NO_FLAG)
    monkeypatch.delenv("DEX_MODEL")
    assert cli.main(["do", "it"]) == 0
    assert capsys.readouterr().err == NO_FLAG  # one line, not two
    assert cli.main(["-q", "do", "it"]) == 0
    assert capsys.readouterr().err == ""
    answer(monkeypatch, "dbt run --select x --threads 4")  # every flag known: the generic line
    assert cli.main(["do", "it"]) == 0
    assert capsys.readouterr().err == UNTRAINED


def test_untrained_and_destructive(
    trained: None, dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    answer(monkeypatch, "gcloud storage rm -r -q gs://b/x")  # a literal path: never rebuilt
    assert cli.main(["delete", "it"]) == 3
    err = capsys.readouterr().err
    assert "looks destructive" in err
    assert err.endswith(UNTRAINED)
    answer(monkeypatch, 'GCS_PATH=gs://b/x && gcloud storage rm -r "$GCS_PATH"')
    assert cli.main(["delete", "it"]) == 3
    assert "trained" not in capsys.readouterr().err
    answer(
        monkeypatch, "databricks fs rm -r --everything dbfs:/tmp/x"
    )  # a literal path: never rebuilt
    assert cli.main(["delete", "it"]) == 3  # the exit code still means only destructive
    err = capsys.readouterr().err
    assert "looks destructive" in err
    assert err.endswith("table has no --everything for fs rm; check it before you run it\n")


@pytest.fixture
def structured(
    trained: None, dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> Iterator[Path]:
    """The structured format switched on, with a small shipped table."""

    def slot(name: str, kind: str = "shell") -> dict[str, str]:
        return {"name": name, "default": f"<{name.lower()}>", "kind": kind}

    table = {
        "gguf_sha256": None,
        "templates": {
            "t.copy": [[slot("SRC"), slot("DEST")], 't cp "$SRC" "$DEST"'],
            "t.jq": [[slot("FIELD", "field")], 'jq ".$FIELD" a.json'],
            "gcs.rm": [[slot("GCS_PATH")], 'gcloud storage rm -r -q "$GCS_PATH"'],
            "u.other": [[], "u other"],
            "v.other": [[], "v other"],
        },
        "free_text": ["uptime"],
    }
    path = dirs.write("templates.json", json.dumps(table))
    ids = ["gcs.rm", "t.copy", "t.jq", "u.other", "v.other"]
    found = {"copy": {1: 2}, "delete": {0: 2}, "field": {2: 1}, "it": {0: 1, 1: 1, 3: 1}}
    index = search.Index(ids, [1, 2, 1, 0, 0], found, {"gcs": {"gcs": 0.5}}, threshold=0.5)
    (dirs.home / "search.json.z").write_bytes(search.dump(index))
    monkeypatch.setattr(prompt, "INDEX", str(dirs.home / "search.json.z"))
    monkeypatch.setattr(prompt, "STRUCTURED", True)
    monkeypatch.setattr(templates, "TABLE", str(path))
    SHIPPED_BODIES.cache_clear()
    yield path
    SHIPPED_BODIES.cache_clear()


def test_structured_answer_is_written_from_its_template(
    structured: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    def never(*args: Any) -> Any:
        raise AssertionError("a rendered line is the trained form")

    monkeypatch.setattr(templates, "unknown", never)
    monkeypatch.setattr(deletes, "fix", never)
    prompts = answer(monkeypatch, '@t.copy ["a b","$(id)"]\n')
    assert cli.main(["copy", "it"]) == 0
    assert capsys.readouterr() == ("SRC='a b' DEST='$(id)' && t cp \"$SRC\" \"$DEST\"\n", "")
    assert prompt.SYSTEMS[True] in prompts[0]
    answer(monkeypatch, '@gcs.rm ["gs://b/x"]')
    assert cli.main(["delete", "it"]) == 3  # destructive: still warned about
    out, err = capsys.readouterr()
    assert out == 'GCS_PATH=gs://b/x && gcloud storage rm -r -q "$GCS_PATH"\n'
    assert "looks destructive" in err
    assert cli.main(["-q", "delete", "it"]) == 3
    assert capsys.readouterr() == (out, "")


SHRUG = "dex: I've got nothing for that one, and I'd rather shrug than guess.\n"
TRY = "Try naming the tool and what you want it to do.\n"
LINE = 'SRC=a DEST=b && t cp "$SRC" "$DEST"\n'


@pytest.mark.parametrize(
    ("text", "truncated", "reason"),
    [
        ("?", False, "the model has no command for this"),
        ("? SECRET", False, "the answer has no @ or ! tag and isn't ? alone"),
        ("?\nSECRET", False, "the answer isn't one line of readable text"),
        ("?", True, "the answer was cut off"),
        ("!", False, "the answer holds no command"),
        ('@t.nope ["SECRET"]', False, "the template id is unknown"),
        ('@t.copy ["SECRET"]', False, "the template takes 2 values, not 1"),
        ('@t.copy ["SECRET",1]', False, "the value of DEST isn't a string"),
        ('@t.copy ["SECRET","b"] && rm x', False, "the values aren't one JSON array"),
        ('@t.copy ["SECRET","\\n"]', False, "the value of DEST holds unreadable characters"),
        ('@t.jq ["SECRET | env"]', False, "the value of FIELD isn't a safe field"),
        ('@t.copy ["SECRET","b', True, "the answer was cut off"),
        ("echo SECRET", False, "the answer has no @ or ! tag and isn't ? alone"),
        ('`@t.copy ["SECRET","b"]`', False, "the answer has no @ or ! tag and isn't ? alone"),
        ("", False, "the answer has no @ or ! tag and isn't ? alone"),
    ],
)
@pytest.mark.parametrize("quiet", [[], ["-q"]])
def test_structured_refusal_prints_no_command(
    structured: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    text: str,
    truncated: bool,
    reason: str,
    quiet: list[str],
) -> None:
    """Whatever broke, dex says the same thing, and -q doesn't hide it."""
    monkeypatch.setattr(cli, "_offer_install", pytest.fail)
    monkeypatch.setattr(cli, "_asking", lambda: True)
    answer(monkeypatch, text, truncated)
    assert cli.main([*quiet, "copy", "delete"]) == 1
    assert capsys.readouterr() == ("", f"{SHRUG}Closest tools I know: gcs, t. {TRY}")
    assert cli.main([*quiet, "zzz"]) == 1  # no good match: no tools
    assert capsys.readouterr() == ("", SHRUG)
    table = templates.load()[0]
    with pytest.raises(render.RefusedError) as caught:
        render.render(text, table, truncated=truncated, listed=list(table))
    assert str(caught.value) == reason


def test_the_named_tools(structured: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    """Those of the two best templates, once each, and only from the threshold up."""
    index = search.load()
    score = index.rank("copy field", 1)[1]
    for threshold, tools in ((score, "Closest tools I know: t. " + TRY), (score + 0.01, "")):
        index.threshold = threshold
        Path(prompt.INDEX).write_bytes(search.dump(index))
        answer(monkeypatch, "?")
        assert cli.main(["copy", "field"]) == 1
        assert capsys.readouterr() == ("", SHRUG + tools)


@pytest.mark.parametrize("accept", [False, True])
def test_an_unlisted_id(
    structured: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, accept: bool
) -> None:
    assert render.ACCEPT_UNLISTED is False
    monkeypatch.setattr(render, "ACCEPT_UNLISTED", accept)
    monkeypatch.setattr(prompt, "LISTED", 1)
    prompts = answer(monkeypatch, '@t.copy ["a","b"]')
    assert cli.main(["-q", "delete", "it"]) == (0 if accept else 1)
    assert '\ngcs.rm/1 gcloud storage rm -r -q "$GCS_PATH"\n\n<request>' in prompts[0]
    assert "t.copy" not in prompts[0]
    out, err = capsys.readouterr()
    assert (out, err == "") == ((LINE, True) if accept else ("", False))
    assert cli.main(["-q", "copy", "it"]) == 0  # listed: always fine
    assert capsys.readouterr() == (LINE, "")
    answer(monkeypatch, "@t.nope []")  # an invented id never is
    assert cli.main(["-q", "copy", "it"]) == 1
    assert capsys.readouterr().out == ""


def test_every_path_sends_the_same_prompt(
    structured: Path, runtime: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """The warm process, no warm process and --show-prompt."""
    (structured.parent / "m.gguf").write_text("")
    monkeypatch.setattr(engine, "model_path", lambda: str(structured.parent / "m.gguf"))
    monkeypatch.setenv("AWS_PROFILE", "etl")
    fake = FakeEngine("?")
    monkeypatch.setattr(engine, "LlamaEngine", lambda *a: fake)
    request = ["copy", "my", "s3", "field"]
    assert cli.main(["--show-prompt", *request]) == 0
    shown = capsys.readouterr().out
    assert shown == prompt.render(
        't.jq/1 jq ".$FIELD" a.json\nt.copy/2 t cp "$SRC" "$DEST"\n'
        'gcs.rm/1 gcloud storage rm -r -q "$GCS_PATH"\nu.other/0 u other\nv.other/0 v other\n\n'
        "AWS profile in use is etl\n\n"
        "<request>\ncopy my s3 field\n</request>"
    )
    warm = threading.Thread(
        target=lambda: server.serve(fake, Path(path), 30.0, (search.load(), templates.load()[0])),
        daemon=True,
    )
    path = client.socket_path(str(structured.parent / "m.gguf"), "auto")

    def start(path: str, command: Any) -> None:
        warm.start()
        for _ in range(500):
            if Path(path).exists():
                return
            threading.Event().wait(0.01)
        raise AssertionError("server didn't start")

    monkeypatch.setattr(client, "start", start)
    said = f"{SHRUG}Closest tools I know: t. {TRY}"
    try:
        assert cli.main(request) == 1
        assert capsys.readouterr() == ("", said)
    finally:
        client.call(path, {"op": "stop"}, None)
        warm.join(5)
    monkeypatch.setenv("DEX_IDLE", "0")
    assert cli.main(request) == 1
    assert capsys.readouterr() == ("", said)
    assert fake.prompts == [shown, shown]


@pytest.mark.parametrize("missing", ["text", "truncated", "listed", "tools"])
def test_structured_with_an_incomplete_reply(
    structured: Path,
    model: Path,
    runtime: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    missing: str,
) -> None:
    reply = {"text": "!uptime", "truncated": False, "listed": ["t.copy"], "tools": ["t"]}
    monkeypatch.setattr(client, "call", lambda *a: reply)
    assert cli.main(["-q", "copy", "it"]) == 0  # complete, so the missing field is the fault
    assert capsys.readouterr() == ("uptime\n", "")
    del reply[missing]
    assert cli.main(["-q", "copy", "it"]) == 1
    assert capsys.readouterr() == ("", "dex: the model process sent an incomplete reply\n")


def test_structured_with_a_prompt_over_the_context(
    structured: Path, model: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """The engine's error is shown: it isn't the "no command" message, and no command comes."""
    error = "request (1035 tokens) exceeds the available context size (1024 tokens)"

    class Full:
        def complete(self, *args: Any) -> tuple[str, bool]:
            raise engine.ModelError(error)

    monkeypatch.setattr(engine, "LlamaEngine", lambda *a: Full())
    monkeypatch.setenv("DEX_IDLE", "0")
    assert cli.main(["-q", "copy", "it"]) == 1
    assert capsys.readouterr() == ("", f"dex: {error}\n")


@pytest.mark.parametrize("content", [None, b"junk"])
def test_structured_without_an_index(
    structured: Path, runtime: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, content: Any
) -> None:
    """A broken installation has its own error on every path, and the model isn't loaded for it."""
    if content is None:
        Path(prompt.INDEX).unlink()
    else:
        Path(prompt.INDEX).write_bytes(content)
    (structured.parent / "m.gguf").write_text("")
    monkeypatch.setattr(engine, "model_path", lambda: str(structured.parent / "m.gguf"))
    monkeypatch.setattr(engine, "LlamaEngine", pytest.fail)
    monkeypatch.setattr(server, "LlamaEngine", pytest.fail)
    kind = "FileNotFoundError" if content is None else "error"
    error = f"dex's search index can't be read ({kind}); reinstall dex-cli\n"
    assert cli.main(["--show-prompt", "copy", "it"]) == 1
    assert capsys.readouterr() == ("", f"dex: {error}")
    args = ["--socket", str(runtime / "s.sock"), "--model", "m", "--threads", "1", "--idle", "1"]
    assert server.main(args) == 1  # what the warm process says when it can't start
    assert capsys.readouterr() == ("", f"dex server: {error}")
    monkeypatch.setenv("DEX_IDLE", "0")
    assert cli.main(["copy", "it"]) == 1
    assert capsys.readouterr() == ("", f"dex: {error}")


def test_structured_free_text_goes_down_todays_path(
    structured: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    answer(monkeypatch, "!uptime")
    assert cli.main(["load"]) == 0
    assert capsys.readouterr() == ("uptime\n", "")  # a trained free-text body
    answer(monkeypatch, "! `uptime -p`")
    assert cli.main(["load"]) == 0
    assert capsys.readouterr() == ("uptime -p\n", UNTRAINED)
    answer(monkeypatch, "!@x y")
    assert cli.main(["-q", "load"]) == 0
    assert capsys.readouterr() == ("@x y\n", "")
    answer(monkeypatch, "!GCS_PATH=gs://b/x && gcloud storage rm -r --force $GCS_PATH")
    assert cli.main(["delete", "it"]) == 3
    answer(monkeypatch, "!echo 'a")
    capsys.readouterr()
    assert cli.main(["load"]) == 1
    assert capsys.readouterr() == ("", SHRUG)  # broken free text is no command either


def _table(variables: object, body: object = "t", free_text: object = ()) -> str:
    """A shipped table whose one template is t.copy."""
    return json.dumps({"templates": {"t.copy": [variables, body]}, "free_text": free_text})


SLOT = {"name": "A", "default": "", "kind": "shell"}
BAD: tuple[object, ...] = (None, 1, [])


@pytest.mark.parametrize(
    "content",
    [
        *(None, "", "{", "[]", '{"templates": {"a": 1}}', "\xff", "[" * 200_000),
        *('{"templates": {"t.copy": "ab"}, "free_text": []}', '{"templates": {}}'),
        *(_table(None), _table({}), _table("ab"), _table(["A"]), _table([SLOT, None])),
        *(_table([{**SLOT, key: value}]) for key in SLOT for value in BAD),
        _table([{**SLOT, "kind": "sqll"}]),
        _table([{"name": "A", "kind": "shell"}]),
        *(_table([], None), _table([], ["t"]), _table([], free_text="ab")),
        *(_table([], free_text=[1]), _table([], free_text=[["a"]])),
    ],
)
def test_structured_without_a_table(
    structured: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, content: str | None
) -> None:
    """The prompt shows the listed templates' commands, so no answer is asked for without them."""
    if content is None:
        structured.unlink()
    else:
        structured.write_bytes(content.encode("latin-1"))
    prompts = answer(monkeypatch, "!uptime -p")
    assert cli.main(["do", "it"]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "template table can't be read" in err
    assert prompts == []
    args = ["--socket", str(structured.parent / "s"), "--model", "m", "--threads", "1"]
    assert server.main([*args, "--idle", "1"]) == 1  # the warm process doesn't start either
    assert "dex server: dex's template table can't be read" in capsys.readouterr().err


def test_structured_with_a_custom_model(
    structured: Path, model: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    answer(monkeypatch, '@t.copy ["a","b"]')
    assert cli.main(["do", "it"]) == 0
    out, err = capsys.readouterr()
    assert out == LINE
    note = (
        "dex: the templates and their index are the shipped model's, "
        "which may not match DEX_MODEL\n"
    )
    assert err == note
    assert cli.main(["-q", "do", "it"]) == 0
    assert capsys.readouterr() == (out, "")
    assert cli.main(["--show-prompt", "do", "it"]) == 0
    assert capsys.readouterr().err == note


def test_a_tag_means_nothing_with_the_switch_off(
    dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    for text in ('@t.copy ["a","b"]', "!uptime"):
        prompts = answer(monkeypatch, text)
        assert cli.main(["do", "it"]) == 0
        assert capsys.readouterr() == (text + "\n", "")
        assert prompt.SYSTEMS[False] in prompts[0]


def test_stop_failure(
    runtime: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = Path(client.runtime_dir())
    for name in ("a.sock", "b.sock"):
        (directory / name).touch()
    sent: list[str] = []

    def call(path: str, payload: dict[str, Any], command: None, timeout: float) -> dict[str, Any]:
        sent.append(Path(path).name)
        if len(sent) == 1:
            raise client.ServerError("busy")
        return {"ok": True}

    monkeypatch.setattr(client, "call", call)
    assert cli.main(["--stop"]) == 1
    assert sent == ["a.sock", "b.sock"]
    err = capsys.readouterr().err
    assert "a.sock" in err and "busy" in err


def test_stop_stale_socket(runtime: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import socket

    with socket.socket(socket.AF_UNIX) as stale:
        stale.bind(str(Path(client.runtime_dir()) / "stale.sock"))
    assert cli.main(["--stop"]) == 0
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("timeout", [True, False])
def test_stop_unconfirmed(
    runtime: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    timeout: bool,
) -> None:
    (Path(client.runtime_dir()) / "model.sock").touch()

    def exchange(*args: object) -> dict[str, object]:
        if timeout:
            raise TimeoutError
        return {}

    monkeypatch.setattr(client, "_exchange", exchange)
    assert cli.main(["--stop"]) == 1
    err = capsys.readouterr().err
    if timeout:
        assert "busy" in err and "may stop when its current request finishes" in err
    else:
        assert "stop was not acknowledged" in err
