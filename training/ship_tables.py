#!/usr/bin/env python3
"""Write the command tables dex ships, from a folder of generated ones.

    python ship_tables.py TABLES

TABLES holds onboard.py's ``<tool>.json`` files. Only the fields that dex.table reads are kept, so
none of the CLIs' own help text gets into git or the package.
"""

from __future__ import annotations

import json
import sys
import zlib
from pathlib import Path
from typing import Any

from dex import table

COMMAND = ("apart", "flags_first", "destructive")
PART = (
    "kind", "write", "type", "choices", "needed", "repeats", "order", "early", "together", "omit",
    "raw", "destructive",
)  # fmt: skip


def slim(full: dict[str, Any]) -> dict[str, Any]:
    """The table with the fields dex reads and no others."""

    def parts(group: dict[str, Any]) -> dict[str, Any]:
        return {name: {k: part[k] for k in PART if k in part} for name, part in group.items()}

    entries = {
        command: {k: entry[k] for k in COMMAND if k in entry} | {"parts": parts(entry["parts"])}
        for command, entry in full["entries"].items()
    }
    return {"options": parts(full["options"]), "apart": full["apart"], "entries": entries}


def main() -> None:
    """Replace the shipped tables and the map from each program to its table."""
    if len(sys.argv) != 2 or not (sources := sorted(Path(sys.argv[1]).glob("*.json"))):
        sys.exit("usage: python ship_tables.py TABLES, a folder with onboard.py's tables")
    tables = {path.stem: slim(json.loads(path.read_text("utf-8"))) for path in sources}
    programs: dict[str, str] = {}
    for name, slimmed in tables.items():
        for program in {command.split()[0]: None for command in slimmed["entries"]}:
            if programs.setdefault(program, name) != name:
                sys.exit(f"{program} is in two tables: {programs[program]} and {name}")
    folder = Path(table.TABLES)
    folder.mkdir(exist_ok=True)
    for old in folder.glob("*.json.z"):
        old.unlink()
    files = {folder / f"{name}.json.z": data for name, data in tables.items()}
    for path, data in {**files, Path(table.PROGRAMS): programs}.items():
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        path.write_bytes(zlib.compress(text.encode(), 9))
    size = sum(path.stat().st_size for path in files)
    print(f"{len(tables)} tables, {len(programs)} programs, {size:,} bytes -> {folder}")


if __name__ == "__main__":
    main()
