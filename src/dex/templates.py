"""The template bodies the shipped model was trained on, for the unknown-template warning.

``templates.txt`` is written by ``python training/nl2sh.py bodies`` at the commit the
model was trained on (see docs/releasing-the-model.md). cli imports this module only after
the model has answered, so reading the list costs nothing before generation.
"""

from __future__ import annotations

import functools
import os

_FILE = os.path.join(os.path.dirname(__file__), "templates.txt")


@functools.cache
def bodies() -> frozenset[str]:
    """Return the shipped template bodies, read once per process; empty if absent or unreadable."""
    try:
        with open(_FILE, encoding="utf-8") as f:
            return frozenset(f.read().splitlines())
    except (OSError, UnicodeDecodeError):  # missing or unreadable: no warning, no traceback
        return frozenset()


def unknown(body: str) -> bool:
    """Whether a list ships and ``body`` isn't in it."""
    known = bodies()
    return bool(known) and body not in known
