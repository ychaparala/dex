from __future__ import annotations

import errno
import fcntl
import os
import socket
import sys
import tempfile
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path, PosixPath
from types import SimpleNamespace
from typing import Any, Self

import pytest

from dex import client, prompt, search, server, templates
from dex.engine import ModelError
from dex.render import Table
from tests.conftest import LIBGOMP, FakeEngine


@pytest.fixture
def short_dir() -> Iterator[Path]:
    """A directory with a short path: Unix socket paths are limited to about 104 bytes."""
    with tempfile.TemporaryDirectory(prefix="dex-t", dir="/tmp") as d:  # nosec B108
        Path(d).chmod(0o700)
        yield Path(d)


class Running:
    def __init__(self, engine: Any, path: Path, lists: server.Lists | None = None) -> None:
        self.path = path
        self.thread = threading.Thread(
            target=server.serve, args=(engine, path, 30.0, lists), daemon=True
        )
        self.thread.start()
        for _ in range(500):
            if path.exists():
                return
            threading.Event().wait(0.01)
        raise AssertionError("server didn't start")


@pytest.fixture
def running(short_dir: Path) -> Iterator[Running]:
    r = Running(FakeEngine("echo hi"), short_dir / "s.sock")
    yield r
    if r.thread.is_alive():
        client.call(str(r.path), {"op": "stop"}, None, timeout=5)
        r.thread.join(5)


def test_round_trip(running: Running) -> None:
    reply = client.call(str(running.path), {"prompt": "P", "max_tokens": 5, "stop": ["\n"]}, None)
    assert reply == {"text": "echo hi", "truncated": False}
    assert oct(running.path.stat().st_mode & 0o777) == "0o600"


def test_liveness_check_and_bad_requests(running: Running) -> None:
    assert client._alive(str(running.path))
    with pytest.raises(client.ServerError, match="bad request"):
        client.call(str(running.path), {"max_tokens": 5}, None)
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(str(running.path))
        s.sendall(b"not json\n")
        assert b"bad request" in client.read_line(s, 1000)


INDEX = search.Index(["a.x", "b.y"], [2, 0], {"copy": {0: 1}}, {"a": {"a": 0.5}})
VAR = {"name": "V", "default": "<v>", "kind": "shell"}
TABLE: Table = {"a.x": ([VAR, VAR], "a cp"), "b.y": ([], "b ls")}
LISTS = (INDEX, TABLE)


def test_structured_round_trip(short_dir: Path) -> None:
    """The request goes over, and the listed ids and the tools come back."""
    fake = FakeEngine("?")
    r = Running(fake, short_dir / "s.sock", LISTS)
    try:
        reply = client.call(str(r.path), {"request": "copy it", "context": ["A is b"]}, None)
        assert reply == {
            "text": "?", "truncated": False, "listed": ["a.x", "b.y"], "tools": ["a", "b"],
        }  # fmt: skip
        assert fake.prompts == [search.build(*LISTS, "copy it", ["A is b"])[0]]
        assert "\na.x/2 a cp\nb.y/0 b ls\n\nA is b\n" in fake.prompts[0]
    finally:
        client.call(str(r.path), {"op": "stop"}, None)
        r.thread.join(5)


@pytest.mark.parametrize(
    ("lists", "payload"),
    [(None, {"request": "copy it", "context": []}), (LISTS, {"prompt": "P"})],
)
def test_the_other_formats_request_is_refused(
    short_dir: Path, lists: server.Lists | None, payload: dict[str, object]
) -> None:
    """A new client with an old process, and the reverse: an error, and nothing generated."""
    fake = FakeEngine()
    r = Running(fake, short_dir / "s.sock", lists)
    try:
        with pytest.raises(client.ServerError, match="bad request"):
            client.call(str(r.path), payload, None)
        assert fake.prompts == []
    finally:
        client.call(str(r.path), {"op": "stop"}, None)
        r.thread.join(5)


