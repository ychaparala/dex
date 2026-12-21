"""The warm process: keeps the model and the search index loaded and generates on request.

Started by :mod:`dex.client` as ``python -P -m dex.server``. It binds its Unix socket
only once the model has loaded, so a socket that answers is a process that is ready.
It does nothing but list templates and generate: context, parsing and safety checks run in the dex
command, which sees the user's own shell.

Protocol: one JSON line each way per connection. A request is
``{"prompt": str, "max_tokens": int, "stop": [str], "idle": minutes}`` or ``{"op": "stop"}``; the
reply is ``{"text": str, "truncated": bool}``, ``{"ok": true}`` or ``{"error": str}``.
With the structured format a request has ``{"request": str, "context": [str]}`` in place of
``"prompt"``, and the reply adds the ids the prompt listed and the tools to name if there is no
command: ``{"listed": [str], "tools": [str]}``. A process refuses the other format's requests.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import select
import signal
import socket
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dex import prompt, search
from dex.cli import MAX_IDLE_MINUTES
from dex.client import _SUN_PATH, ServerError, _alive, _socket_lock, read_line, same_user
from dex.engine import LlamaEngine, ModelError, default_threads

if TYPE_CHECKING:
    from dex.engine import Engine

MAX_REQUEST_BYTES = 1 << 20
READ_TIMEOUT = 10.0


def _handle(
    engine: Engine, conn: socket.socket, listener: socket.socket, index: search.Index | None
) -> bool:
    """Answer one connection. Returns False when asked to stop."""
    conn.settimeout(READ_TIMEOUT)
    if not same_user(conn):
        return True
    try:
        line = read_line(conn, MAX_REQUEST_BYTES)
    except (OSError, ServerError):
        return True
    if not line:  # a liveness check: connect and close
        return True
    reply: dict[str, Any]
    keep_going = True
    try:
        request = json.loads(line)
        if request.get("op") == "stop":
            reply, keep_going = {"ok": True}, False
        else:
            if "idle" in request:
                idle = request["idle"]
                if type(idle) not in (int, float) or not 0 < idle <= MAX_IDLE_MINUTES:
                    raise ValueError("invalid idle timeout")
                listener.settimeout(idle * 60)
            extra: dict[str, Any] = {}
            if index is None:
                prompt_text = str(request["prompt"])
            else:
                asked, lines = request["request"], request["context"]
                if not isinstance(lines, list) or not all(
                    isinstance(x, str) for x in (asked, *lines)
                ):
                    raise TypeError("request isn't a string or context isn't a list of strings")
                prompt_text, listed, tools = search.build(index, asked, lines)
                extra = {"listed": listed, "tools": tools}
            text, truncated = engine.complete(
                prompt_text,
                int(request.get("max_tokens", 200)),
                [str(s) for s in request.get("stop", [])],
            )
            reply = {"text": text, "truncated": truncated, **extra}
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError) as e:
        reply = {"error": f"bad request: {e}"}
    except ModelError as e:
        reply = {"error": str(e)}
    with contextlib.suppress(OSError):  # the client went away
        conn.sendall(json.dumps(reply).encode() + b"\n")
    return keep_going


def _temporary_socket_path(path: Path) -> Path:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    if len(os.fsencode(tmp)) > _SUN_PATH:
        raise ServerError(f"temporary Unix socket path exceeds {_SUN_PATH} bytes: {tmp}")
    return tmp


def serve(
    engine: Engine,
    path: Path,
    idle_seconds: float,
    start_fd: int | None = None,
    index: search.Index | None = None,
) -> None:
    """Serve requests on ``path`` until idle for ``idle_seconds``, a stop request or SIGTERM.

    The socket is bound under a temporary name and published by renaming it
    under the sibling ``.lock``. Cleanup takes the same lock and removes the
    path only if it still names this listener's socket. With an ``index``, requests
    are in the structured format.
    """
    tmp = _temporary_socket_path(path)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        try:
            tmp.unlink(missing_ok=True)
            old_umask = os.umask(0o177)
            try:
                sock.bind(str(tmp))
            finally:
                os.umask(old_umask)
            tmp.chmod(0o600)
            sock.listen(16)
            sock.settimeout(idle_seconds if idle_seconds > 0 else None)
            bound = tmp.lstat()
            lock = _socket_lock(str(path))
            try:
                if _alive(str(path)):
                    tmp.unlink()
                    return
                tmp.replace(path)
                if start_fd is not None:
                    os.write(start_fd, f"{os.getpid()}\n".encode())
                    os.close(start_fd)
            finally:
                os.close(lock)
        except BaseException:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
            raise
        try:
            while True:
                # Release an unreachable model even when the idle timeout is long.
                idle = sock.gettimeout()
                if idle and idle > 1:
                    deadline = time.monotonic() + idle
                    remaining = idle
                    while not select.select([sock], [], [], min(remaining, 1))[0]:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            return
                        try:
                            if not os.path.samestat(path.lstat(), bound):
                                return
                        except FileNotFoundError:
                            return
                try:
                    conn, _ = sock.accept()
                except TimeoutError:
                    break
                with conn:
                    if not _handle(engine, conn, sock, index):
                        break
        finally:
            # Keep the socket open through the check so Linux keeps its inode pinned.
            with contextlib.suppress(OSError, ServerError):
                lock = _socket_lock(str(path))
                try:
                    st = path.lstat()
                    if (st.st_ino, st.st_dev) == (bound.st_ino, bound.st_dev):
                        path.unlink()
                finally:
                    os.close(lock)


def main(argv: list[str] | None = None) -> int:
    """Load the model and serve. Run by the dex command, not by people."""
    ap = argparse.ArgumentParser(prog="python -m dex.server")
    ap.add_argument("--socket", required=True, type=Path)
    ap.add_argument("--model", required=True, type=Path)
    ap.add_argument("--threads", required=True, help="a number, or auto")
    ap.add_argument("--idle", type=float, required=True, help="minutes")
    ap.add_argument("--start-fd", type=int)
    args = ap.parse_args(argv)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    http_socket = args.socket.with_suffix(".http.sock")
    try:
        _temporary_socket_path(args.socket)
        threads = int(args.threads) if args.threads.isdigit() else 0
        threads = threads or default_threads()
        index = search.load() if prompt.STRUCTURED else None
        # xllamacpp binds this listener, but completions run in-process.
        http_socket.unlink(missing_ok=True)
        try:
            engine = LlamaEngine(str(args.model), max(threads, 1), str(http_socket))
            serve(engine, args.socket, args.idle * 60, args.start_fd, index)
        finally:
            http_socket.unlink(missing_ok=True)
    except (ModelError, ServerError, search.SearchError, OSError) as e:
        print(f"dex server: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
