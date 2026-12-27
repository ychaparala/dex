"""Quote values and write them in front of the command that uses them.

:mod:`dex.table` and the training code both write their lines with this module.
"""

from __future__ import annotations

import re

PLACEHOLDER = re.compile(r"^<([a-z0-9][a-z0-9-]*)>$")
SAFE = re.compile(r"^[A-Za-z0-9_./:@%+,=-]+$")
# Control characters, line breaks, lone surrogates (they can't be printed) and characters that are
# invisible or turn the text around, so the line would read differently from what runs.
UNREADABLE = re.compile(
    r"[\x00-\x1f\x7f-\x9f\xad\u061c\u180e\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff"
    r"\ud800-\udfff\U000e0000-\U000e007f]"
)


def inside(text: str) -> str:
    """Write text for the inside of double quotes, in bash and zsh, at a prompt or in a script."""
    text = re.sub(r'(["\\$`])', r"\\\1", text)
    # At a prompt ! recalls an older command, except before a space or =. A backslash would stay in
    # the text, so it goes into single quotes.
    return re.sub(r"!(?![ =])", """"'!'\"""", text)


def quote(v: str) -> str:
    """Shell-quote a var value.

    <placeholders> stay bare so they stand out, but they don't reliably stop the line: bash reads
    them as redirects, so `FILE=<file> LIMIT=10 && cmd` runs if a file named `file` exists. dex
    never runs a line itself and puts the cursor on the first placeholder instead (see README.md).

    A leading ~ only expands outside quotes, so ~/path stays bare when the rest is safe (bash and
    zsh expand ~ right after the = of an assignment) and becomes "$HOME/path" otherwise.
    """
    v = str(v)
    if PLACEHOLDER.match(v) or SAFE.match(v):
        return v
    if v == "~" or v.startswith("~/"):
        rest = v[1:]
        if not rest or SAFE.match(rest):
            return v
        return f'"$HOME{inside(rest)}"'
    if "'" not in v:
        return f"'{v}'"
    return f'"{inside(v)}"'


def assemble(vars_: list[dict[str, str]], values: dict[str, str], body: str) -> str:
    """Write the values-first line: each variable's quoted value, then ``&&`` and the body."""
    if not vars_:
        return body
    return " ".join(f"{v['name']}={quote(values[v['name']])}" for v in vars_) + " && " + body