@pytest.mark.parametrize(
    "fields",
    [
        '"request": 1, "context": []',
        '"request": "copy it", "context": "A is b"',
        '"request": "copy it", "context": ["A is b", 1]',
        '"request": "copy it", "context": null',
        '"request": "copy it", "context": [], "max_tokens": 1e999',
    ],
)
def test_wrong_field_types_are_a_bad_request(short_dir: Path, fields: str) -> None:
    fake = FakeEngine()
    r = Running(fake, short_dir / "s.sock", LISTS)
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(5)
            s.connect(str(r.path))
            s.sendall(f"{{{fields}}}\n".encode())
            assert b"bad request" in client.read_line(s, 1000)
        assert fake.prompts == []
    finally:  # and it still serves
        assert client.call(str(r.path), {"op": "stop"}, None) == {"ok": True}
        r.thread.join(5)


def test_stop_removes_the_socket(running: Running) -> None:
    assert client.call(str(running.path), {"op": "stop"}, None) == {"ok": True}
    running.thread.join(5)
    assert not running.path.exists()
    with pytest.raises(client.ServerError, match="isn't running"):
        client.call(str(running.path), {"op": "stop"}, None)


def test_model_errors_are_replies(short_dir: Path) -> None:
    class Broken:
        def complete(self, prompt: str, max_tokens: int, stop: Sequence[str]) -> tuple[str, bool]:
            raise ModelError("decode failed")

    r = Running(Broken(), short_dir / "b.sock")
    with pytest.raises(client.ServerError, match="decode failed"):
        client.call(str(r.path), {"prompt": "P"}, None)
    client.call(str(r.path), {"op": "stop"}, None)
    r.thread.join(5)


def test_idle_timeout(short_dir: Path) -> None:
    path = short_dir / "i.sock"
    server.serve(FakeEngine(), path, 0.05)  # returns after 50 ms without a request
    assert not path.exists()


@pytest.mark.parametrize("supersede", [False, True])
def test_cleanup_removes_only_its_socket(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch, supersede: bool
) -> None:
    path = short_dir / "n.sock"
    lock_path = short_dir / "n.lock"
    replacement = short_dir / "replacement.sock"

    def assert_locked() -> None:
        with lock_path.open("r+b") as lock, pytest.raises(BlockingIOError):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    class CheckedPath(PosixPath):
        def replace(self, target: str | os.PathLike[str]) -> Self:
            assert_locked()
            published = super().replace(target)
            if supersede:
                replacement.replace(path)
            return published

        def lstat(self) -> os.stat_result:
            if self == path:
                assert_locked()
            return super().lstat()

        def unlink(self, missing_ok: bool = False) -> None:
            if self == path:
                assert_locked()
            super().unlink(missing_ok)

    class Listener(socket.socket):
        def accept(self) -> tuple[socket.socket, Any]:
            assert self.fileno() >= 0
            with lock_path.open("r+b") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            raise TimeoutError

    listener = Listener(socket.AF_UNIX)
    monkeypatch.setattr(
        server,
        "socket",
        SimpleNamespace(
            socket=lambda *_: listener, AF_UNIX=socket.AF_UNIX, SOCK_STREAM=socket.SOCK_STREAM
        ),
    )
    with socket.socket(socket.AF_UNIX) as newer:
        newer.bind(str(replacement))
        identity = replacement.stat().st_ino
        server.serve(FakeEngine(), CheckedPath(path), 0.0)
        if supersede:
            assert path.stat().st_ino == identity
        else:
            assert not path.exists()
    assert listener.fileno() == -1


