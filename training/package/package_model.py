r"""Package a dex GGUF as wheels for PyPI: the ``dex-model`` wheel and, when split, its parts.

Split (the default, for PyPI's 100 MiB file limit): llama.cpp's ``llama-gguf-split`` cuts the
GGUF at tensor boundaries into ``dex-<version>-0000k-of-0000N.gguf``, each part goes into its
own wheel ``dex-model-k``, and the ``dex-model`` wheel pins every part exactly and carries
``dex_model/manifest.json``. All wheels install into the one ``dex_model`` directory, with no
file in two wheels, so llama.cpp finds the parts next to each other. Single (``--single``,
once PyPI has raised the file limit): the ``dex-model`` wheel holds ``dex_model/dex.gguf``.

The GGUF must be the release build, Q4_K_M with a ``q4_0`` token embedding: the header's
``token_embd.weight`` type is checked, and ``--allow-embedding-type TYPE`` accepts another for
a file that passed the release gate itself. The wheels are reproducible: the same GGUF and
version give byte-identical files. Wheels only, never an sdist. Standard library only::

    uv run python training/package/package_model.py --gguf training/outputs/dex-release.gguf \
        --version 0.1.0 --quant Q4_K_M --out dist/model
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess  # nosec B404
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import BinaryIO

BASE_REPO = "Qwen/Qwen2.5-Coder-0.5B-Instruct"
BASE_REVISION = "ea3f2471cf1b1f0db85067f1ef93848e38e88c25"
LICENSE = "Apache-2.0"
HOMEPAGE = "https://github.com/ychaparala/dex"
LEGAL = Path(__file__).parent  # LICENSE and NOTICE, shipped in every wheel
MIB = 1024 * 1024
PYPI_LIMIT_MIB = 100  # PyPI's default per-file limit
PART_MB = 95  # llama-gguf-split's M is 10**6 bytes; leaves room for the wheel around it
DATE = (1980, 1, 1, 0, 0, 0)  # the earliest a zip can hold: same bytes on every build
N = "(0|[1-9][0-9]*)"  # normalized: no leading zeros, as wheel file names need
VERSION = re.compile(rf"{N}(\.{N})*((a|b|rc){N})?(\.post{N})?(\.dev{N})?")
QUANT = re.compile(r"[A-Za-z0-9_]+")
EMBEDDING = "token_embd.weight"
RELEASE_EMBEDDING = "q4_0"  # splits under PyPI's limit; docs/releasing-the-model.md, "Release gate"
# ggml_type ids to ggml_type_name, from ggml/include/ggml.h at llama.cpp b12977 (1579b0254)
GGML_TYPES = {
    0: "f32", 1: "f16", 2: "q4_0", 3: "q4_1", 6: "q5_0", 7: "q5_1", 8: "q8_0", 9: "q8_1",
    10: "q2_K", 11: "q3_K", 12: "q4_K", 13: "q5_K", 14: "q6_K", 15: "q8_K", 16: "iq2_xxs",
    17: "iq2_xs", 18: "iq3_xxs", 19: "iq1_s", 20: "iq4_nl", 21: "iq3_s", 22: "iq2_s",
    23: "iq4_xs", 24: "i8", 25: "i16", 26: "i32", 27: "i64", 28: "f64", 29: "iq1_m",
    30: "bf16", 34: "tq1_0", 35: "tq2_0", 39: "mxfp4", 40: "nvfp4", 41: "q1_0", 42: "q2_0",
    43: "f8_e4m3",
}  # fmt: skip
# GGUF metadata value types with a fixed size, in bytes (8 string, 9 array: read)
GGUF_SIZES = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}


class PackageError(Exception):
    """The model can't be packaged as asked."""


def sha256(path: Path) -> str:
    """Return the hex SHA-256 of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(MIB):
            digest.update(chunk)
    return digest.hexdigest()


class _Reader:
    """Little-endian header reads, never past the file's end.

    Only fixed sizes and one tensor name are ever read (at most 17 bytes); every other string
    is skipped with a seek, so a huge declared length can't make a huge allocation.
    """

    def __init__(self, f: BinaryIO, size: int, path: Path) -> None:
        self.f, self.left, self.path = f, size, path

    def take(self, n: int) -> bytes:
        if n > self.left:
            raise PackageError(f"{self.path} isn't a GGUF: it ends inside its header")
        self.left -= n
        return self.f.read(n)

    def skip(self, n: int) -> None:
        if n > self.left:
            raise PackageError(f"{self.path} isn't a GGUF: it ends inside its header")
        self.left -= n
        self.f.seek(n, os.SEEK_CUR)

    def u32(self) -> int:
        value: int = struct.unpack("<I", self.take(4))[0]
        return value

    def u64(self) -> int:
        value: int = struct.unpack("<Q", self.take(8))[0]
        return value

    def is_string(self, text: bytes) -> bool:
        """Read a string and return whether it's ``text``; read it only if the lengths match."""
        n = self.u64()
        if n != len(text):
            self.skip(n)
            return False
        return self.take(n) == text


