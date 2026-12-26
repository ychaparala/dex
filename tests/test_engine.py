from __future__ import annotations

import os
import sys
import types
from importlib.machinery import ModuleSpec
from pathlib import Path
from typing import Any

import pytest

from dex import engine
from tests.conftest import LIBGOMP, Dirs, fail_import


def test_model_from_env(dirs: Dirs, monkeypatch: pytest.MonkeyPatch) -> None:
    model = dirs.write("m.gguf", "x")
    monkeypatch.setenv("DEX_MODEL", str(model))
    assert engine.model_path() == str(model)
    monkeypatch.setenv("DEX_MODEL", str(dirs.home / "missing.gguf"))
    with pytest.raises(engine.ModelError, match="isn't a file"):
        engine.model_path()


def _package(dirs: Dirs, name: str, gguf: bool = True, init: bool = True) -> Path:
    """Make a ``dex_model`` package under ``home/name``; returns its directory."""
    package = dirs.home / name / "dex_model"
    package.mkdir(parents=True)
    if init:
        (package / "__init__.py").write_text("")
    if gguf:
        (package / "dex.gguf").write_text("x")
    return package


def _spec(location: Path) -> ModuleSpec:
    spec = ModuleSpec("dex_model", None, is_package=True)
    spec.submodule_search_locations = [str(location)]
    return spec


def _finder(location: Path) -> Any:
    """A meta path finder, like a PEP 660 editable install's, finding dex_model at ``location``."""

    class Finder:
        @staticmethod
        def find_spec(name: str, path: Any, target: Any) -> ModuleSpec | None:
            return _spec(location) if name == "dex_model" else None

    return Finder()


@pytest.mark.parametrize("init", [True, False], ids=["package", "namespace package"])
def test_model_from_package(
    dirs: Dirs, no_model_package: None, monkeypatch: pytest.MonkeyPatch, init: bool
) -> None:
    package = _package(dirs, "site", init=init)
    monkeypatch.setattr(sys, "path", [str(package.parent)])
    assert engine.model_path() == str(package / "dex.gguf")


def test_model_package_missing(dirs: Dirs, no_model_package: None) -> None:
    with pytest.raises(engine.ModelError, match="no model is installed"):
        engine.model_path()


