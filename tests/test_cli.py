from __future__ import annotations

import zlib
from pathlib import Path
from typing import Any

import pytest

from dex import __version__, cli, client, engine, install, prompt, table
from tests.conftest import LIBGOMP, Dirs, FakeEngine, fail_import


@pytest.fixture(autouse=True)
def installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every CLI counts as installed, and uv's and pipx's folders are on PATH."""
    monkeypatch.setattr(install, "which", lambda name: True)
    monkeypatch.setattr(install, "_on_path", lambda directory: True)


@pytest.fixture
def model(dirs: Dirs, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = dirs.write("model.gguf", "not a real model")
    monkeypatch.setenv("DEX_MODEL", str(path))
    return path


def answer(monkeypatch: pytest.MonkeyPatch, text: str, truncated: bool = False) -> list[str]:
    """Make the model answer ``text``; returns the prompts it was sent."""
    prompts: list[str] = []

    def fake(prompt_text: str, quiet: bool) -> tuple[str, bool]:
        prompts.append(prompt_text)
        return text, truncated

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
    """Nothing from the environment is in it, so --no-context changes nothing."""
    monkeypatch.setenv("AWS_PROFILE", "etl")
    assert cli.main(["--show-prompt", "list", "s3", "buckets"]) == 0
    out = capsys.readouterr().out
    assert out == prompt.render(prompt.user("list s3 buckets"))
    assert cli.main(["--show-prompt", "--no-context", "list", "s3", "buckets"]) == 0
    assert capsys.readouterr().out == out


@pytest.mark.parametrize("options", [[], ["--no-context"]])
def test_prints_the_command(
    dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any, options: list[str]
) -> None:
    prompts = answer(monkeypatch, "rpk topic consume NUM=5 TOPIC=orders\n")
    asked = "read the first 5 messages of the orders topic"
    assert cli.main([*options, *asked.split()]) == 0
    line = 'TOPIC=orders NUM=5 && rpk topic consume "$TOPIC" --num "$NUM"\n'
    assert capsys.readouterr() == (line, "")
    assert prompts == [prompt.render(prompt.user(asked))]


SHRUG = "dex: I've got nothing for that one, and I'd rather shrug than guess.\n"


@pytest.mark.parametrize(
    ("text", "truncated"),
    [
        ("?", False),
        ("", False),
        ("psql DBNAME=SECRET", True),
        ("nope SECRET", False),
        ("rpk nope", False),
        ("rpk topic consume TOPIC=orders SPEED=3", False),
        ("rpk topic consume TOPIC=orders\nrm -rf SECRET", False),
        ("rpk topic consume TOPIC='orders", False),
        ("rpk topic consume TOPIC='a | b' SPEED='--x'", False),
        ("PG=x && psql SECRET", False),  # dex 0.2's format, but not from a model of the user's
    ],
)
@pytest.mark.parametrize("quiet", [[], ["-q"]])
def test_no_command(
    dirs: Dirs,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    text: str,
    truncated: bool,
    quiet: list[str],
) -> None:
    """Whatever broke, dex says the same thing, shows no model text, and -q doesn't hide it."""
    monkeypatch.setattr(cli, "_offer_install", pytest.fail)
    monkeypatch.setattr(cli, "_asking", lambda: True)
    answer(monkeypatch, text, truncated)
    assert cli.main([*quiet, "read", "orders"]) == 1
    assert capsys.readouterr() == ("", SHRUG)