def embedding_type(gguf: Path) -> str:
    """Return the ggml type name of ``token_embd.weight``, read from the GGUF header only.

    Raises:
        PackageError: Not a little-endian GGUF v2 or v3, a malformed header, no such tensor,
            or a type ggml doesn't know.
    """
    with gguf.open("rb") as f:
        r = _Reader(f, os.fstat(f.fileno()).st_size, gguf)
        if r.take(4) != b"GGUF":
            raise PackageError(f"{gguf} isn't a GGUF: no GGUF magic")
        if (version := r.u32()) not in (2, 3):
            raise PackageError(f"{gguf}: GGUF version {version} isn't supported (2 or 3)")
        tensors, kvs = r.u64(), r.u64()
        for _ in range(kvs):
            r.skip(r.u64())  # the key
            kind = r.u32()
            count = 1
            if kind == 9:  # array: element type and count; an array of arrays is refused below,
                # as llama.cpp b12977's gguf.cpp refuses it when it loads the model
                kind, count = r.u32(), r.u64()
            if kind == 8:
                for _ in range(count):  # bounded: each string costs at least 8 bytes
                    r.skip(r.u64())
            elif kind in GGUF_SIZES:
                r.skip(count * GGUF_SIZES[kind])
            else:
                raise PackageError(f"{gguf} isn't a GGUF: metadata value type {kind}")
        found: str | None = None
        for _ in range(tensors):  # the whole table: a truncated one isn't a model
            embedding = r.is_string(EMBEDDING.encode())
            dims = r.u32()
            if dims > 4:  # GGML_MAX_DIMS
                raise PackageError(f"{gguf} isn't a GGUF: a tensor with {dims} dimensions")
            r.skip(8 * dims)
            kind = r.u32()
            r.skip(8)  # offset
            if embedding:
                if found:
                    raise PackageError(f"{gguf} isn't a GGUF: {EMBEDDING} twice")
                if kind not in GGML_TYPES:
                    raise PackageError(f"{gguf}: {EMBEDDING} has unknown ggml type {kind}")
                found = GGML_TYPES[kind]
    if not found:
        raise PackageError(f"{gguf} has no {EMBEDDING} tensor")
    return found


def check_embedding(gguf: Path, allow: str | None = None) -> str:
    """Return ``token_embd``'s type if it's the release one (``q4_0``) or ``allow``.

    Raises:
        PackageError: It's another type, named with the flag that builds the release file.
    """
    found = embedding_type(gguf)
    expected = (allow or RELEASE_EMBEDDING).lower()
    if found.lower() != expected:
        raise PackageError(
            f"{gguf}: {EMBEDDING} is {found}, expected {expected}. Build the release GGUF with"
            f" `llama-quantize --token-embedding-type {RELEASE_EMBEDDING} ... Q4_K_M`, or, for a"
            f" file that passed the release gate itself, pass --allow-embedding-type {found}"
        )
    return found


def _zip_info(name: str, size: int) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, DATE)
    info.create_system = 3  # Unix, whatever the build machine
    info.external_attr = 0o100644 << 16
    info.compress_type = zipfile.ZIP_STORED  # GGUF barely compresses; stored is the same everywhere
    info.file_size = size
    return info


