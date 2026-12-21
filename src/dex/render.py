"""Turn a structured answer into the command line it stands for.

The model answers in one of three forms (docs/designs/structured-output.md and
docs/designs/template-shortlist.md)::

    @duckdb.parquet.head ["sales.parquet","20"]     a template id and its values, in order
    !df -h /                                        a command written out
    ?                                               no command

Code writes the line of the first form from a table of templates, quoting each value the way
the training data does. An answer that doesn't fit the form exactly is refused: nothing is
filled in, and its text is never returned as a command.

A value may only fill its blank: it must not change which program, host, endpoint, file source (a
local file read or written through a ``file://`` style prefix, not an ``s3://`` path given where a
path goes) or kind of statement the template names. A value that is merely odd is fine, because the
user reads the line before running it and :mod:`dex.safety` still checks it.

``training/nl2sh.py`` builds its commands with the same :func:`quote` and :func:`assemble`.
"""

from __future__ import annotations

import json
import re

TYPE_CHECKING = False  # typing itself is a slow import (rule 7)
if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Collection

# Whether to accept a real template id that wasn't in the prompt's list. Run 8's pilot decides
# (docs/designs/template-shortlist.md, Design 4).
ACCEPT_UNLISTED = False

PLACEHOLDER = re.compile(r"^<([a-z0-9][a-z0-9-]*)>$")
SAFE = re.compile(r"^[A-Za-z0-9_./:@%+,=-]+$")
# Control characters, line breaks, lone surrogates (they can't be printed) and characters that are
# invisible or turn the text around, so the line would read differently from what runs.
_UNREADABLE = re.compile(
    "[\x00-\x1f\x7f-\x9f\xad\u061c\u180e\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff"
    "\ud800-\udfff\U000e0000-\U000e007f]"
)
_PLACEHOLDER = "<[a-z0-9]+(?:-[a-z0-9]+)*>"
# An argument that starts this way is an option, or has curl or the AWS CLI use a local file.
_ARG = r"(?!-|(?i:fileb?:/))"
_NAME = rf"{_PLACEHOLDER}|[A-Za-z0-9_./:@%+~-]"
_FIELD = rf"(?:{_PLACEHOLDER}|[A-Za-z0-9_.-]|\[[0-9]*\])"
_SQL = (
    r"[\s(]*(?i:select|with|insert|update|delete|merge|create|alter|drop|truncate|show|describe|desc"
    r"|explain|use|set|copy|grant|revoke|vacuum|msck|summarize|analyze|optimize|refresh|values)\b"
)
# How a template's body uses a variable -> what its value may look like besides a <placeholder>.
KINDS = {
    # a whole argument: any text, but not find's lone ! or (
    "shell": re.compile(rf"{_ARG}(?![!(]$).+"),
    # a whole argument that is SQL: any statements, each starting with a keyword, so never a client
    # command (.shell, \!). No comment, and no \ outside quotes or before a quote: clients
    # disagree about where those end.
    "query": re.compile(
        rf"""{_SQL}(?:[^'"\\;#/-]|-(?!-)|/(?!\*)|;(?=\s*(?:;|$)|{_SQL})"""
        r"""|'(?:[^'\\]|\\[^'"])*'|"(?:[^"\\]|\\[^'"])*")*"""
    ),
    # part of a longer word: one plain name or path, and no -- (a SQL comment)
    "name": re.compile(rf"{_ARG}(?!.*--)(?:{_NAME})+"),
    # a name that may hold = and *: an s3:// key or a glob
    "path": re.compile(rf"{_ARG}(?!.*--)(?:{_NAME}|[=*])+"),
    # one part of a URL, or a bucket: it can't end the host or change the endpoint
    "segment": re.compile(rf"(?!-|\.\.?$)(?:{_PLACEHOLDER}|[A-Za-z0-9_.~-])+"),
    # a segment that may hold : and +, as Airflow's run ids do
    "run_id": re.compile(rf"(?!-|\.\.?$)(?:{_PLACEHOLDER}|[A-Za-z0-9_.~:+-])+"),
    # a jq or yq path, .spec.containers[0].image, and the rest of one after the body's own dot
    "jq": re.compile(rf"(?!.*\.\.)\.{_FIELD}*"),
    "field": re.compile(rf"(?![.-]|.*\.\.){_FIELD}+"),
    # all of a '...' SQL string, and all of a "..." string in JSON or yq
    "file": re.compile(rf"""{_ARG}[^'"\\]+"""),
    "string": re.compile(r'[^"\\]+'),
    "number": re.compile(r"[0-9]+(?:\.[0-9]+)?"),
}

