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

from dex import client, prompt, search, server
from dex.engine import ModelError
from tests.conftest import LIBGOMP, FakeEngine


@pytest.fixture
def short_dir() -> Iterator[Path]:
    """A directory with a short path: Unix socket paths are limited to about 104 bytes."""
    with tempfile.TemporaryDirectory(prefix="dex-t", dir="/tmp") as d:  # nosec B108
        Path(d).chmod(0o700)
        yield Path(d)


class Running:
    def __init__(self, engine: Any, path: Path, index: search.Index | None = None) -> None:
        self.path = path
        self.thread = threading.Thread(
            target=server.serve, args=(engine, path, 30.0, None, index), daemon=True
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


def test_structured_round_trip(short_dir: Path) -> None:
    """The request goes over, and the listed ids and the tools come back."""
    fake = FakeEngine("?")
    r = Running(fake, short_dir / "s.sock", INDEX)
    try:
        reply = client.call(str(r.path), {"request": "copy it", "context": ["A is b"]}, None)
        assert reply == {
            "text": "?", "truncated": False, "listed": ["a.x", "b.y"], "tools": ["a", "b"],
        }  # fmt: skip
        assert fake.prompts == [search.build(INDEX, "copy it", ["A is b"])[0]]
    finally:
        client.call(str(r.path), {"op": "stop"}, None)
        r.thread.join(5)


@pytest.mark.parametrize(
    ("index", "payload"),
    [(None, {"request": "copy it", "context": []}), (INDEX, {"prompt": "P"})],
)
def test_the_other_formats_request_is_refused(
    short_dir: Path, index: search.Index | None, payload: dict[str, object]
) -> None:
    """A new client with an old process, and the reverse: an error, and nothing generated."""
    fake = FakeEngine()
    r = Running(fake, short_dir / "s.sock", index)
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
    r = Running(fake, short_dir / "s.sock", INDEX)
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
serve(E(), Path(sys.argv[1]), 30, int(sys.argv[-1]))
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


def test_socket_path_covers_the_format_and_the_index(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """So neither format's client meets the other's process, or one with a replaced index."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(short_dir))
    monkeypatch.setattr(prompt, "INDEX", str(short_dir / "index"))
    monkeypatch.setattr(prompt, "STRUCTURED", False)
    off = client.socket_path("m", "auto")
    (short_dir / "index").write_text("a")
    assert client.socket_path("m", "auto") == off  # it plays no part with the switch off
    monkeypatch.setattr(prompt, "STRUCTURED", True)
    on = client.socket_path("m", "auto")
    (short_dir / "index").write_text("ab")
    assert len({off, on, client.socket_path("m", "auto")}) == 3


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
    monkeypatch.setattr(
        server, "serve", lambda e, p, idle, fd, index: served.append((p, idle, index))
    )
    loaded: list[bool] = []

    def load() -> search.Index:
        loaded.append(True)
        return INDEX

    monkeypatch.setattr(search, "load", load)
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
    assert served[1:] == [(sock, 30.0, INDEX)]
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


def test_update_idle(running: Running, monkeypatch: pytest.MonkeyPatch) -> None:
    from dex import cli, engine

    monkeypatch.setattr(engine, "model_path", lambda: "model")
    monkeypatch.setattr(client, "socket_path", lambda model, threads: str(running.path))
    monkeypatch.setenv("DEX_IDLE", "0.002")
    assert cli._generate("P", [], True) == ("echo hi", False, [], [])
    running.thread.join(10)
    assert not running.thread.is_alive()


@pytest.mark.parametrize("idle", [0, -1, float("nan"), True, "1"])
def test_invalid_idle(running: Running, idle: object) -> None:
    with pytest.raises(client.ServerError, match="invalid idle timeout"):
        client.call(str(running.path), {"prompt": "P", "idle": idle}, None)


def test_interrupted_start_and_retry(short_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    import time

    path = short_dir / "retry.sock"
    loaded = short_dir / "loaded"
    resume = short_dir / "resume"
    code = """
import os, sys, time
from pathlib import Path
from dex import server
def load(*args):
    with open(sys.argv[1], 'a') as f:
        print(os.getpid(), file=f)
    while not Path(sys.argv[2]).exists():
        time.sleep(.01)
    return object()
server.LlamaEngine = load
sys.exit(server.main(sys.argv[3:]))
"""
    command = [
        sys.executable,
        "-c",
        code,
        str(loaded),
        str(resume),
        *client.server_command(str(path), "fake", "1", 1)[4:],
    ]
    children: list[subprocess.Popen[bytes]] = []
    popen = subprocess.Popen

    def spawn(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        children.append(popen(*args, **kwargs))
        return children[-1]

    def interrupt(_: float) -> None:
        if loaded.exists():
            raise KeyboardInterrupt
        threading.Event().wait(0.01)

    monkeypatch.setattr(subprocess, "Popen", spawn)
    try:
        with monkeypatch.context() as m:
            m.setattr(time, "sleep", interrupt)
            with pytest.raises(KeyboardInterrupt):
                client.start(str(path), command)
        timer = threading.Timer(0.3, resume.touch)
        timer.start()
        client.start(str(path), command)
        timer.join()
        assert len(children) == 1
        assert client.call(str(path), {"op": "stop"}, None) == {"ok": True}
        for child in children:
            child.wait(3)
        assert not path.exists()
    finally:
        for child in children:
            child.kill()
            child.wait()


def test_recover_deleted_sockets(short_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    path = short_dir / "lost.sock"
    code = """
import sys, socket
from dex import server
def load(model, threads, http):
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(http)
    return sock
server.LlamaEngine = load
sys.exit(server.main(sys.argv[1:]))
"""
    command = [sys.executable, "-c", code, *client.server_command(str(path), "fake", "1", 1)[4:]]
    monkeypatch.setattr(client, "START_TIMEOUT", 3)
    with subprocess.Popen(command) as old:
        try:
            for _ in range(300):
                if path.exists():
                    break
                threading.Event().wait(0.01)
            path.unlink()
            path.with_suffix(".http.sock").unlink()
            client.start(str(path), command)
            assert old.wait(3) == 0
            assert client.call(str(path), {"op": "stop"}, None) == {"ok": True}
        finally:
            old.kill()


def test_late_server_preserves_winner(short_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    path = short_dir / "winner.sock"
    popen = subprocess.Popen
    children: list[subprocess.Popen[bytes]] = []

    def spawn(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        Running(FakeEngine("winner"), path)
        children.append(popen(*args, **kwargs))
        return children[-1]

    monkeypatch.setattr(subprocess, "Popen", spawn)
    try:
        client.start(str(path), [sys.executable, "-c", START, str(path)])
        assert children[0].returncode == 0
        assert client.call(str(path), {"prompt": "P"}, None)["text"] == "winner"
    finally:
        client.call(str(path), {"op": "stop"}, None)
