r"""Package a dex GGUF as wheels for PyPI: the ``dex-model`` wheel and, when split, its parts.

Split (the default, for PyPI's 100 MiB file limit): llama.cpp's ``llama-gguf-split`` cuts the
GGUF at tensor boundaries into ``dex-<version>-0000k-of-0000N.gguf``, each part goes into its
own wheel ``dex-model-k``, and the ``dex-model`` wheel pins every part exactly and carries
``dex_model/manifest.json``. All wheels install into the one ``dex_model`` directory, with no
file in two wheels, so llama.cpp finds the parts next to each other. Single (``--single``,
once PyPI has raised the file limit): the ``dex-model`` wheel holds ``dex_model/dex.gguf``.

The wheels are reproducible: the same GGUF and version give byte-identical files. Wheels
only, never an sdist. Standard library only::

    uv run python training/package/package_model.py --gguf training/outputs/dex.gguf \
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
import subprocess  # nosec B404
import sys
import tempfile
import zipfile
from pathlib import Path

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


class PackageError(Exception):
    """The model can't be packaged as asked."""


def sha256(path: Path) -> str:
    """Return the hex SHA-256 of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(MIB):
            digest.update(chunk)
    return digest.hexdigest()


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

    Raises:
        PackageError: A bad version, quant or limit, or a wheel at or over the limit. A
            failed build leaves ``out`` as it was.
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
    out.mkdir(parents=True, exist_ok=True)
    parts_info: list[dict[str, object]] = []
    manifest: dict[str, object] = {
        "schema": 1,
        "model_version": version,
        "quant": quant,
        "layout": "split" if tool else "single",
        "gguf": {"size": gguf.stat().st_size, "sha256": sha256(gguf)},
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
    args = ap.parse_args(argv)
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
        )
    except (PackageError, subprocess.CalledProcessError, OSError) as e:
        print(f"package_model: {e}", file=sys.stderr)
        return 1
    for w in wheels:
        print(w)
    return 0


if __name__ == "__main__":
    sys.exit(main())
