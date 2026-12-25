"""The templates the shipped model was trained on.

``templates.txt`` holds their bodies, for the unknown-template warning. It is written by
``python training/nl2sh.py bodies`` at the commit the model was trained on (see
docs/releasing-the-model.md). A model that answers with template ids ships with ``templates.json``
from ``nl2sh.py table`` instead, which also holds what :mod:`dex.render` needs to write the line,
and the commands the prompt lists. In the written-out format cli imports this module only after the
model has answered, so reading the list costs nothing before generation.
"""

from __future__ import annotations

import functools
import json
import os

from dex import prompt

TYPE_CHECKING = False  # typing itself is a slow import (rule 7)
if TYPE_CHECKING:  # pragma: no cover
    from dex.render import Table

_FILE = os.path.join(os.path.dirname(__file__), "templates.txt")
TABLE = os.path.join(os.path.dirname(__file__), "templates.json")


class TableError(ValueError):
    """The template table is missing or unreadable."""


def load(path: str = "") -> tuple[Table, frozenset[str]]:
    """Read a template table (default: the shipped one).

    Returns:
        The templates an answer can name, and every trained body, free-text ones included.

    Raises:
        TableError: The file is missing or isn't a table.
    """
    from dex.render import KINDS

    try:
        with open(path or TABLE, encoding="utf-8") as f:
            data = json.load(f)
        table = {tid: (variables, body) for tid, (variables, body) in data["templates"].items()}
        lists = [data["free_text"], *(variables for variables, _ in table.values())]
        texts = [*data["free_text"], *(body for _, body in table.values())]
        slots = [v for variables, _ in table.values() for v in variables]
        names = [v[key] for v in slots for key in ("name", "default")]
        if not (
            all(isinstance(x, list) for x in lists)
            and all(isinstance(x, str) for x in (*texts, *names))
            and all(v["kind"] in KINDS for v in slots)
        ):
            raise TypeError
        return table, frozenset(texts)
    except (OSError, ValueError, LookupError, TypeError, AttributeError, RecursionError) as e:
        raise TableError(
            f"dex's template table can't be read ({type(e).__name__}); reinstall dex-cli"
        ) from None


@functools.cache
def bodies() -> frozenset[str]:
    """Return the shipped template bodies, read once per process; empty if absent or unreadable."""
    try:
        if prompt.STRUCTURED:
            return load()[1]
        with open(_FILE, encoding="utf-8") as f:
            return frozenset(f.read().splitlines())
    except (OSError, ValueError):  # missing or unreadable: no warning, no traceback
        return frozenset()


def unknown(body: str) -> bool:
    """Whether a list ships and ``body`` isn't in it."""
    known = bodies()
    return bool(known) and body not in known