def write_wheel(
    out: Path, name: str, version: str, files: dict[str, Path], summary: str, requires: list[str]
) -> Path:
    """Write a ``py3-none-any`` wheel holding ``files`` (archive name to source); return it."""
    dist = name.replace("-", "_")
    info_dir = f"{dist}-{version}.dist-info"
    metadata = "".join(
        [
            "Metadata-Version: 2.4\n",
            f"Name: {name}\n",
            f"Version: {version}\n",
            f"Summary: {summary}\n",
            f"License-Expression: {LICENSE}\n",
            "License-File: LICENSE\n",
            "License-File: NOTICE\n",
            *(f"Requires-Dist: {r}\n" for r in requires),
            f"Project-URL: Homepage, {HOMEPAGE}\n",
        ]
    )
    wheel = "Wheel-Version: 1.0\nGenerator: dex package_model\nRoot-Is-Purelib: true\n"
    wheel += "Tag: py3-none-any\n"
    entries: list[tuple[str, Path | bytes]] = [
        *sorted(files.items()),
        (f"{info_dir}/licenses/LICENSE", LEGAL / "LICENSE"),
        (f"{info_dir}/licenses/NOTICE", LEGAL / "NOTICE"),
        (f"{info_dir}/METADATA", metadata.encode()),
        (f"{info_dir}/WHEEL", wheel.encode()),
    ]
    path = out / f"{dist}-{version}-py3-none-any.whl"
    record: list[str] = []
    with zipfile.ZipFile(path, "w") as zf:
        for arcname, source in entries:
            digest = hashlib.sha256()
            if isinstance(source, bytes):
                size = len(source)
                digest.update(source)
                zf.writestr(_zip_info(arcname, size), source)
            else:
                size = source.stat().st_size
                with source.open("rb") as src, zf.open(_zip_info(arcname, size), "w") as dst:
                    while chunk := src.read(MIB):
                        digest.update(chunk)
                        dst.write(chunk)
            b64 = base64.urlsafe_b64encode(digest.digest()).rstrip(b"=").decode()
            record.append(f"{arcname},sha256={b64},{size}\n")
        record.append(f"{info_dir}/RECORD,,\n")
        data = "".join(record).encode()
        zf.writestr(_zip_info(f"{info_dir}/RECORD", len(data)), data)
    return path


