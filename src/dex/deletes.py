"""Put a destructive line back into the one form dex was trained on for it.

``deletes.json`` lists every destructive template (its body and its variables), written by
``python training/nl2sh.py bodies`` at the commit the model was trained on, next to
``templates.txt``. :func:`fix` rebuilds a destructive line only when the line's own words
single out one of them and the rebuild only removes what the model added: no flag is
added, no literal is dropped, the template's variables keep their order and every value
stays the model's (docs/designs/deterministic-deletes.md). cli imports this module only
after the model has answered and the line looked destructive.
"""

from __future__ import annotations

import functools
import json
import os
import re
import shlex
from collections import defaultdict

from dex import parse, safety, templates

_FILE = os.path.join(os.path.dirname(__file__), "deletes.json")
# Rules for a redirect, tee or the user's environment say nothing about which delete it is.
_GENERIC = frozenset({"redirect", "tee"})
_FLAG = re.compile(r"-{1,2}[A-Za-z][\w-]*")
_REF = re.compile(r"\$\{?([A-Z_][A-Z0-9_]*)")
_ASSIGN = re.compile(rf"([A-Z][A-Z0-9_]*)=({parse._VALUE})")
_PLACEHOLDER = re.compile(r"<[a-z0-9-]+>")

Template = tuple[str, tuple[tuple[str, str], ...]]  # body, (name, default) per variable


def _words(text: str) -> list[str] | None:
    try:
        return shlex.split(text)
    except ValueError:
        return None


def _first_command(body: str) -> str:
    """Text up to the first unquoted ``|``, ``;``, ``&&`` or ``||``, as nl2sh splits it."""
    quote, i, escaped = "", 0, False
    while i < len(body):
        c = body[i]
        if escaped:
            escaped = False
        elif c == "\\" and quote != "'":
            escaped = True
        elif quote:
            if c == quote:
                quote = ""
        elif c in "'\"":
            quote = c
        elif c in "|;" or body.startswith("&&", i):
            return body[:i].strip()
        i += 1
    return body.strip()


def path(body: str) -> tuple[str, ...]:
    """The command's words before its first option, variable, ``=``, path or dotted word."""
    out: list[str] = []
    for w in _words(_first_command(body)) or []:
        if w.startswith("-") or "$" in w or "/" in w or "=" in w or ("." in w and out):
            break
        out.append(w)
    return tuple(out)


def _rules(text: str) -> frozenset[str]:
    return frozenset(r for r in safety.check(text) if r not in _GENERIC)


def _parts(body: str) -> tuple[set[str], set[str], list[str]]:
    """The body's flags, its literal words and the variables it references, in order."""
    words = _words(body) or []
    flags = {m.group() for w in words if (m := _FLAG.match(w))}
    literals = {w for w in words if not _FLAG.match(w) and "$" not in w}
    return flags, literals, list(dict.fromkeys(_REF.findall(body)))


@functools.cache
def by_path() -> dict[tuple[str, ...], list[Template]]:
    """The shipped destructive templates by command path, read once; empty if unreadable."""
    try:
        with open(_FILE, encoding="utf-8") as f:
            rows = json.load(f)
        found = [(r["body"], tuple((n, d) for n, d in r["vars"])) for r in rows]
    except (OSError, ValueError, KeyError, TypeError):  # missing or malformed: no rebuild
        return {}
    out: dict[tuple[str, ...], list[Template]] = defaultdict(list)
    for t in found:
        out[path(t[0])].append(t)
    return dict(out)


def _placeholder(name: str, default: str) -> str:
    """The template's default when it is a placeholder, else ``<name>`` in kebab case."""
    return default if _PLACEHOLDER.fullmatch(default) else f"<{name.lower().replace('_', '-')}>"


def fix(line: str) -> tuple[str, list[str]]:
    """Return the line in its trained form and the words removed, or the line and ``[]``.

    Args:
        line: A parsed line that :func:`dex.safety.check` flagged.

    Returns:
        The rebuilt line and the words the model added that it drops, or the line
        unchanged and an empty list when the line is already trained or can't be
        matched to one delete without changing what it does.
    """
    body = parse.body(line)
    shipped = by_path()
    trained = body in templates.bodies() or any(t[0] == body for ts in shipped.values() for t in ts)
    if not shipped or trained:
        return line, []
    if _first_command(body) != body:
        return line, []
    found = shipped.get(path(body), [])
    if len(found) != 1:
        return line, []
    template, variables = found[0]
    rules = _rules(body)
    if not rules or rules != _rules(template):
        return line, []
    flags, literals, refs = _parts(body)
    t_flags, t_literals, t_refs = _parts(template)
    in_order = [r for r in refs if r in t_refs] == t_refs
    if not (t_flags <= flags and literals <= t_literals and in_order):
        return line, []
    head = parse._HEAD.match(line.strip())
    values = dict(_ASSIGN.findall(head.group(1))) if head else {}
    names = [n for n, _ in variables]
    assigned = " ".join(f"{n}={values.get(n) or _placeholder(n, d)}" for n, d in variables)
    rebuilt = f"{assigned} && {template}" if variables else template
    removed = [w for w in _words(body) or [] if w not in (_words(template) or [])]
    removed += [f"{n}={v}" for n, v in values.items() if n not in names]
    return rebuilt, removed