def test_model_package_without_gguf(
    dirs: Dirs, no_model_package: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = _package(dirs, "site", gguf=False)
    monkeypatch.setattr(sys, "path", [str(package.parent)])
    with pytest.raises(engine.ModelError, match="no model is installed"):
        engine.model_path()


def test_model_from_meta_path_finder(
    dirs: Dirs, no_model_package: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = _package(dirs, "editable")
    # a finder without find_spec is skipped, as importlib skips it
    monkeypatch.setattr(sys, "meta_path", [object(), *sys.meta_path, _finder(package)])
    assert engine.model_path() == str(package / "dex.gguf")


def test_model_first_finder_wins(
    dirs: Dirs, no_model_package: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = _package(dirs, "editable", gguf=False)
    full = _package(dirs, "site")
    monkeypatch.setattr(sys, "path", [str(full.parent)])
    monkeypatch.setattr(sys, "meta_path", [_finder(empty), *sys.meta_path])
    # import would load the first finder's package, which has no model: don't look further
    with pytest.raises(engine.ModelError, match="no model is installed"):
        engine.model_path()


def test_model_from_imported_package(
    dirs: Dirs, no_model_package: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    imported = _package(dirs, "imported")
    site = _package(dirs, "site")
    monkeypatch.setattr(sys, "path", [str(site.parent)])
    module = types.ModuleType("dex_model")
    module.__spec__ = _spec(imported)
    # an imported dex_model wins over the finders, as with importlib.util.find_spec
    monkeypatch.setitem(sys.modules, "dex_model", module)
    assert engine.model_path() == str(imported / "dex.gguf")
    # find_spec returns None for a None entry and raises for a missing spec: no model
    module.__spec__ = None
    with pytest.raises(engine.ModelError, match="no model is installed"):
        engine.model_path()
    monkeypatch.setitem(sys.modules, "dex_model", None)
    with pytest.raises(engine.ModelError, match="no model is installed"):
        engine.model_path()


def _logical() -> int:
    if hasattr(os, "sched_getaffinity"):  # Linux
        return len(os.sched_getaffinity(0))
    return os.cpu_count() or 1


def test_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEX_THREADS", "3")
    assert engine.default_threads() == 3
    monkeypatch.setenv("DEX_THREADS", "zero")
    assert 1 <= engine.default_threads() <= _logical()


def _sysctl(monkeypatch: pytest.MonkeyPatch, answers: dict[str, int]) -> list[bytes]:
    """Run as macOS, with sysctlbyname answering from ``answers`` and failing on other keys."""
    import ctypes

    monkeypatch.delenv("DEX_THREADS", raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    asked: list[bytes] = []

    def sysctlbyname(name: bytes, oldp: Any, oldlenp: Any, newp: Any, newlen: Any) -> int:
        asked.append(name)
        assert newp is None
        assert newlen.value == 0
        assert oldlenp._obj.value == ctypes.sizeof(ctypes.c_int)
        if name.decode() not in answers:
            return -1
        oldp._obj.value = answers[name.decode()]
        return 0

    libc = types.SimpleNamespace(sysctlbyname=sysctlbyname)
    monkeypatch.setattr(ctypes, "CDLL", lambda name: libc)
    return asked


def test_threads_on_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _sysctl(monkeypatch, {"hw.perflevel0.physicalcpu": 4, "hw.physicalcpu": 10})
    assert engine.default_threads() == min(4, _logical())
    assert asked == [b"hw.perflevel0.physicalcpu"]


def test_threads_on_intel_mac(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _sysctl(monkeypatch, {"hw.physicalcpu": 2})
    assert engine.default_threads() == min(2, _logical())
    assert asked == [b"hw.perflevel0.physicalcpu", b"hw.physicalcpu"]


@pytest.mark.parametrize("answers", [{}, {"hw.perflevel0.physicalcpu": 0, "hw.physicalcpu": 0}])
def test_threads_on_macos_when_sysctl_fails(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, int]
) -> None:
    _sysctl(monkeypatch, answers)
    assert engine.default_threads() == _logical()


def test_threads_on_macos_without_libc(monkeypatch: pytest.MonkeyPatch) -> None:
    import ctypes

    _sysctl(monkeypatch, {})

    def fail(name: None) -> Any:
        raise OSError("no libc")

    monkeypatch.setattr(ctypes, "CDLL", fail)
    assert engine.default_threads() == _logical()


class FakeServer:
    reply: Any = {"choices": [{"text": "ls", "finish_reason": "stop"}]}  # noqa: RUF012
    fail = False

    def __init__(self, params: Any) -> None:
        if FakeServer.fail:
            raise RuntimeError("bad gguf")
        self.params = params
        self.requests: list[dict[str, Any]] = []

    def handle_completions(self, request: dict[str, Any]) -> Any:
        self.requests.append(request)
        return FakeServer.reply


@pytest.fixture
def xllamacpp(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    def params() -> Any:
        ns = types.SimpleNamespace
        return ns(model=ns(), cpuparams=ns(), cpuparams_batch=ns())

    module = types.ModuleType("xllamacpp")
    module.CommonParams = params  # type: ignore[attr-defined]
    module.Server = FakeServer  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "xllamacpp", module)
    monkeypatch.setattr(FakeServer, "fail", False)
    return module


def test_llama_engine(xllamacpp: types.ModuleType) -> None:
    e = engine.LlamaEngine("/m.gguf", 4, "/run/x.http.sock")
    p = e._server.params
    assert (p.model.path, p.n_ctx, p.cache_ram_mib, p.cpuparams.n_threads, p.hostnames) == (
        "/m.gguf", 1024, 0, 4, ["/run/x.http.sock"],
    )  # fmt: skip
    assert e.complete("PROMPT", 200, ("\n\n",)) == ("ls", False)
    assert e._server.requests[0] == {
        "prompt": "PROMPT", "n_predict": 200, "temperature": 0.0, "stop": ["\n\n"],
        "cache_prompt": True,
    }  # fmt: skip


@pytest.mark.parametrize(
    ("reply", "result"),
    [
        ({"choices": [{"text": "ls -", "finish_reason": "length"}]}, ("ls -", True)),
        ({"error": {"message": "context full"}}, "context full"),
        ({"weird": 1}, r"^the inference library sent a reply dex can't read$"),
        (
            {"choices": [{"content": "rm x"}]},
            r"^the inference library sent a reply dex can't read$",
        ),
    ],
)
def test_llama_engine_replies(
    xllamacpp: types.ModuleType, monkeypatch: pytest.MonkeyPatch, reply: Any, result: Any
) -> None:
    monkeypatch.setattr(FakeServer, "reply", reply)
    e = engine.LlamaEngine("/m.gguf", 1, "/x")
    if isinstance(result, tuple):
        assert e.complete("P", 5, ()) == result
    else:
        with pytest.raises(engine.ModelError, match=result):
            e.complete("P", 5, ())


@pytest.mark.skipif(
    not Path(os.environ.get("DEX_TEST_GGUF") or "/nonexistent").is_file(),
    reason="set DEX_TEST_GGUF to a small real GGUF to run",
)
def test_a_prompt_over_the_context_is_an_error(tmp_path: Path) -> None:
    """The library refuses it; it never cuts the prompt and answers what is left."""
    e = engine.LlamaEngine(os.environ["DEX_TEST_GGUF"], 1, str(tmp_path / "h.sock"))
    with pytest.raises(engine.ModelError, match="exceeds the available context size"):
        e.complete("a " * 2 * engine.CONTEXT_TOKENS, 200, ())


def test_llama_engine_load_errors(
    xllamacpp: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(FakeServer, "fail", True)
    with pytest.raises(engine.ModelError, match=r"couldn't load /m\.gguf: bad gguf"):
        engine.LlamaEngine("/m.gguf", 1, "/x")
    monkeypatch.setitem(sys.modules, "xllamacpp", None)
    with pytest.raises(engine.ModelError, match="isn't installed"):
        engine.LlamaEngine("/m.gguf", 1, "/x")


def _split(package: Path, version: str = "0.1.0", count: int = 3, skip: int = 0) -> Path:
    """Put the parts of a split model in ``package``, leaving out part ``skip``."""
    for k in range(1, count + 1):
        if k != skip:
            (package / f"dex-{version}-{k:05d}-of-{count:05d}.gguf").write_text("x")
    return package / f"dex-{version}-00001-of-{count:05d}.gguf"


def test_model_split(dirs: Dirs, no_model_package: None, monkeypatch: pytest.MonkeyPatch) -> None:
    package = _package(dirs, "site", gguf=False, init=False)
    (package / "manifest.json").write_text("{}")
    (package / "dex-0.0.9-00004-of-00004.gguf").write_text("x")  # left by an older dex-model-4
    first = _split(package)
    monkeypatch.setattr(sys, "path", [str(package.parent)])
    assert engine.model_path() == str(first)
    # once PyPI allows one file, the single dex.gguf of a newer dex-model wins
    (package / "dex.gguf").write_text("x")
    assert engine.model_path() == str(package / "dex.gguf")


def test_model_split_part_missing(
    dirs: Dirs, no_model_package: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = _package(dirs, "site", gguf=False)
    _split(package, skip=2)
    monkeypatch.setattr(sys, "path", [str(package.parent)])
    with pytest.raises(engine.ModelError, match="part 2 of the model is missing"):
        engine.model_path()


def test_model_split_two_versions(
    dirs: Dirs, no_model_package: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = _package(dirs, "site", gguf=False)
    _split(package, "0.1.0")
    _split(package, "0.2.0")
    monkeypatch.setattr(sys, "path", [str(package.parent)])
    with pytest.raises(engine.ModelError, match="more than one model"):
        engine.model_path()


def test_first_part_ignores_other_names(dirs: Dirs) -> None:
    package = dirs.home / "dex_model"
    package.mkdir()
    for name in ("dex-1-00001-of-0000x.gguf", "other-00001-of-00001.gguf", "dex-00001-of-1.gguf"):
        (package / name).write_text("x")
    assert engine._first_part(str(package)) == ""
    assert engine._first_part(str(package / "missing")) == ""


@pytest.mark.parametrize(
    "name",
    [
        "dex-0.1-00001-of-00000.gguf",  # a set of no parts
        "dex--00001-of-00001.gguf",  # no version
        "dex-0.1-00001-of-0000².gguf",  # a digit to isdigit(), not to int()
    ],
)
def test_first_part_rejects_malformed_names(dirs: Dirs, name: str) -> None:
    package = dirs.home / "dex_model"
    package.mkdir()
    (package / name).write_text("x")
    assert engine._first_part(str(package)) == ""
    # nor do they make a whole set look like one of two models
    first = _split(package, count=2)
    assert engine._first_part(str(package)) == str(first)


def _namespace(dirs: Dirs, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Two sys.path entries sharing the ``dex_model`` namespace package, in that order."""
    one = _package(dirs, "one", gguf=False, init=False)
    two = _package(dirs, "two", gguf=False, init=False)
    monkeypatch.setattr(sys, "path", [str(one.parent), str(two.parent)])
    return one, two


def test_model_single_file_wins_across_locations(
    dirs: Dirs, no_model_package: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    one, two = _namespace(dirs, monkeypatch)
    (two / "dex.gguf").write_text("x")
    _split(one)
    assert engine.model_path() == str(two / "dex.gguf")
    (one / "dex-0.1.0-00003-of-00003.gguf").unlink()  # incomplete: still no error
    assert engine.model_path() == str(two / "dex.gguf")


def test_model_split_broken_set_does_not_hide_a_whole_one(
    dirs: Dirs, no_model_package: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    one, two = _namespace(dirs, monkeypatch)
    _split(one, skip=2)
    with pytest.raises(engine.ModelError, match="part 2 of the model is missing"):
        engine.model_path()
    first = _split(two, "0.2.0")
    assert engine.model_path() == str(first)


def test_model_files(dirs: Dirs) -> None:
    assert engine.model_files("/m/dex.gguf") == ["/m/dex.gguf"]
    assert engine.model_files("/m/dex-1.0-00001-of-00002.gguf") == [
        "/m/dex-1.0-00001-of-00002.gguf",
        "/m/dex-1.0-00002-of-00002.gguf",
    ]


GENERIC = (
    "missing system library libgomp.so.1. Install the package that provides libgomp.so.1 "
    "where dex runs, then retry."
)


@pytest.fixture
def linux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Linux, a non-root user, and both os-release paths in ``tmp_path`` (neither exists yet)."""
    etc, usr = tmp_path / "etc-os-release", tmp_path / "usr-os-release"
    monkeypatch.setattr(engine, "OS_RELEASE", (str(etc), str(usr)))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    return etc, usr


def _load_error(monkeypatch: pytest.MonkeyPatch, message: str) -> str:
    fail_import(monkeypatch, message)
    with pytest.raises(engine.ModelError) as e:
        engine.LlamaEngine("/m.gguf", 1, "/x")
    return str(e.value)


def _hint(command: str) -> str:
    return f"missing system library libgomp.so.1. Run '{command}' where dex runs, then retry."


@pytest.mark.parametrize(
    ("os_release", "command"),
    [
        ("ID=debian\n", "sudo apt-get install libgomp1"),
        ('NAME="Ubuntu"\nID=ubuntu\nID_LIKE=debian\n', "sudo apt-get install libgomp1"),
        ("ID='fedora'\n", "sudo dnf install libgomp"),
        ('ID="rhel"\n', "sudo dnf install libgomp"),
        ("ID=arch\n", "sudo pacman -S libgomp"),
        ('ID=linuxmint\nID_LIKE="ubuntu debian"\n', "sudo apt-get install libgomp1"),
        ('ID="rocky"\nID_LIKE="rhel centos fedora"\n', "sudo dnf install libgomp"),
        ('ID_LIKE="arch debian"\nID=garuda\n', "sudo pacman -S libgomp"),  # ID_LIKE order
        ("ID=debian\nID_LIKE=arch\n", "sudo apt-get install libgomp1"),  # ID before ID_LIKE
        ('# comment\nID="debian\nID=arch\n', "sudo pacman -S libgomp"),  # bad quotes ignored
        ("ID=\"debian'\nID_LIKE=ubuntu debian\n", None),  # mismatched quotes, unquoted spaces
        ('ID=opensuse-leap\nID_LIKE="suse opensuse"\n', None),
        ("ID=alpine\n", None),
        ("", None),
    ],
)
def test_libgomp_hint(
    linux: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, os_release: str, command: str | None
) -> None:
    linux[0].write_text(os_release)
    assert _load_error(monkeypatch, LIBGOMP) == (_hint(command) if command else GENERIC)


def test_libgomp_hint_as_root(linux: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    linux[0].write_text("ID=debian\n")
    assert _load_error(monkeypatch, LIBGOMP) == _hint("apt-get install libgomp1")


def test_libgomp_hint_reads_usr_lib_when_etc_is_missing(
    linux: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _load_error(monkeypatch, LIBGOMP) == GENERIC  # neither file
    linux[1].write_text("ID=fedora\n")
    assert _load_error(monkeypatch, LIBGOMP) == _hint("sudo dnf install libgomp")


def test_libgomp_hint_unreadable_etc_skips_usr_lib(
    linux: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    etc, usr = linux
    usr.write_text("ID=fedora\n")
    etc.mkdir()  # reading a directory raises IsADirectoryError, not FileNotFoundError
    assert _load_error(monkeypatch, LIBGOMP) == GENERIC
    etc.rmdir()
    etc.write_bytes(b"ID=\xff\n")  # not UTF-8
    assert _load_error(monkeypatch, LIBGOMP) == GENERIC


@pytest.mark.parametrize(
    "message",
    [
        "libgomp.so.1: cannot open shared object file: Permission denied",
        "libgomp.so.10: cannot open shared object file: No such file or directory",
        "mylibgomp.so.1: cannot open shared object file: No such file or directory",
        "libomp.so: cannot open shared object file: No such file or directory",
        "No module named 'xllamacpp'",
    ],
)
def test_other_import_errors_unchanged(
    linux: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, message: str
) -> None:
    linux[0].write_text("ID=debian\n")
    assert _load_error(monkeypatch, message) == f"the inference library isn't installed ({message})"


def test_libgomp_hint_linux_only(linux: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    assert _load_error(monkeypatch, LIBGOMP) == f"the inference library isn't installed ({LIBGOMP})"


def test_libgomp_hint_with_path_and_context(
    linux: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    linux[0].write_text("ID=debian\n")
    assert _load_error(monkeypatch, f"/venv/x.so: {LIBGOMP}") == _hint(
        "sudo apt-get install libgomp1"
    )