def split_gguf(tool: str, gguf: Path, directory: Path, prefix: str, part_mb: int) -> list[Path]:
    """Split ``gguf`` into ``directory/<prefix>-0000k-of-0000N.gguf``; return the parts."""
    directory.mkdir(parents=True)  # llama-gguf-split aborts if it's missing
    subprocess.run(  # nosec B603
        [tool, "--split-max-size", f"{part_mb}M", str(gguf), str(directory / prefix)],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    return sorted(directory.glob(f"{prefix}-*-of-*.gguf"))


def check_round_trip(tool: str, parts: list[Path], work: Path, prefix: str, part_mb: int) -> None:
    """Merge the parts and split again: the same parts must come back, byte for byte.

    A merge alone isn't byte-identical to the original GGUF (it keeps the ``split.*`` keys),
    so this is the check that the parts hold the whole model and nothing else.

    Raises:
        PackageError: They didn't.
    """
    merged = work / "merged.gguf"
    subprocess.run(  # nosec B603
        [tool, "--merge", str(parts[0]), str(merged)], check=True, stdout=subprocess.DEVNULL
    )
    again = split_gguf(tool, merged, work / "again", prefix, part_mb)
    if [sha256(p) for p in again] != [sha256(p) for p in parts]:
        raise PackageError("merging the parts and splitting again gave different parts")


def build(
    gguf: Path,
    version: str,
    quant: str,
    out: Path,
    *,
    tool: str | None = None,
    part_mb: int = PART_MB,
    max_wheel_bytes: int = PYPI_LIMIT_MIB * MIB,
    allow_embedding: str | None = None,
) -> list[Path]:
    """Write the model's wheels into ``out``: parts first, ``dex-model`` last.

    Args:
        gguf: The quantized model.
        version: The ``dex-model`` version; the parts get the same one.
        quant: The quantization, for the manifest (for example ``Q4_K_M``).
        out: Where the wheels go.
        tool: ``llama-gguf-split`` to split with; None writes the single-file wheel.
        part_mb: Most bytes per part, in millions, as ``llama-gguf-split`` counts them.
        max_wheel_bytes: Every wheel must be smaller than this (PyPI's file limit). Split
            wheels can't raise it past PyPI's default: only ``--single`` waits for an increase.
        allow_embedding: The ``token_embd`` type to accept instead of ``q4_0``, for a file
            that passed the release gate itself.

    Raises:
        PackageError: A bad version, quant or limit, a ``token_embd`` that isn't ``q4_0``
            (or ``allow_embedding``), or a wheel at or over the limit. A failed build leaves
            ``out`` as it was.
    """
    if not VERSION.fullmatch(version):
        raise PackageError(f"{version!r} isn't a normalized PEP 440 version")
    if not QUANT.fullmatch(quant):
        raise PackageError(f"{quant!r} isn't a quantization name")
    if tool and max_wheel_bytes > PYPI_LIMIT_MIB * MIB:
        raise PackageError(
            f"split wheels must stay under PyPI's default {PYPI_LIMIT_MIB} MiB;"
            " a raised limit is only for --single"
        )
    if allow_embedding is not None and allow_embedding.lower() not in {
        t.lower() for t in GGML_TYPES.values()
    }:
        raise PackageError(f"{allow_embedding!r} isn't a ggml type name")
    embd = check_embedding(gguf, allow_embedding)
    out.mkdir(parents=True, exist_ok=True)
    parts_info: list[dict[str, object]] = []
    manifest: dict[str, object] = {
        "schema": 1,
        "model_version": version,
        "quant": quant,
        "layout": "split" if tool else "single",
        "gguf": {"size": gguf.stat().st_size, "sha256": sha256(gguf), "token_embd_type": embd},
        "parts": parts_info,
        "base_model": {"repo": BASE_REPO, "revision": BASE_REVISION, "license": LICENSE},
        "license": LICENSE,
        "training_data": f"{HOMEPAGE}/blob/main/training/README.md#where-the-commands-come-from",
    }
    wheels: list[Path] = []
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        work = Path(tmp)
        staging = work / "wheels"  # out changes only once every wheel has passed
        staging.mkdir()
        files: dict[str, Path] = {}
        if tool:
            prefix = f"dex-{version}"
            parts = split_gguf(tool, gguf, work / "parts", prefix, part_mb)
            check_round_trip(tool, parts, work, prefix, part_mb)
            for i, part in enumerate(parts, 1):
                name = f"dex-model-{i}"
                summary = f"Part {i} of {len(parts)} of the dex model; install dex-model."
                wheels.append(
                    write_wheel(
                        staging, name, version, {f"dex_model/{part.name}": part}, summary, []
                    )
                )
                size, digest = part.stat().st_size, sha256(part)
                parts_info.append(
                    {"package": name, "file": part.name, "size": size, "sha256": digest}
                )
        else:
            files["dex_model/dex.gguf"] = gguf
        files["dex_model/manifest.json"] = work / "manifest.json"
        files["dex_model/manifest.json"].write_text(json.dumps(manifest, indent=2) + "\n")
        requires = [f"{p['package']}=={version}" for p in parts_info]
        summary = "The model that dex runs, a fine-tuned Qwen2.5-Coder-0.5B GGUF."
        wheels.append(write_wheel(staging, "dex-model", version, files, summary, requires))
        if too_big := [
            f"{w.name} ({w.stat().st_size})" for w in wheels if w.stat().st_size >= max_wheel_bytes
        ]:
            raise PackageError(
                f"wheels at or over {max_wheel_bytes} bytes: {', '.join(too_big)}."
                " A part holding one tensor larger than the limit can't be split further:"
                " quantize that tensor smaller, or ship --single once PyPI raises the limit."
            )
        wheels = [w.replace(out / w.name) for w in wheels]
    return wheels


def main(argv: list[str] | None = None) -> int:
    """Build the wheels from the command line."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--gguf", type=Path, required=True, help="the quantized model")
    ap.add_argument("--version", required=True, help="dex-model version, e.g. 0.1.0")
    ap.add_argument("--quant", required=True, help="its quantization, e.g. Q4_K_M")
    ap.add_argument("--out", type=Path, required=True, help="directory for the wheels")
    ap.add_argument("--single", action="store_true", help="one wheel holding dex.gguf, no parts")
    ap.add_argument("--gguf-split", help="llama-gguf-split (default: $LLAMA_GGUF_SPLIT or PATH)")
    ap.add_argument("--part-mb", type=int, default=PART_MB, help="most MB (10**6) per part")
    ap.add_argument(
        "--max-wheel-mib",
        type=int,
        default=PYPI_LIMIT_MIB,
        help="PyPI file limit; above the default only with --single",
    )
    ap.add_argument(
        "--allow-embedding-type",
        metavar="TYPE",
        action="append",
        help=f"accept this token_embd type instead of {RELEASE_EMBEDDING}, for a file that"
        " passed the release gate itself",
    )
    args = ap.parse_args(argv)
    allow = args.allow_embedding_type or [None]
    if len(allow) > 1:
        ap.error("--allow-embedding-type may be given only once")
    tool = None
    if not args.single:
        tool = (
            args.gguf_split
            or os.environ.get("LLAMA_GGUF_SPLIT")
            or shutil.which("llama-gguf-split")
        )
        if not tool:
            ap.error("llama-gguf-split not found: build llama.cpp and pass --gguf-split")
    try:
        wheels = build(
            args.gguf,
            args.version,
            args.quant,
            args.out,
            tool=tool,
            part_mb=args.part_mb,
            max_wheel_bytes=args.max_wheel_mib * MIB,
            allow_embedding=allow[0],
        )
    except (PackageError, subprocess.CalledProcessError, OSError) as e:
        print(f"package_model: {e}", file=sys.stderr)
        return 1
    for w in wheels:
        print(w)
    return 0


if __name__ == "__main__":
    sys.exit(main())
