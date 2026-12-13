"""Turn the model's text into one clean, editable command line.

The expected shape is values first, then the command::

    FILE=data.parquet LIMIT=20 && duckdb -c "select * from '$FILE' limit $LIMIT" | less -S

The line itself is returned unchanged. Parsing only rejects output that would be
unsafe or broken to put on a prompt, and finds the names the line would set in the
user's shell, for the shell-variable check in :mod:`dex.safety`.
"""

from __future__ import annotations

import re
import shlex

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?==)")
# ${NAME...} (group 1, group 2 set when it brings a default or alternate value) or $NAME (group 3).
# The match stops after the operator so the scan reads on into the value, in one pass.
_REFERENCE = re.compile(
    r"\{([A-Za-z_][A-Za-z0-9_]*)(?:(:?[-=?+])|[^}]*\}?)|([A-Za-z_][A-Za-z0-9_]*)"
)
# Copied verbatim from training/nl2sh.py (_VALUE and parse_line); a test keeps them equal.
_VALUE = r"""(?:'[^']*'|"(?:[^"\\]|\\.)*"|[^\s'"]\S*)"""
_HEAD = re.compile(rf"^((?:[A-Z][A-Z0-9_]*={_VALUE}\s+)+)&&\s*(.*)$")
_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f-\x9f]")
# Commands that set a variable in the shell itself rather than for one command.
_DECLARE = frozenset({"export", "declare", "typeset", "readonly", "local", "integer", "float"})
_PROMPT_MARKERS = ("$ ", "% ")


class ParseError(ValueError):
    """The model's text holds no usable command."""


class Answer:
    """A checked command line (a plain class: importing ``typing`` costs startup time).

    Attributes:
        line: The command, exactly as it is shown to the user.
        assigned: Names the line sets in the shell itself, in order: bare ``VAR=value``
            commands anywhere in the line and names after ``export`` and the like.
            ``VAR=value cmd`` sets VAR for one command only and isn't listed.
    """

    __slots__ = ("assigned", "line")

    def __init__(self, line: str, assigned: tuple[str, ...]) -> None:
        """Make an answer."""
        self.line, self.assigned = line, assigned


def clean(text: str) -> str:
    """Return the first line of the text that isn't a code fence, without prompt markers.

    Args:
        text: The model's raw text.

    Returns:
        One line, possibly empty.
    """
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("```"):
            continue
        for marker in _PROMPT_MARKERS:
            if line.startswith(marker):
                line = line[len(marker) :].lstrip()
        if len(line) > 1 and line[0] == line[-1] == "`" and line.count("`") == 2:
            line = line[1:-1].strip()
        return line
    return ""


def assignments(line: str) -> tuple[list[str], bool]:
    """Return the names a line sets in the shell, and whether it runs any command.

    The line is split into simple commands at ``&&``, ``||``, ``;``, ``|`` and ``&``.
    A command made only of ``NAME=value`` words sets those names in the shell; so does
    ``export NAME=value``.

    Raises:
        ValueError: The line doesn't tokenize as shell (unbalanced quotes).
    """
    names: list[str] = []
    runs = False
    for command in _commands(line):
        found = [m.group() for w in command if (m := _NAME.match(w))]
        if len(found) == len(command):
            names.extend(found)
        else:
            runs = True
            if command[0] in _DECLARE:
                names.extend(m.group() for w in command[1:] if (m := _NAME.match(w)))
    return names, runs


def _commands(line: str) -> list[list[str]]:
    """Split a line into simple commands at ``&&``, ``||``, ``;``, ``|``, ``&`` and parentheses.

    Raises:
        ValueError: The line doesn't tokenize as shell (unbalanced quotes).
    """
    lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    commands: list[list[str]] = []
    command: list[str] = []
    for token in [*lexer, ";"]:
        if token and set(token) <= set(";&|()"):
            if command:
                commands.append(command)
            command = []
        else:
            command.append(token)
    return commands


