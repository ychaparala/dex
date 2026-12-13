"""Put a destructive line back into the one form dex was trained on for it.

``deletes.json`` lists every destructive template (its body and its variables), written by
``python training/nl2sh.py bodies`` at the commit the model was trained on, next to
``templates.txt``. :func:`fix` rebuilds a destructive line only when the line's own words
single out one of them and the only difference is one stray value after a boolean flag:
every other word must match the template's as written, quotes included, and the head's
assignments keep their order and text (docs/designs/deterministic-deletes.md). cli imports
this module only after the model has answered and the line looked destructive.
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
# One shell word as written, quotes kept: shlex would make '$DIR' and "$DIR" the same word.
_WORD = r"""(?:[^\s'"\\]|\\.|'[^']*'|"(?:[^"\\]|\\.)*")+"""
_WORDS = re.compile(rf"\s*(?:{_WORD}(?:\s+{_WORD})*)?\s*")
# The one word a rebuild may drop: a bare variable, "$NAME" or ${NAME}, as a boolean flag's value.
_STRAY = re.compile(r'("?)\$(\{)?([A-Z_][A-Z0-9_]*)(?(2)\})\1')
_ASSIGN = re.compile(rf"([A-Z][A-Z0-9_]*)={parse._VALUE}")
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


def _raw(text: str) -> list[str] | None:
    """The text's shell words exactly as written, or None when a quote is left open."""
    return re.findall(_WORD, text) if _WORDS.fullmatch(text) else None


def _stray(body: str, template: str) -> re.Match[str] | None:
    """The one word the body adds to the template as a boolean flag's value, if that is all.

    A boolean flag is one of the template's flags that ends the command or comes right
    before another flag. Every other word must match the template's as written.
    """
    words, t_words = _raw(body), _raw(template)
    if words is None or t_words is None or len(words) != len(t_words) + 1:
        return None
    i = next(
        (i for i, (w, t) in enumerate(zip(words, t_words, strict=False)) if w != t), len(t_words)
    )
    before, after = t_words[i - 1 : i], t_words[i : i + 1]
    boolean = bool(before) and before[0].startswith("-") and "=" not in before[0]
    boolean = boolean and all(w.startswith("-") for w in after)
    if not boolean or words[i + 1 :] != t_words[i:]:
        return None
    return _STRAY.fullmatch(words[i])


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
        The rebuilt line and the words it drops (the stray value and, when nothing else
        reads it, that value's assignment), or the line unchanged and an empty list.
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
    stray = _stray(body, template)
    if stray is None:
        return line, []
    head = parse._HEAD.match(line.strip())
    assigned = [(m[1], m[0]) for m in _ASSIGN.finditer(head[1])] if head else []
    name, others = stray[3], [a for n, a in assigned if n != stray[3]]
    # Drop the stray value's assignment only when NAME appears nowhere else on the line, as any
    # word at all: over-keeping is harmless, a missed read (${#V}, ${!V}, ${V[0]}) is not.
    rest = " ".join([*others, template])
    drop = not re.search(rf"(?<![A-Za-z0-9_]){name}(?![A-Za-z0-9_])", rest)
    kept = others if drop else [a for _, a in assigned]
    removed = [stray[0], *(a for n, a in assigned if n == name and drop)]
    set_names = {n for n, _ in assigned}
    kept += [f"{n}={_placeholder(n, d)}" for n, d in variables if n not in set_names]
    return (f"{' '.join(kept)} && {template}" if kept else template), removed