# Template id -> its variables ({"name", "default", "kind"} each, in head order) and its body.
Table = dict[str, tuple[list[dict[str, str]], str]]


class RefusedError(ValueError):
    """The answer can't be used; the message says why and quotes none of the model's text."""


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
        return '"$HOME' + re.sub(r'(["\\$`])', r"\\\1", rest) + '"'
    if "'" not in v:
        return f"'{v}'"
    return '"' + re.sub(r'(["\\$`])', r"\\\1", v) + '"'


def assemble(vars_: list[dict[str, str]], values: dict[str, str], body: str) -> str:
    """Write the values-first line: each variable's quoted value, then ``&&`` and the body."""
    if not vars_:
        return body
    return " ".join(f"{v['name']}={quote(values[v['name']])}" for v in vars_) + " && " + body


def _check(var: dict[str, str], value: object) -> str:
    """Return the value if its slot takes it."""
    name, kind = var["name"], var["kind"]
    if not isinstance(value, str):
        raise RefusedError(f"the value of {name} isn't a string")
    if _UNREADABLE.search(value):
        raise RefusedError(f"the value of {name} holds unreadable characters")
    if not value:
        if var["default"]:
            raise RefusedError(f"the value of {name} is empty")
        return value
    if not KINDS[kind].fullmatch(value) and not re.fullmatch(_PLACEHOLDER, value):
        raise RefusedError(f"the value of {name} isn't a safe {kind}")
    return value


def render(
    text: str, table: Table, *, truncated: bool = False, listed: Collection[str] | None = None
) -> tuple[str | None, str]:
    """Read a tagged answer.

    Args:
        text: The model's raw text.
        table: The templates the model was trained on.
        truncated: Whether generation stopped at the token limit.
        listed: The ids the prompt listed; None when it had no list.

    Returns:
        The template's id and the line written from it, or None and the text after ``!``: one
        readable line, but still to be checked by :func:`dex.parse.parse` like any free text.

    Raises:
        RefusedError: The answer is ``?``, was cut off, has no tag, names a template that wasn't
            listed, or doesn't fit its form exactly.
    """
    if truncated:
        raise RefusedError("the answer was cut off")
    text = text.rstrip(" \n")
    if _UNREADABLE.search(text):
        raise RefusedError("the answer isn't one line of readable text")
    if text == "?":
        raise RefusedError("the model has no command for this")
    if not text.startswith(("@", "!")):
        raise RefusedError("the answer has no @ or ! tag and isn't ? alone")
    if text.startswith("!"):
        if not text[1:].strip():
            raise RefusedError("the answer holds no command")
        return None, text[1:]
    template_id, _, rest = text[1:].partition(" ")
    if template_id not in table:
        raise RefusedError("the template id is unknown")
    if listed is not None and template_id not in listed and not ACCEPT_UNLISTED:
        raise RefusedError("the template id wasn't listed")
    try:
        values = json.loads(rest)
    except (ValueError, RecursionError):
        raise RefusedError("the values aren't one JSON array") from None
    if not isinstance(values, list):
        raise RefusedError("the values aren't one JSON array")
    variables, body = table[template_id]
    if len(values) != len(variables):
        raise RefusedError(f"the template takes {len(variables)} values, not {len(values)}")
    checked = {v["name"]: _check(v, value) for v, value in zip(variables, values, strict=True)}
    return template_id, assemble(variables, checked, body)