def references(line: str) -> list[str]:
    r"""Return the variable names the shell would expand in a line, in order, without running it.

    Text in single quotes, ``$'...'``, an escaped ``\$`` and special parameters (``$1``, ``$@``,
    ``$$``) expand nothing. ``${NAME:-word}`` and the other forms that bring their own value
    (``-``, ``=``, ``?``, ``+``, with or without ``:``) aren't counted, but the names in that
    value are. Single quotes inside
    double quotes are plain text, so ``"... '$FILE' ..."`` does expand ``FILE``.

    shortcut: quotes inside ``$(...)`` or backticks that sit in double quotes are read as the
    outer quoting; track nesting if a real answer needs it.
    """
    names: list[str] = []
    i, n, quote = 0, len(line), ""
    while i < n:
        c = line[i]
        if quote == "'":
            quote = "" if c == "'" else quote
        elif c == "\\":
            i += 1
        elif c == "'" and not quote:
            quote = "'"
        elif c == '"':
            quote = "" if quote else '"'
        elif c == "$" and i + 1 < n:
            nxt = line[i + 1]
            if nxt == "'" and not quote:  # $'...' allows \' inside
                i += 2
                while i < n and line[i] != "'":
                    i += 2 if line[i] == "\\" else 1
            elif nxt in "$?#@*!-0123456789":
                i += 1
            elif m := _REFERENCE.match(line, i + 1):
                if not m[2]:
                    names.append(m[1] or m[3])
                i = m.end() - 1  # after an operator, ${X:-$Y} still expands Y
        i += 1
    return names


# Names the shell sets itself, exported or not, so a line may expand them without setting them.
SHELL_PARAMS = frozenset(
    {
        "RANDOM",
        "UID",
        "EUID",
        "PPID",
        "LINENO",
        "SECONDS",
        "HOSTNAME",
        "OSTYPE",
        "EPOCHSECONDS",
        "EPOCHREALTIME",
        "BASHPID",
        "SHLVL",
        "PWD",
        "OLDPWD",
        "HOME",
        "IFS",
        "REPLY",
        "BASH_VERSION",
        "ZSH_VERSION",
    }
)
_LEADING = frozenset({"while", "until", "do", "then", "else", "if", "elif", "!", "{", "time"})
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.S)


def unset_references(line: str, allowed: frozenset[str] | set[str] = frozenset()) -> list[str]:
    """Return the names a line expands but never sets, each once, in order.

    A name counts as set when the line assigns it in the shell (``NAME=value &&`` up front,
    a bare ``NAME=value`` command, ``export NAME=...``) or loops over it (``for NAME in``,
    ``read NAME``). Names in ``allowed`` are environment variables the user is expected to have.
    A line that doesn't tokenize still has its references checked, against ``allowed`` only.
    """
    # The head is read with the training data's regex: shlex splits a <placeholder> value apart.
    head = _HEAD.match(line.strip())
    set_names = set(re.findall(rf"([A-Z][A-Z0-9_]*)={_VALUE}", head[1])) if head else set()
    try:
        commands = _commands(line)
        set_names.update(assignments(line)[0])
    except ValueError:
        commands = []
    for command in commands:
        # Skip the keywords and NAME=value words that can come before `read` or `for`:
        # `while IFS= read -r line`, `do for f in ...`.
        words = list(command)
        while words and (words[0] in _LEADING or _ASSIGNMENT.fullmatch(words[0])):
            words.pop(0)
        if words[:1] in (["for"], ["select"]) and len(words) > 1:
            set_names.add(words[1])
        elif words[:1] == ["read"]:
            set_names.update(w for w in words[1:] if not w.startswith("-"))
    return [
        name
        for name in dict.fromkeys(references(line))
        if name not in set_names and name not in allowed
    ]


def body(line: str) -> str:
    """Return the line without its ``VAR=value ... &&`` head, as the training data splits it.

    This is ``parse_line`` in ``training/nl2sh.py``, with its regex copied verbatim: the
    head is one or more upper-case ``NAME=value`` words, each followed by whitespace, then
    ``&&``. Otherwise the whole line is the body.
    """
    m = _HEAD.match(line.strip())
    return m.group(2).strip() if m else line.strip()


def parse(text: str, *, truncated: bool = False) -> Answer:
    """Check the model's text and return the command line.

    Args:
        text: The model's raw text.
        truncated: Whether generation stopped at the token limit.

    Returns:
        The line and the names it assigns up front.

    Raises:
        ParseError: The answer was cut off, holds control characters, has
            unbalanced quotes or a trailing backslash, or holds no command.
    """
    if truncated:
        raise ParseError("the answer was cut off")
    line = clean(text)
    if not line:
        raise ParseError("the model returned no command")
    if _CONTROL.search(line):
        raise ParseError("the answer holds control characters")
    try:
        shlex.split(line)
        names, runs = assignments(line)
    except ValueError as e:
        raise ParseError(f"the answer isn't a complete command ({e})") from None
    if not runs:
        raise ParseError("the answer sets values but runs no command")
    return Answer(line, tuple(dict.fromkeys(names)))
