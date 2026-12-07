"""The model wheels: manifest, contents, reproducibility, split parts and a clean install."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

from dex import engine

PACKAGE = Path(__file__).parent.parent / "training" / "package"
MIB = 1024 * 1024


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("package_model", PACKAGE / "package_model.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pm = _load()


BLOCK_BYTES = {"f16": (1, 64), "q4_0": (2, 18), "q8_0": (8, 34)}  # ggml id, bytes per 32 values


def _s(text: str) -> bytes:
    return struct.pack("<Q", len(text)) + text.encode()


def tiny_gguf(
    path: Path,
    tensors: tuple[int, ...] = (300_000, 300_000, 100_000, 500_000),
    embd: str | None = "q4_0",
) -> Path:
    """Write a valid GGUF v3: a small ``token_embd.weight`` of type ``embd`` (None: none),
    then F32 tensors (``tensors`` floats each), about 4.8 MB by default."""
    info = data = b""
    named = [(f"t{i}", 0, n, bytes([i + 1]) * (4 * n)) for i, n in enumerate(tensors)]
    if embd:
        kind, block = BLOCK_BYTES[embd]
        named.insert(0, ("token_embd.weight", kind, 32 * 64, b"\x7f" * (block * 64)))
    for name, kind, n, body in named:
        info += _s(name) + struct.pack("<IQIQ", 1, n, kind, len(data))  # 1 dim, type, offset
        data += body + b"\0" * (-len(body) % 32)
    head = b"GGUF" + struct.pack("<IQQ", 3, len(named), 3)
    head += _s("general.architecture") + struct.pack("<I", 8) + _s("llama")
    head += _s("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, 2) + _s("a") + _s("bc")
    head += _s("tokenizer.ggml.scores") + struct.pack("<IIQ", 9, 6, 2) + b"\0" * 8
    head += info
    path.write_bytes(head + b"\0" * (-len(head) % 32) + data)
    return path


def _tool() -> str | None:
    return os.environ.get("LLAMA_GGUF_SPLIT") or shutil.which("llama-gguf-split")


needs_split = pytest.mark.skipif(not _tool(), reason="llama-gguf-split not found")


def _check_record(whl: Path) -> list[str]:
    """Check RECORD lists every file with the right hash; return the file names."""
    with zipfile.ZipFile(whl) as zf:
        names = zf.namelist()
        record = next(n for n in names if n.endswith(".dist-info/RECORD"))
        rows = [r.split(",") for r in zf.read(record).decode().splitlines()]
        assert [r[0] for r in rows] == names
        for name, digest, size in rows[:-1]:
            body = zf.read(name)
            b64 = base64.urlsafe_b64encode(hashlib.sha256(body).digest()).rstrip(b"=").decode()
            assert (digest, size) == (f"sha256={b64}", str(len(body)))
        assert rows[-1] == [record, "", ""]
        for info in zf.infolist():
            assert info.date_time == pm.DATE
            assert info.external_attr == 0o100644 << 16
    return names


def _metadata(whl: Path) -> str:
    with zipfile.ZipFile(whl) as zf:
        return zf.read(next(n for n in zf.namelist() if n.endswith("METADATA"))).decode()


def _manifest(whl: Path) -> dict[str, Any]:
    with zipfile.ZipFile(whl) as zf:
        result: dict[str, Any] = json.loads(zf.read("dex_model/manifest.json"))
        return result


def test_single_file_wheel(tmp_path: Path) -> None:
    gguf = tiny_gguf(tmp_path / "dex.gguf")
    (whl,) = pm.build(gguf, "0.1.0", "Q4_K_M", tmp_path / "out")
    assert whl.name == "dex_model-0.1.0-py3-none-any.whl"
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == [whl.name]  # no sdist, no temp
    info = "dex_model-0.1.0.dist-info"
    assert _check_record(whl) == [
        "dex_model/dex.gguf",
        "dex_model/manifest.json",
        f"{info}/licenses/LICENSE",
        f"{info}/licenses/NOTICE",
        f"{info}/METADATA",
        f"{info}/WHEEL",
        f"{info}/RECORD",
    ]
    with zipfile.ZipFile(whl) as zf:
        assert zf.read("dex_model/dex.gguf") == gguf.read_bytes()
        assert b"Apache License" in zf.read(f"{info}/licenses/LICENSE")
        assert b"Modified weights" in zf.read(f"{info}/licenses/NOTICE")
    meta = _metadata(whl)
    assert "Name: dex-model\nVersion: 0.1.0\n" in meta
    assert "License-Expression: Apache-2.0\n" in meta
    assert "Requires-Dist" not in meta
    assert _manifest(whl) == {
        "schema": 1,
        "model_version": "0.1.0",
        "quant": "Q4_K_M",
        "layout": "single",
        "gguf": {
            "size": gguf.stat().st_size,
            "sha256": pm.sha256(gguf),
            "token_embd_type": "q4_0",
        },
        "parts": [],
        "base_model": {
            "repo": "Qwen/Qwen2.5-Coder-0.5B-Instruct",
            "revision": "ea3f2471cf1b1f0db85067f1ef93848e38e88c25",
            "license": "Apache-2.0",
        },
        "license": "Apache-2.0",
        "training_data": (
            "https://github.com/ychaparala/dex/blob/main/training/README.md"
            "#where-the-commands-come-from"
        ),
    }
    # reproducible: another build is byte for byte the same
    (again,) = pm.build(gguf, "0.1.0", "Q4_K_M", tmp_path / "again")
    assert again.read_bytes() == whl.read_bytes()


def test_wheel_over_the_limit_leaves_nothing(tmp_path: Path) -> None:
    gguf = tiny_gguf(tmp_path / "dex.gguf")
    with pytest.raises(pm.PackageError, match="at or over 1048576 bytes"):
        pm.build(gguf, "0.1.0", "Q4_K_M", tmp_path / "out", max_wheel_bytes=MIB)
    assert list((tmp_path / "out").iterdir()) == []


@pytest.mark.parametrize(
    ("version", "quant"),
    [("0.1", "Q4 K"), ("1.0/../x", "Q4_K_M"), ("01.02", "Q4_K_M"), ("1.0rc01", "Q4_K_M")],
)
def test_bad_names(tmp_path: Path, version: str, quant: str) -> None:
    with pytest.raises(pm.PackageError):
        pm.build(tmp_path / "dex.gguf", version, quant, tmp_path / "out")


def test_rejected_rebuild_keeps_the_built_wheels(tmp_path: Path) -> None:
    gguf = tiny_gguf(tmp_path / "dex.gguf")
    (whl,) = pm.build(gguf, "0.1.0", "Q4_K_M", tmp_path / "out")
    body = whl.read_bytes()
    with pytest.raises(pm.PackageError, match="at or over"):
        pm.build(
            tiny_gguf(tmp_path / "other.gguf", (9,)),
            "0.1.0",
            "Q8_0",
            tmp_path / "out",
            max_wheel_bytes=MIB // 1024,
        )
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == [whl.name]
    assert whl.read_bytes() == body


def test_split_wheels_keep_the_pypi_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # refused before the tool runs, so no llama-gguf-split is needed
    with pytest.raises(pm.PackageError, match="only for --single"):
        pm.build(
            tmp_path / "dex.gguf",
            "0.1.0",
            "F32",
            tmp_path / "out",
            tool=str(tmp_path / "no-such-tool"),
            max_wheel_bytes=101 * MIB,
        )
    args = ["--gguf", "x", "--version", "1.0", "--quant", "F32", "--out", str(tmp_path / "out")]
    assert pm.main([*args, "--gguf-split", "nope", "--max-wheel-mib", "500"]) == 1
    assert "only for --single" in capsys.readouterr().err


def test_main_single(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    gguf = tiny_gguf(tmp_path / "dex.gguf")
    out = tmp_path / "out"
    args = ["--gguf", str(gguf), "--version", "1.0", "--quant", "Q8_0", "--out", str(out)]
    assert pm.main([*args, "--single"]) == 0
    assert capsys.readouterr().out == f"{out / 'dex_model-1.0-py3-none-any.whl'}\n"
    assert pm.main([*args, "--single", "--max-wheel-mib", "1"]) == 1
    assert "at or over" in capsys.readouterr().err


def test_main_needs_gguf_split(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LLAMA_GGUF_SPLIT", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    args = ["--gguf", "x", "--version", "1.0", "--quant", "Q8_0", "--out", str(tmp_path)]
    with pytest.raises(SystemExit):
        pm.main(args)


@needs_split
def test_split_wheels(tmp_path: Path) -> None:
    tool = _tool()
    assert tool
    gguf = tiny_gguf(tmp_path / "dex.gguf")
    # 2 MB parts: three parts of one or two tensors
    wheels = pm.build(gguf, "0.2.0", "F32", tmp_path / "out", tool=tool, part_mb=2)
    *parts, meta = wheels
    assert [w.name for w in wheels] == [
        "dex_model_1-0.2.0-py3-none-any.whl",
        "dex_model_2-0.2.0-py3-none-any.whl",
        "dex_model_3-0.2.0-py3-none-any.whl",
        "dex_model-0.2.0-py3-none-any.whl",
    ]
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == sorted(w.name for w in wheels)
    manifest = _manifest(meta)
    assert manifest["layout"] == "split"
    assert manifest["gguf"]["sha256"] == pm.sha256(gguf)
    assert manifest["gguf"]["token_embd_type"] == "q4_0"
    meta_text = _metadata(meta)
    for k, (whl, entry) in enumerate(zip(parts, manifest["parts"], strict=True), 1):
        assert whl.stat().st_size < 3 * MIB  # each part stays under its limit
        assert f"Requires-Dist: dex-model-{k}==0.2.0\n" in meta_text
        name = f"dex-0.2.0-{k:05d}-of-00003.gguf"
        assert entry["package"] == f"dex-model-{k}"
        assert entry["file"] == name
        files = _check_record(whl)
        assert files[0] == f"dex_model/{name}"  # the part and dist-info, nothing else
        assert len(files) == 6
        with zipfile.ZipFile(whl) as zf:
            body = zf.read(files[0])
        assert hashlib.sha256(body).hexdigest() == entry["sha256"]
        assert len(body) == entry["size"]
    assert _check_record(meta)[:1] == ["dex_model/manifest.json"]
    # the parts, unpacked side by side as pip puts them, are what dex finds and llama.cpp merges
    site = tmp_path / "site"
    for whl in wheels:
        zipfile.ZipFile(whl).extractall(site)
    first = engine._first_part(str(site / "dex_model"))
    assert first == str(site / "dex_model" / "dex-0.2.0-00001-of-00003.gguf")
    merged = tmp_path / "merged.gguf"
    subprocess.run([tool, "--merge", first, str(merged)], check=True, capture_output=True)  # nosec B603
    assert merged.read_bytes()[-4_800_000:] == gguf.read_bytes()[-4_800_000:]  # same tensors
    # reproducible
    again = pm.build(gguf, "0.2.0", "F32", tmp_path / "again", tool=tool, part_mb=2)
    assert [w.read_bytes() for w in again] == [w.read_bytes() for w in wheels]


@needs_split
def test_split_part_over_the_limit(tmp_path: Path) -> None:
    # one 4 MB tensor can't be split below 2 MB
    gguf = tiny_gguf(tmp_path / "dex.gguf", (100_000, 1_000_000))
    with pytest.raises(pm.PackageError, match="can't be split further"):
        pm.build(
            gguf, "0.1.0", "F32", tmp_path / "out", tool=_tool(), part_mb=2, max_wheel_bytes=2 * MIB
        )
    assert list((tmp_path / "out").iterdir()) == []


@needs_split
@pytest.mark.skipif(not shutil.which("uv"), reason="uv not found")
def test_install_and_uninstall_are_clean(tmp_path: Path) -> None:
    """The parts share dex_model/ without sharing a file; uninstalling leaves nothing."""
    gguf = tiny_gguf(tmp_path / "dex.gguf")
    out = tmp_path / "out"
    pm.build(gguf, "0.2.0", "F32", out, tool=_tool(), part_mb=2)
    venv = tmp_path / "venv"
    uv = ["uv", "--offline", "--no-config", "--quiet"]
    env = {**os.environ, "VIRTUAL_ENV": str(venv)}
    env.pop("UV_PROJECT_ENVIRONMENT", None)
    run: Any = lambda *a: subprocess.run([*uv, *a], check=True, env=env)  # noqa: E731
    run("venv", "--python", sys.executable, str(venv))
    run("pip", "install", "--no-index", "--find-links", str(out), "dex-model==0.2.0")
    (site,) = venv.glob("lib/python*/site-packages")
    assert sorted(p.name for p in (site / "dex_model").iterdir()) == [
        "dex-0.2.0-00001-of-00003.gguf",
        "dex-0.2.0-00002-of-00003.gguf",
        "dex-0.2.0-00003-of-00003.gguf",
        "manifest.json",
    ]
    run("pip", "uninstall", "dex-model", "dex-model-1", "dex-model-2", "dex-model-3")
    assert not (site / "dex_model").exists()
    assert not list(site.glob("dex_model*"))


@pytest.mark.parametrize("embd", ["q8_0", "f16"])
def test_refuses_an_embedding_that_isnt_q4_0(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], embd: str
) -> None:
    gguf = tiny_gguf(tmp_path / "dex.gguf", (9,), embd=embd)
    assert pm.embedding_type(gguf) == embd
    out = tmp_path / "out"
    with pytest.raises(pm.PackageError, match=f"token_embd.weight is {embd}, expected q4_0") as e:
        pm.build(gguf, "0.1.0", "Q4_K_M", out)
    assert "--token-embedding-type q4_0" in str(e.value)
    assert f"--allow-embedding-type {embd}" in str(e.value)
    assert not out.exists()  # refused before anything is written
    args = ["--gguf", str(gguf), "--version", "1.0", "--quant", "Q4_K_M", "--out", str(out)]
    assert pm.main([*args, "--single"]) == 1
    assert "--token-embedding-type q4_0" in capsys.readouterr().err
    # the override accepts that type, and only that type, and the manifest says which it was
    assert pm.main([*args, "--single", "--allow-embedding-type", embd.upper()]) == 0
    (whl,) = out.iterdir()
    assert _manifest(whl)["gguf"]["token_embd_type"] == embd
    with pytest.raises(pm.PackageError, match=f"is {embd}, expected q5_0"):
        pm.build(gguf, "0.1.0", "Q4_K_M", out, allow_embedding="q5_0")
    with pytest.raises(pm.PackageError, match="isn't a ggml type name"):
        pm.build(gguf, "0.1.0", "Q4_K_M", out, allow_embedding="q9_9")


def test_no_embedding_tensor(tmp_path: Path) -> None:
    gguf = tiny_gguf(tmp_path / "dex.gguf", (9,), embd=None)
    with pytest.raises(pm.PackageError, match=r"no token_embd\.weight tensor"):
        pm.embedding_type(gguf)


def _corrupt(good: bytes) -> dict[str, bytes]:
    """Broken copies of ``good``, a GGUF whose only tensor is ``token_embd.weight``."""
    huge = struct.pack("<Q", 2**63)
    entry = good.index(_s("token_embd.weight"))
    table = entry + len(_s("token_embd.weight")) + 4 + 8 + 4 + 8  # 1 dim, type, offset
    return {
        "empty": b"",
        "magic": b"GGML" + good[4:],
        "version": good[:4] + struct.pack("<I", 1) + good[8:],
        "big-endian": good[:4] + struct.pack(">I", 3) + good[8:],
        "truncated header": good[:6],
        "truncated metadata": good[:40],
        "truncated tensor table": good[: good.index(b"token_embd") + 12],
        "huge key length": good[:24] + huge + good[32:],
        "huge counts": good[:8] + huge + huge,
        "huge array count": good.replace(
            struct.pack("<IIQ", 9, 8, 2), struct.pack("<IIQ", 9, 8, 2**62)
        ),
        "fixed array past the end": good.replace(
            struct.pack("<IIQ", 9, 6, 2), struct.pack("<IIQ", 9, 6, 2**61)
        ),
        "nested array": good.replace(struct.pack("<IIQ", 9, 6, 2), struct.pack("<IIQ", 9, 9, 2)),
        "bad value type": good.replace(struct.pack("<IIQ", 9, 6, 2), struct.pack("<IIQ", 9, 99, 2)),
        "too many dims": good.replace(
            _s("token_embd.weight") + struct.pack("<I", 1),
            _s("token_embd.weight") + struct.pack("<I", 2**31),
        ),
        "tensor table ends after token_embd": good[:8] + struct.pack("<Q", 2) + good[16:table],
        "token_embd twice": good[:8] + struct.pack("<Q", 2) + good[16:table] + good[entry:table],
        "unknown ggml type": good.replace(
            _s("token_embd.weight") + struct.pack("<IQI", 1, 2048, 2),
            _s("token_embd.weight") + struct.pack("<IQI", 1, 2048, 31),
        ),
        "garbage": bytes(range(256)) * 4,
    }


@pytest.mark.parametrize(
    "case",
    [
        "empty",
        "magic",
        "version",
        "big-endian",
        "truncated header",
        "truncated metadata",
        "truncated tensor table",
        "huge key length",
        "huge counts",
        "huge array count",
        "fixed array past the end",
        "nested array",
        "bad value type",
        "too many dims",
        "tensor table ends after token_embd",
        "token_embd twice",
        "unknown ggml type",
        "garbage",
    ],
)
def test_bad_headers_fail_cleanly(tmp_path: Path, case: str) -> None:
    good = tiny_gguf(tmp_path / "good.gguf", ()).read_bytes()
    assert pm.embedding_type(tmp_path / "good.gguf") == "q4_0"
    cases = _corrupt(good)
    assert len(cases) == 18
    body = cases[case]
    assert body != good
    bad = tmp_path / "bad.gguf"
    bad.write_bytes(body)
    with pytest.raises(pm.PackageError):  # never MemoryError, struct.error or a hang
        pm.embedding_type(bad)


def _sparse_gguf(path: Path) -> Path:
    """A GGUF whose one metadata key declares 256 MiB, held as a hole in a sparse file."""
    key = 256 * MIB
    head = b"GGUF" + struct.pack("<IQQ", 3, 1, 1) + struct.pack("<Q", key)
    with path.open("wb") as f:
        f.write(head)
        f.truncate(len(head) + key + 64)  # zeros after the key: a u8 value, an empty tensor
    return path


def test_huge_lengths_are_skipped_not_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gguf = _sparse_gguf(tmp_path / "sparse.gguf")
    sizes: list[int] = []
    take = pm._Reader.take

    def spy(self: Any, n: int) -> bytes:
        sizes.append(n)
        result: bytes = take(self, n)
        return result

    monkeypatch.setattr(pm._Reader, "take", spy)
    with pytest.raises(pm.PackageError, match=r"no token_embd\.weight tensor"):
        pm.embedding_type(gguf)
    good = tiny_gguf(tmp_path / "good.gguf", (9, 9))
    assert pm.embedding_type(good) == "q4_0"
    assert max(sizes) == len("token_embd.weight")  # only fixed sizes and that one name


@pytest.mark.skipif(sys.platform != "linux", reason="RLIMIT_AS is enforced on Linux")
def test_huge_lengths_fit_in_little_memory(tmp_path: Path) -> None:
    gguf = _sparse_gguf(tmp_path / "sparse.gguf")
    code = (
        "import importlib.util, resource, sys\n"
        "from pathlib import Path\n"
        "spec = importlib.util.spec_from_file_location('pm', sys.argv[1])\n"
        "pm = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(pm)\n"
        "resource.setrlimit(resource.RLIMIT_AS, (96 * 2**20, 96 * 2**20))\n"
        "try:\n"
        "    pm.embedding_type(Path(sys.argv[2]))\n"
        "except pm.PackageError as e:\n"
        "    print(e)\n"
    )
    done = subprocess.run(  # nosec B603
        [sys.executable, "-c", code, str(PACKAGE / "package_model.py"), str(gguf)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "no token_embd.weight tensor" in done.stdout


def test_allow_embedding_type_once_and_not_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gguf = tiny_gguf(tmp_path / "dex.gguf", (9,), embd="q8_0")
    args = ["--gguf", str(gguf), "--version", "1.0", "--quant", "Q4_K_M", "--out", str(tmp_path)]
    assert pm.main([*args, "--single", "--allow-embedding-type", ""]) == 1
    assert "'' isn't a ggml type name" in capsys.readouterr().err
    with pytest.raises(pm.PackageError, match="isn't a ggml type name"):
        pm.build(gguf, "1.0", "Q4_K_M", tmp_path, allow_embedding="")
    flag = ["--allow-embedding-type", "q8_0"]
    with pytest.raises(SystemExit):
        pm.main([*args, "--single", *flag, *flag])
    assert "only once" in capsys.readouterr().err
    assert not list(tmp_path.glob("*.whl"))