@pytest.mark.parametrize(
    ("text", "old"),
    [
        ("FILE=a.csv LIMIT=5 && duckdb -c \"from '$FILE' limit $LIMIT\"", True),
        ("duckdb -c 'select 1'", True),
        ("ls | wc", True),
        ("?", False),
        ("rpk topic consume TOPIC='a && b' SPEED='x --y'", False),
        ("rpk topic consume SPEED=-1", False),
    ],
)
def test_a_model_for_dex_0_2(
    model: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, text: str, old: bool
) -> None:
    answer(monkeypatch, text)
    assert cli.main(["do", "it"]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert ("dex-cli 0.2.0" in err, err == SHRUG) == (old, not old)


def test_a_value_the_request_lacks_is_a_placeholder(
    dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    answer(monkeypatch, "rpk topic consume TOPIC=payments NUM=5")
    assert cli.main(["read", "five", "messages"]) == 0
    assert capsys.readouterr() == (
        'TOPIC=\'<topic>\' NUM=5 && rpk topic consume "$TOPIC" --num "$NUM"\n',
        "dex: fill in <topic> before you run it\n",
    )


@pytest.mark.parametrize("damage", ["programs", "table", "missing"])
def test_a_damaged_table_has_its_own_error(
    dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any, damage: str
) -> None:
    if damage == "programs":
        monkeypatch.setattr(table, "PROGRAMS", str(dirs.write("programs", "junk")))
    else:
        monkeypatch.setattr(table, "TABLES", str(dirs.home))
    if damage == "table":
        (dirs.home / "rpk.json.z").write_bytes(zlib.compress(b"[1"))
    answer(monkeypatch, "rpk topic list")
    assert cli.main(["list", "topics"]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "command table can't be read" in err and "reinstall dex-cli" in err


def test_missing_cli_gets_a_hint(dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setattr(install, "which", lambda name: name != "duckdb")
    line = 'FILENAME=a.csv && duckdb "$FILENAME"'
    answer(monkeypatch, "duckdb FILENAME=a.csv")
    assert cli.main(["peek", "at", "a.csv"]) == 0
    out, err = capsys.readouterr()
    assert out == line + "\n"
    assert err == "dex: duckdb not found, install with: brew install duckdb\n"
    assert cli.main(["-q", "peek", "at", "a.csv"]) == 0
    assert capsys.readouterr().err == ""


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
    answer(monkeypatch, "duckdb readonly")
    return ran


DUCKDB = "duckdb -readonly\n"
QUESTION = "dex: duckdb isn't installed. Install it with: brew install duckdb"
QUESTION += " (Homebrew may update other packages)? [y/N] "


@pytest.mark.usefixtures("dirs")
def test_install_offer_yes_installs_then_answers(
    asking: list[str], monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr("sys.stdin", Terminal("y\n"))
    assert cli.main(["peek"]) == 0
    assert asking == ["duckdb"]
    assert capsys.readouterr() == (DUCKDB, QUESTION)  # installed, so no hint


@pytest.mark.usefixtures("dirs")
@pytest.mark.parametrize("reply", ["\n", "no\n", "", KeyboardInterrupt()])
def test_install_offer_anything_else_is_no(
    asking: list[str], monkeypatch: pytest.MonkeyPatch, capsys: Any, reply: Any
) -> None:
    monkeypatch.setattr("sys.stdin", Terminal(reply))
    assert cli.main(["peek"]) == 0
    assert asking == []
    out, err = capsys.readouterr()
    assert out == DUCKDB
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
    assert out == DUCKDB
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
    assert capsys.readouterr() == (DUCKDB, "")
    assert asking == []


def test_destructive(dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    answer(monkeypatch, "helm uninstall RELEASE_NAME=web")
    assert cli.main(["uninstall", "web"]) == 3
    out, err = capsys.readouterr()
    assert out == 'RELEASE_NAME=web && helm uninstall "$RELEASE_NAME"\n'
    assert err.startswith("dex: warning: this looks destructive (")
    assert cli.main(["-q", "uninstall", "web"]) == 3
    assert capsys.readouterr() == (out, "")


def test_the_table_warns_where_the_denylist_does_not(
    dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    from dex import safety

    monkeypatch.setattr(safety, "check", lambda *args: [])
    answer(monkeypatch, "helm uninstall RELEASE_NAME=web")
    assert cli.main(["uninstall", "web"]) == 3
    assert "looks destructive (helm uninstall)" in capsys.readouterr().err
    answer(monkeypatch, "helm list")
    assert cli.main(["show", "releases"]) == 0
    assert capsys.readouterr().err == ""


def test_the_release_smoke_request(
    dirs: Dirs, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """release.yml sends this request to the released model and accepts these lines."""
    workflow = Path(__file__).parent.parent / ".github" / "workflows" / "release.yml"
    assert '"list my S3 buckets"' in workflow.read_text()
    for text in ("aws s3 ls", "aws s3api list-buckets"):
        answer(monkeypatch, text)
        assert cli.main(["--no-context", "list my S3 buckets"]) == 0
        assert capsys.readouterr() == (text + "\n", "")


def test_control_characters_in_a_message_are_escaped(capsys: Any) -> None:
    cli._say("\x1b]0;pwned\x07")
    assert capsys.readouterr().err == "dex: \\x1b]0;pwned\\x07\n"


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
    def stop(prompt_text: str, quiet: bool) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_generate", stop)
    assert cli.main(["say", "hi"]) == 130


def test_unexpected_errors_propagate(dirs: Dirs, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(prompt_text: str, quiet: bool) -> None:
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
    assert cli._generate("P", quiet=False) == ("echo hi", False)
    assert seen["payload"] == {
        "idle": 15.0,
        "prompt": "P",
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
    assert cli._generate("P", quiet=False) == ("ls", False)
    assert made[0][:2] == (str(model), 2)
    assert fake.prompts == ["P"]


def test_generate_falls_back_when_the_dir_is_unusable(
    model: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    def unusable(model: str, threads: str) -> str:
        raise client.UnusableDirError("/tmp/dex-1 isn't a private directory owned by you")

    monkeypatch.setattr(client, "socket_path", unusable)
    monkeypatch.setattr(engine, "LlamaEngine", lambda *a: FakeEngine("ls"))
    assert cli._generate("P", quiet=False) == ("ls", False)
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


@pytest.mark.parametrize("source", ["env", "package", "split"])
def test_request_path_imports_stay_light(
    dirs: Dirs, monkeypatch: pytest.MonkeyPatch, source: str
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
        "from dex import cli, client\n"
        "used = []\n"
        "def call(path, payload, command):\n"
        # these load only after the model has answered
        "    assert not {'dex.render', 'dex.table', 'dex.parse'} & set(sys.modules)\n"
        "    used.append(command[command.index('--model') + 1])\n"
        "    return {'text': 'rpk topic consume TOPIC=x NUM=5', 'truncated': False}\n"
        "client.call = call\n"
        "assert cli.main(['--', 'read', '5', 'from', 'x']) == 0\n"
        "print(' '.join(used))\n"
        "print(' '.join(sorted(sys.modules)))\n"
    )
    out = subprocess.run(  # nosec B603
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout
    lines = out.splitlines()
    assert lines[-2] == str(expected)
    loaded = set(lines[-1].split())
    assert "dex.table" in loaded  # the builder is part of the path
    for module in slow:
        assert module not in loaded, module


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