@pytest.mark.parametrize("operation", ["bind", "chmod", "listen", "lstat", "replace"])
def test_publish_failure_closes_and_unlinks(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    path = short_dir / "f.sock"
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    failure = OSError("publish failed")

    def fail(*args: object) -> None:
        raise failure

    class Listener(socket.socket):
        pass

    class FailingPath(PosixPath):
        pass

    with Listener(socket.AF_UNIX) as listener:
        monkeypatch.setattr(
            server,
            "socket",
            SimpleNamespace(
                socket=lambda *_: listener, AF_UNIX=socket.AF_UNIX, SOCK_STREAM=socket.SOCK_STREAM
            ),
        )
        if operation in {"bind", "listen"}:
            monkeypatch.setattr(listener, operation, fail)
        else:
            monkeypatch.setattr(FailingPath, operation, fail)
        with pytest.raises(OSError) as caught:
            server.serve(FakeEngine(), FailingPath(path), 0)
        assert listener.fileno() == -1
    assert caught.value is failure
    assert not tmp.exists()
    assert not path.exists()


def test_temporary_socket_limit_counts_bytes(short_dir: Path) -> None:
    room = client._SUN_PATH - len(os.fsencode(short_dir)) - 1
    path = short_dir / ("é" * (room // 2) + ".sock")
    with pytest.raises(client.ServerError, match="temporary Unix socket path exceeds"):
        server.serve(FakeEngine(), path, 0)


START = """
import sys
from pathlib import Path
from dex.server import serve
class E:
    def complete(self, prompt, max_tokens, stop):
        return "started", False
serve(E(), Path(sys.argv[1]), 30)
"""


def test_start_on_demand(short_dir: Path) -> None:
    path = short_dir / "w.sock"
    command = [sys.executable, "-c", START, str(path)]
    try:
        assert client.call(str(path), {"prompt": "P"}, command)["text"] == "started"
        client.start(str(path), command)  # already running: nothing to do
    finally:
        client.call(str(path), {"op": "stop"}, None)


def test_call_reports_lock_open_failure(short_dir: Path) -> None:
    path = short_dir / "missing" / "w.sock"
    lockpath = path.with_suffix(".start.lock")
    with pytest.raises(client.ServerError) as caught:
        client.call(str(path), {"prompt": "P"}, ["unused"])
    assert str(caught.value) == f"can't lock {lockpath}: {os.strerror(errno.ENOENT)}"


def test_start_preserves_socket_with_full_backlog(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = short_dir / "busy.sock"

    def busy(path: str, timeout: float) -> socket.socket:
        raise BlockingIOError(errno.EAGAIN, os.strerror(errno.EAGAIN))

    monkeypatch.setattr(client, "_connect", busy)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        listener.listen()
        client.start(str(path), [])
        assert path.is_socket()


def test_start_reports_a_crash(short_dir: Path) -> None:
    path = short_dir / "c.sock"
    command = [sys.executable, "-c", "import sys; print('no model here'); sys.exit(1)"]
    with pytest.raises(client.ServerError, match="exited \\(no model here"):
        client.call(str(path), {"prompt": "P"}, command)


def test_start_reports_missing_libgomp_whole(short_dir: Path) -> None:
    os_release = short_dir / "os-release"
    os_release.write_text("ID=debian\n")
    finder = (
        "class Fail:\n"
        "    def find_spec(self, name, path, target=None):\n"
        f"        if name == 'xllamacpp': raise ImportError({LIBGOMP!r})\n"
    )
    code = (
        "import os, sys\n"
        "from dex import engine, server\n"
        f"{finder}"
        "sys.meta_path.insert(0, Fail())\n"
        "sys.platform, os.geteuid = 'linux', lambda: 1000\n"
        f"engine.OS_RELEASE = ({str(os_release)!r},)\n"
        "print('starting', flush=True)\n"
        "sys.exit(server.main(sys.argv[1:]))\n"
    )
    path = short_dir / "g.sock"
    args = ["--socket", str(path), "--model", "/m.gguf", "--threads", "1", "--idle", "1"]
    with pytest.raises(client.ServerError) as e:
        client.start(str(path), [sys.executable, "-c", code, *args])
    hint = (
        "missing system library libgomp.so.1. "
        "Run 'sudo apt-get install libgomp1' where dex runs, then retry."
    )
    assert str(e.value) == (
        f"the model process exited (starting / dex server: {hint}; log: {short_dir / 'g.log'})"
    )


def test_start_times_out(short_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import signal
    import subprocess

    ready = short_dir / "ready"
    code = (
        "import signal, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "open(sys.argv[1], 'w').close()\n"
        "time.sleep(60)\n"
    )
    with subprocess.Popen([sys.executable, "-c", code, str(ready)]) as child:
        try:
            for _ in range(1000):
                if ready.exists():
                    break
                threading.Event().wait(0.01)
            assert ready.exists()
            monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: child)
            monkeypatch.setattr(client, "START_TIMEOUT", 0)
            with pytest.raises(client.ServerError, match="didn't start"):
                client.start(str(short_dir / "t.sock"), ["unused"])
            assert child.returncode == -signal.SIGKILL
        finally:
            child.kill()


def test_stale_socket_is_replaced(short_dir: Path) -> None:
    path = short_dir / "s.sock"
    stale = socket.socket(socket.AF_UNIX)
    stale.bind(str(path))  # bound but not listening: connections are refused
    stale.close()
    command = [sys.executable, "-c", START, str(path)]
    try:
        assert client.call(str(path), {"prompt": "P"}, command)["text"] == "started"
    finally:
        client.call(str(path), {"op": "stop"}, None)


def test_stale_removal_preserves_a_socket_published_after_the_probe(short_dir: Path) -> None:
    path = short_dir / "s.sock"
    replacement = short_dir / "r.sock"
    with socket.socket(socket.AF_UNIX) as stale, socket.socket(socket.AF_UNIX) as newer:
        stale.bind(str(path))
        checked = path.lstat()
        newer.bind(str(replacement))
        replacement.replace(path)
        client._remove_stale(str(path), checked)
        assert path.is_socket()


def test_stale_removal_preserves_same_inode_with_new_ctime(short_dir: Path) -> None:
    path = short_dir / "s.sock"
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        current = path.lstat()
        # Model the pre-probe snapshot without depending on filesystem clock resolution.
        checked = os.stat_result(current, {"st_ctime_ns": current.st_ctime_ns - 1})
        client._remove_stale(str(path), checked)
        assert path.is_socket()


def test_refuses_a_file_in_the_way(short_dir: Path) -> None:
    path = short_dir / "f.sock"
    path.write_text("not a socket")
    with pytest.raises(client.ServerError, match="isn't a socket of yours"):
        client._remove_stale(str(path), path.lstat())


def test_closed_without_a_reply_is_retried_once(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def reset(path: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        calls.append(1)
        raise ConnectionResetError

    monkeypatch.setattr(client, "_exchange", reset)
    with pytest.raises(client.ServerError, match="closed the connection"):
        client.call(str(short_dir / "x.sock"), {}, None)
    assert len(calls) == 2


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (TimeoutError(), "no answer"),
        (PermissionError("denied"), "can't talk"),
        (ValueError("bad json"), "can't talk"),
    ],
)
def test_call_errors(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch, error: Exception, message: str
) -> None:
    def fail(path: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        raise error

    monkeypatch.setattr(client, "_exchange", fail)
    with pytest.raises(client.ServerError, match=message):
        client.call(str(short_dir / "x.sock"), {}, None)


def test_busy_is_retried_until_the_deadline(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def busy(path: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        raise BlockingIOError

    monkeypatch.setattr(client, "_exchange", busy)
    with pytest.raises(client.ServerError, match="busy"):
        client.call(str(short_dir / "x.sock"), {}, None, timeout=0.1)


def test_read_line_limit() -> None:
    a, b = socket.socketpair()
    with a, b:
        a.sendall(b"x" * 100)
        a.shutdown(socket.SHUT_WR)
        with pytest.raises(client.ServerError, match="too long"):
            client.read_line(b, 10)


def test_same_user() -> None:
    a, b = socket.socketpair()
    with a, b:
        assert client.same_user(a)
    with socket.socket(socket.AF_INET) as s:
        assert not client.same_user(s)


def test_private_dir(short_dir: Path) -> None:
    made = client._private_dir(str(short_dir / "new"))
    assert oct(Path(made).stat().st_mode & 0o777) == "0o700"
    (short_dir / "open").mkdir(mode=0o755)
    (short_dir / "open").chmod(0o755)
    (short_dir / "link").symlink_to(made)
    (short_dir / "file").write_text("")
    for name in ("open", "link", "file"):
        with pytest.raises(client.UnusableDirError):
            client._private_dir(str(short_dir / name))
    with pytest.raises(client.UnusableDirError, match="can't create"):
        client._private_dir(str(short_dir / "file" / "below"))


def test_runtime_dir(short_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(short_dir))
    assert client.runtime_dir() == str(short_dir / "dex")
    picked: list[str] = []

    def record(path: str) -> str:
        picked.append(path)
        return path

    monkeypatch.setattr(client, "_private_dir", record)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/" + "x" * 120)  # too long for a socket path
    client.runtime_dir()
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("TMPDIR", str(short_dir))
    client.runtime_dir()
    assert picked == [f"/tmp/dex-{os.geteuid()}", str(short_dir / "dex")]  # nosec B108


def test_socket_path(short_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(short_dir))
    model = str(short_dir / "m.gguf")
    Path(model).write_text("a")
    one = client.socket_path(model, "auto")
    assert one == client.socket_path(model, "auto")
    assert one != client.socket_path(model, "4")
    os.utime(model, ns=(1, 1))
    two = client.socket_path(model, "auto")
    assert one != two
    # a reinstalled model of the same size and mtime (reproducible wheels) is a new inode
    Path(model + ".new").write_text("b")  # while the old file exists, so a new inode
    os.utime(model + ".new", ns=(1, 1))
    Path(model + ".new").rename(model)
    assert two != client.socket_path(model, "auto")
    assert client.socket_path(str(short_dir / "missing"), "auto").endswith(".sock")


def test_socket_path_covers_the_format_the_index_and_the_table(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """So neither format's client meets the other's process, or one with a replaced file."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(short_dir))
    monkeypatch.setattr(prompt, "INDEX", str(short_dir / "index"))
    monkeypatch.setattr(templates, "TABLE", str(short_dir / "table"))
    monkeypatch.setattr(prompt, "STRUCTURED", False)
    off = client.socket_path("m", "auto")
    (short_dir / "index").write_text("a")
    assert client.socket_path("m", "auto") == off  # it plays no part with the switch off
    monkeypatch.setattr(prompt, "STRUCTURED", True)
    on = client.socket_path("m", "auto")
    (short_dir / "index").write_text("ab")
    new_index = client.socket_path("m", "auto")
    (short_dir / "table").write_text("a")
    assert len({off, on, new_index, client.socket_path("m", "auto")}) == 4


def test_socket_path_covers_every_part(short_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(short_dir))
    for k in (1, 2):
        (short_dir / f"dex-1.0-0000{k}-of-00002.gguf").write_text("a")
    first = str(short_dir / "dex-1.0-00001-of-00002.gguf")
    one = client.socket_path(first, "auto")
    # part 2 replaced in place by a reinstall: same size and mtime, new inode
    last = short_dir / "dex-1.0-00002-of-00002.gguf"
    st = last.stat()
    Path(f"{last}.new").write_text("b")
    os.utime(f"{last}.new", ns=(st.st_atime_ns, st.st_mtime_ns))
    Path(f"{last}.new").rename(last)
    assert one != client.socket_path(first, "auto")


def test_server_command() -> None:
    cmd = client.server_command("/r/s.sock", "/m.gguf", "auto", 15.0)
    assert cmd == [
        sys.executable, "-P", "-m", "dex.server", "--socket", "/r/s.sock", "--model", "/m.gguf",
        "--threads", "auto", "--idle", "15.0",
    ]  # fmt: skip


def test_log_tail(short_dir: Path) -> None:
    log = short_dir / "x.log"
    assert client._log_tail(str(log)) == ""
    log.write_text("a\nb\nc\nd\n")
    assert client._log_tail(str(log)) == "b / c / d"


def test_server_main(short_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[tuple[str, int, str]] = []
    served: list[tuple[Path, float, object]] = []

    def make(path: str, threads: int, http_socket: str) -> FakeEngine:
        assert not Path(http_socket).exists()
        made.append((path, threads, http_socket))
        return FakeEngine()

    monkeypatch.setattr(server, "LlamaEngine", make)
    monkeypatch.setattr(server, "serve", lambda e, p, idle, lists: served.append((p, idle, lists)))
    loaded: list[bool] = []

    def load() -> search.Index:
        loaded.append(True)
        return INDEX

    monkeypatch.setattr(search, "load", load)
    monkeypatch.setattr(templates, "load", lambda: (TABLE, frozenset()))
    monkeypatch.setattr(prompt, "STRUCTURED", False)
    sock = short_dir / "m.sock"
    with socket.socket(socket.AF_UNIX) as stale:
        stale.bind(str(sock.with_suffix(".http.sock")))
    args = ["--socket", str(sock), "--model", "/m.gguf", "--threads", "3", "--idle", "0.5"]
    assert server.main(args) == 0
    assert made == [("/m.gguf", 3, str(short_dir / "m.http.sock"))]
    assert served == [(sock, 30.0, None)]
    assert not loaded  # the written-out format never reads the index
    monkeypatch.setattr(prompt, "STRUCTURED", True)
    assert server.main(args) == 0
    assert served[1:] == [(sock, 30.0, LISTS)]
    assert loaded == [True]


def test_server_main_rejects_long_socket_before_loading_model(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unexpected_engine(*args: object) -> FakeEngine:
        pytest.fail("model loaded before validating the socket path")

    monkeypatch.setattr(server, "LlamaEngine", unexpected_engine)
    room = client._SUN_PATH - len(os.fsencode(short_dir)) - 1
    sock = short_dir / ("x" * (room - len(".sock")) + ".sock")
    args = ["--socket", str(sock), "--model", "/m.gguf", "--threads", "3", "--idle", "0.5"]
    assert server.main(args) == 1
    assert "temporary Unix socket path exceeds" in capsys.readouterr().err


def test_server_main_model_error(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(path: str, threads: int, http_socket: str) -> FakeEngine:
        raise ModelError("couldn't load /m.gguf")

    monkeypatch.setattr(server, "LlamaEngine", broken)
    args = ["--socket", str(short_dir / "e.sock"), "--model", "/m.gguf"]
    assert server.main([*args, "--threads", "auto", "--idle", "1"]) == 1
    assert "couldn't load" in capsys.readouterr().err


def _tcp_listeners(pid: int) -> set[str]:
    """Return the inodes of the listening TCP sockets that ``pid`` holds (Linux /proc)."""
    listening: set[str] = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            rows = Path(table).read_text().splitlines()[1:]
        except OSError:
            continue
        listening.update(r.split()[9] for r in rows if r.split()[3] == "0A")  # 0A: LISTEN
    held: set[str] = set()
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            target = str(fd.readlink())
        except OSError:  # closed meanwhile
            continue
        if target.startswith("socket:["):
            held.add(target[len("socket:[") : -1])
    return held & listening


linux_only = pytest.mark.skipif(not Path("/proc/net/tcp").exists(), reason="needs Linux /proc")


@linux_only
def test_tcp_listener_check_sees_a_listener() -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        assert not _tcp_listeners(os.getpid()) & {str(os.fstat(s.fileno()).st_ino)}
        s.listen()
        assert str(os.fstat(s.fileno()).st_ino) in _tcp_listeners(os.getpid())


@linux_only
@pytest.mark.skipif(
    not Path(os.environ.get("DEX_TEST_GGUF") or "/nonexistent").is_file(),
    reason="set DEX_TEST_GGUF to a small real GGUF to run",
)
def test_warm_process_listens_on_no_tcp_port(short_dir: Path) -> None:
    """xllamacpp's HTTP listener goes to a Unix socket: the process holds no TCP listener."""
    import subprocess

    sock = short_dir / "m.sock"
    path = str(sock)
    command = client.server_command(path, os.environ["DEX_TEST_GGUF"], "1", 1.0)
    proc = subprocess.Popen(command, stderr=subprocess.PIPE)  # nosec B603
    try:
        for _ in range(1200):
            if sock.exists() or proc.poll() is not None:
                break
            threading.Event().wait(0.1)
        if not sock.exists():
            proc.kill()  # read stderr only from a dead child: a live one never closes it
            pytest.fail(proc.communicate()[1].decode(errors="replace"))
        assert _tcp_listeners(proc.pid) == set()
        assert client.call(path, {"op": "stop"}, None, timeout=10) is not None
        proc.wait(10)
    finally:
        proc.kill()
        proc.wait()


def test_server_ignores_cwd(short_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    monkeypatch.chdir(short_dir)
    monkeypatch.delenv("PYTHONSAFEPATH", raising=False)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    Path("dex").mkdir()
    for name in ("dex/__init__.py", "argparse.py"):
        Path(name).write_text("raise RuntimeError('imported from cwd')")
    command = client.server_command("s.sock", "m.gguf", "auto", 1)
    result = subprocess.run([*command, "--help"], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "--socket" in result.stdout


@pytest.mark.parametrize("structured", [False, True])
def test_update_idle(short_dir: Path, monkeypatch: pytest.MonkeyPatch, structured: bool) -> None:
    from dex import cli, engine

    monkeypatch.setattr(prompt, "STRUCTURED", structured)
    running = Running(FakeEngine("echo hi"), short_dir / "s.sock", LISTS if structured else None)
    monkeypatch.setattr(engine, "model_path", lambda: "model")
    monkeypatch.setattr(client, "socket_path", lambda model, threads: str(running.path))
    monkeypatch.setenv("DEX_IDLE", "0.002")
    listed, tools = (["a.x", "b.y"], ["a", "b"]) if structured else ([], [])
    assert cli._generate("copy it", [], True) == ("echo hi", False, listed, tools)
    running.thread.join(10)
    assert not running.thread.is_alive()


@pytest.mark.parametrize("idle", [0, -1, float("nan"), True, "1"])
def test_invalid_idle(running: Running, idle: object) -> None:
    with pytest.raises(client.ServerError, match="invalid idle timeout"):
        client.call(str(running.path), {"prompt": "P", "idle": idle}, None)


# The real server around a fake engine. While the model file is missing, the load is stuck
# the way a load inside C code is: SIGTERM does nothing.
FAKE_SERVER = """
import os, signal, socket, sys, time
from dex import server
class Engine:
    def __init__(self, model, threads, http):
        self.http = socket.socket(socket.AF_UNIX)
        self.http.bind(http)
        if not os.path.exists(model):
            handler = signal.signal(signal.SIGTERM, signal.SIG_IGN)
            open(model + '.loading', 'w').close()
            while not os.path.exists(model):
                time.sleep(.01)
            signal.signal(signal.SIGTERM, handler)
    def complete(self, prompt, max_tokens, stop):
        return str(os.getpid()), False
server.LlamaEngine = Engine
sys.exit(server.main())
"""


def _fake_server(path: Path, model: str = "/dev/null") -> list[str]:
    return [sys.executable, "-c", FAKE_SERVER, *client.server_command(str(path), model, "1", 1)[4:]]


@pytest.fixture
def children(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Any]]:
    """Every process started through subprocess.Popen; killed after the test."""
    import subprocess

    started: list[Any] = []

    class Recorded(subprocess.Popen):  # type: ignore[type-arg]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            started.append(self)

    monkeypatch.setattr(subprocess, "Popen", Recorded)
    yield started
    for child in started:
        child.kill()
        child.wait()


def _interrupt_when(
    monkeypatch: pytest.MonkeyPatch, ready: Path, error: type[BaseException]
) -> None:
    """Raise ``error`` in the client's wait loop once ``ready`` exists."""
    import time

    def sleep(seconds: float) -> None:
        if ready.exists():
            raise error
        time.sleep(seconds)

    fake = SimpleNamespace(monotonic=time.monotonic, sleep=sleep)
    monkeypatch.setattr(client, "time", fake)


@pytest.mark.parametrize("error", [KeyboardInterrupt, SystemExit])
def test_interrupted_start_leaves_no_child(
    short_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    children: list[Any],
    error: type[BaseException],
) -> None:
    model = short_dir / "m.gguf"
    path = short_dir / "s.sock"
    _interrupt_when(monkeypatch, short_dir / "m.gguf.loading", error)
    with pytest.raises(error):
        client.start(str(path), _fake_server(path, str(model)))
    assert [c.returncode is not None for c in children] == [True]


def test_interrupt_while_spawning_leaves_no_child(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch, children: list[Any]
) -> None:
    import signal
    import subprocess

    popen = subprocess.Popen

    def spawn(*args: Any, **kwargs: Any) -> Any:
        child = popen(*args, **kwargs)
        os.kill(os.getpid(), signal.SIGINT)
        return child

    monkeypatch.setattr(subprocess, "Popen", spawn)
    path = short_dir / "s.sock"
    with pytest.raises(KeyboardInterrupt):
        client.start(str(path), _fake_server(path, str(short_dir / "m.gguf")))
    assert [c.returncode is not None for c in children] == [True]
    assert signal.SIGINT not in signal.pthread_sigmask(signal.SIG_BLOCK, [])


def test_second_interrupt_leaves_no_child(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch, children: list[Any]
) -> None:
    import subprocess

    wait = subprocess.Popen.wait

    def interrupted(self: Any, timeout: float | None = None) -> int:
        if timeout is not None:
            raise KeyboardInterrupt
        return wait(self)

    monkeypatch.setattr(subprocess.Popen, "wait", interrupted)
    _interrupt_when(monkeypatch, short_dir / "m.gguf.loading", KeyboardInterrupt)
    path = short_dir / "s.sock"
    with pytest.raises(KeyboardInterrupt):
        client.start(str(path), _fake_server(path, str(short_dir / "m.gguf")))
    assert [c.returncode is not None for c in children] == [True]


def test_interrupted_start_and_retry(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch, children: list[Any]
) -> None:
    model = short_dir / "m.gguf"
    path = short_dir / "s.sock"
    command = _fake_server(path, str(model))
    with monkeypatch.context() as m:
        _interrupt_when(m, short_dir / "m.gguf.loading", KeyboardInterrupt)
        with pytest.raises(KeyboardInterrupt):
            client.start(str(path), command)
    with (short_dir / "s.start.lock").open("r+b") as lock:  # a held lock would hang the retry
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    assert children[0].returncode is not None
    model.touch()
    assert client.call(str(path), {"prompt": "P"}, command)["text"] == str(children[1].pid)
    assert client.call(str(path), {"op": "stop"}, None) == {"ok": True}
    assert children[1].wait(10) == 0
    assert not path.exists()


@pytest.mark.parametrize("closed", ["<&-", "2>&-"])
def test_cold_start_with_a_closed_descriptor(short_dir: Path, closed: str) -> None:
    import subprocess

    path = short_dir / "s.sock"
    code = (
        "import sys\n"
        "from dex import client\n"
        "print(client.call(sys.argv[1], {'prompt': 'P'}, sys.argv[2:])['text'])\n"
    )
    shell = ["sh", "-c", f'exec "$@" {closed}', "sh"]
    try:
        result = subprocess.run(
            [*shell, sys.executable, "-c", code, str(path), *_fake_server(path)],
            stdout=subprocess.PIPE,
            text=True,
        )
        assert result.returncode == 0
        assert result.stdout.strip().isdigit()
    finally:
        if path.exists():
            client.call(str(path), {"op": "stop"}, None)


def test_recover_deleted_socket(short_dir: Path, children: list[Any]) -> None:
    path = short_dir / "s.sock"
    command = _fake_server(path)
    client.start(str(path), command)
    path.unlink()  # .http.sock stays, and the new server can't bind over it
    client.start(str(path), command)
    old, new = children
    old.terminate()
    assert old.wait(10) == 0
    assert client.call(str(path), {"prompt": "P"}, None)["text"] == str(new.pid)
    assert client.call(str(path), {"op": "stop"}, None) == {"ok": True}
    assert new.wait(10) == 0


def test_late_server_preserves_winner(short_dir: Path, children: list[Any]) -> None:
    import subprocess

    path = short_dir / "s.sock"
    Running(FakeEngine("winner"), path)
    try:
        late = subprocess.Popen(_fake_server(path))
        assert late.wait(10) == 0
        assert client.call(str(path), {"prompt": "P"}, None)["text"] == "winner"
    finally:
        client.call(str(path), {"op": "stop"}, None)


def test_start_accepts_a_late_servers_exit(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another server publishes between the liveness check and our child's exit."""
    import subprocess

    path = short_dir / "s.sock"

    class Late:
        def poll(self) -> int:
            Running(FakeEngine("winner"), path)
            return 0

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: Late())
    client.start(str(path), ["unused"])
    assert client.call(str(path), {"op": "stop"}, None) == {"ok": True}
