"""Flag commands that delete, drop, terminate or overwrite things.

This is a denylist, so it warns rather than blocks: the command still goes on the
prompt for the user to read, but dex prints a warning and exits with code 3. False
positives are acceptable and a missed destructive command is not, so the rules lean
broad. Rules match anywhere in the line, including SQL inside quotes and commands
inside ``bash -c '...'`` or ``ssh host "..."``. They also run on the line with its
up-front values substituted, so ``REPLICAS=0 && kubectl scale --replicas="$REPLICAS"``
is caught like ``--replicas=0``.

A denylist can't see through obfuscation such as ``$(echo rm)``. Keeping
attacker-chosen text out of the prompt (see :mod:`dex.context`) is the defence there.
Add a rule here when you add a CLI with its own destructive verbs.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable, Iterable, Mapping
from functools import lru_cache

# A command word starts the line or follows a separator, a quote, sudo, env or a path.
_START = r"(?:^|[\s;&|(`\"'])(?:sudo\s+|command\s+|exec\s+|env\s+)*(?:\\|/[\w./-]*/)?"
_SQL_OBJECTS = (
    "table|view|schema|database|warehouse|stage|stream|task|pipe|user|role|index"
    "|catalog|volume|function|procedure|integration|share|materialized|column|partition"
)
_VERBS = "delete|destroy|terminate|purge|deregister|uninstall|wipe|remove|drop|cancel|abort|stop"
# The rest of one command: options may sit between command words (`rclone --config c rmdirs`).
# Escapes and quoted | ; & don't end it; an unterminated quote does. A continuation leaves
# its newline available to the whitespace before a command word. Each alternative starts
# with a different character, so there is one way to match. A rule keeps its adjacent form first and
# adds the _ARGS form as an alternative. Use _ARGS once per pattern, or in lookaheads: two in a
# row backtrack in cubic time. A $(...) or `...` is skipped as one argument, so a | ; & inside it
# doesn't end the scan; an unclosed one is read on as plain text. The atomic groups keep one way
# to match.
# shortcut: $(...) nests two deep, so a | ; & three substitutions deep still ends the scan,
# upgrade when a real command needs it.
_ARGS = (
    r"""(?:\\(?:[^\n]|(?=\n))|[^|;&"'\\$`]|(?>\$\((?:[^()]|\([^()]*\))*\)|\$)|(?>`[^`]*`|`)"""
    r"""|"(?:[^"\\]|\\.)*"|'[^']*')*"""
)
_REMOVE_SUBCOMMANDS = (
    r"aws\s+s3\s+(?:rm|rb)"
    rf"|aws\b{_ARGS}\ss3\s+(?:rm|rb)"
    r"|gsutil\s+(?:-m\s+)?rm"
    r"|gcloud\s+storage\s+rm"
    r"|azcopy\s+(?:rm|remove)"
    r"|databricks\s+(?:fs|workspace)\s+(?:rm|delete)"
    r"|docker\s+(?:(?:container|image|volume|network|system|builder|buildx)\s+)?(?:rm|rmi|prune)"
    rf"|docker\b{_ARGS}\s(?:(?:container|image|volume|network|system|builder|buildx)\s+)?"
    r"(?:rm|rmi|prune)"
    r"|snow\s+stage\s+remove"
)

# Download-then-run, shells fed from a download, and rsync deletes are checked on shell
# words rather than with regexes: a lookahead that captures a file name and looks for it
# again rescans the line from every curl and turns quadratic or worse. _lex reads a line
# once, left to right. It keeps quoting (so "my data.json" is one word), splits commands
# at ; & | ( ) and newlines, and sets aside redirections, here-documents and here-strings.
# Only text that runs is read again as commands: $(...), `...` and <(...) bodies, the
# string of sh -c, eval, su -c and ssh host, and a here-document a shell reads. Quoted
# text that is only data (printf '...', echo, cat <<'EOF') is never a command.
_TOKEN = re.compile(
    r"(?P<space>[^\S\n]+)"
    r"|(?P<bare>[^\s;&|()<>'\"\\$`]+)"
    r"|(?P<sep>[;&|()\n][;&|()\s]*)"
    r"|(?P<single>'[^']*'?)"
    r"|(?P<dquote>\")"
    r"|(?P<cont>\\\n)"
    r"|(?P<esc>\\.?)"
    r"|(?P<csub>\$\()"
    r"|(?P<tick>`)"
    r"|(?P<herestr>\d*<<<)"
    r"|(?P<heredoc>\d*<<-?)"
    r"|(?P<psub>[<>]\()"
    r"|(?P<dup>\d*[<>]&(?:\d+-?|-))"
    r"|(?P<redir>\d*(?:&>>?|>>|>\||<>|[<>]&?))"
    r"|(?P<dollar>\$)",
    re.S,
)
# Inside double quotes: text up to a closing quote or a substitution.
_DQUOTE_TEXT = re.compile(r"""(?:[^"\\$`]|\\.|\$(?!\())*""", re.S)
_DQUOTE_ESCAPE = re.compile(r"""\\([\\"$`\n])""")
# Inside $(...) or <(...): the characters that stop a scan for the close, and how to skip
# the quoted text or escape each one starts.
_PAREN_STOP = re.compile(r"""[)'"\\`]""")
_PAREN_SKIP = {
    "'": re.compile(r"[^']*'?"),
    '"': re.compile(r"""(?:[^"\\]|\\.)*"?""", re.S),
    "`": re.compile(r"(?:[^`\\]|\\.)*`?", re.S),
    "\\": re.compile(r".?", re.S),
}
_TICK_BODY = re.compile(r"(?:[^`\\]|\\.)*", re.S)
# Substitutions an unquoted here-document still expands.
_BODY_SUBST = re.compile(r"\\.|\$\(|`", re.S)
_DOT_SLASHES = re.compile(r"(?:\./)*")
_NESTING = 3


# Small classes rather than NamedTuple: importing typing is too slow for the request path.
class _Command:
    """One command of a line.

    Its words, the substitution bodies it runs ($(...), `...`, <(...)), the
    here-documents and here-strings on its input, its < redirection targets, and the
    words that are unquoted <(...) (a quoted '<(...)' is a file name).
    """

    __slots__ = ("inputs", "psubs", "stdin", "subs", "words")

    def __init__(
        self,
        words: tuple[str, ...],
        subs: tuple[str, ...] = (),
        stdin: tuple[str, ...] = (),
        inputs: tuple[str, ...] = (),
        psubs: frozenset[str] = frozenset(),
    ) -> None:
        self.words = words
        self.subs = subs
        self.stdin = stdin
        self.inputs = inputs
        self.psubs = psubs


def _close(text: str, pos: int) -> int:
    """The index just past the ) that closes a ( before pos (or the end of the text)."""
    depth = 1
    while m := _PAREN_STOP.search(text, pos):
        depth += text.count("(", pos, m.start())  # openers in plain text, counted in bulk
        pos = m.end()
        if m[0] == ")":
            depth -= 1
            if not depth:
                return pos
        else:
            pos = _PAREN_SKIP[m[0]].match(text, pos).end()  # type: ignore[union-attr]
    return len(text)


def _inner(raw: str) -> str:
    """The body of a $(...), <(...) or `...` word."""
    body = raw[1:] if raw.startswith("`") else raw[2:]
    return body[:-1] if body.endswith(("`", ")")) else body


def _body_subs(body: str) -> list[str]:
    """The $(...) and `...` bodies an unquoted here-document expands.

    Each search resumes past the substitution it found, so an unclosed $( ends the scan
    instead of being rescanned from every later opener.
    """
    subs: list[str] = []
    pos = 0
    while m := _BODY_SUBST.search(body, pos):
        pos = m.end()
        if m[0] == "$(":
            pos = _close(body, pos)
            subs.append(_inner(body[m.start() : pos]))
        elif m[0] == "`":
            pos = _TICK_BODY.match(body, pos).end()  # type: ignore[union-attr]
            subs.append(body[m.end() : pos])
            pos += 1
    return subs


@lru_cache(maxsize=64)
def _lex(text: str) -> tuple[_Command, ...]:
    """Split a line into commands of unquoted words."""
    # Lists stay open until the end: a here-document body arrives after its command ends.
    commands: list[tuple[list[str], list[str], list[str], list[str], list[str]]] = []
    words: list[str] = []
    subs: list[str] = []
    stdin: list[str] = []
    inputs: list[str] = []
    psubs: list[str] = []
    word: list[str] = []
    started = quoted = False  # a word is open (even an empty quoted one); it has quoting
    target = ""  # what the next word is: a redirection target, a here-string, a delimiter
    heredocs: list[tuple[str, bool, bool, list[str], list[str]]] = []

    def end_word() -> None:
        nonlocal word, started, quoted, target
        if started:
            value = "".join(word)
            if target.startswith("heredoc"):
                # Any quoting in the delimiter means the body is taken literally.
                heredocs.append((value, quoted, target == "heredoc-", stdin, subs))
            elif target == "<<<":
                stdin.append(value)
            elif target == "<":
                inputs.append(value)
            elif not target:
                words.append(value)
            target = ""
        word, started, quoted = [], False, False

    def end_command() -> None:
        nonlocal words, subs, stdin, inputs, psubs
        end_word()
        if words or subs or stdin or inputs:
            commands.append((words, subs, stdin, inputs, psubs))
            words, subs, stdin, inputs, psubs = [], [], [], [], []

    pos, n = 0, len(text)
    while pos < n:
        m = _TOKEN.match(text, pos)
        if m is None:  # unreachable: every character matches an alternative
            break
        kind, token, pos = m.lastgroup, m[0], m.end()
        if kind == "bare" or kind == "dollar":
            word.append(token)
            started = True
        elif kind == "space":
            end_word()
        elif kind == "sep":
            end_command()
            if heredocs and "\n" in token:
                pos = _read_heredocs(text, m.start() + token.index("\n") + 1, heredocs)
        elif kind == "single":
            word.append(token[1:-1] if token.endswith("'") and len(token) > 1 else token[1:])
            started = quoted = True
        elif kind == "dquote":
            while pos < n:
                part = _DQUOTE_TEXT.match(text, pos)
                if part is None:  # unreachable: the pattern matches the empty string
                    break
                word.append(_DQUOTE_ESCAPE.sub(lambda e: "" if e[1] == "\n" else e[1], part[0]))
                pos = part.end()
                if pos >= n or text[pos] == '"':
                    pos += 1
                    break
                pos = _substitution(text, pos, word, subs)
            started = quoted = True
        elif kind == "esc":
            word.append(token[1:])
            started = quoted = True
        elif kind == "csub" or kind == "tick":
            pos = _substitution(text, m.start(), word, subs)
            started = True
        elif kind == "psub":
            end_word()
            pos = _close(text, pos)
            raw = text[m.start() : pos]
            subs.append(_inner(raw))
            psubs.append(raw)
            word.append(raw)
            started = True
            end_word()
        elif kind != "cont":  # a redirection: the next word is its target
            if started and not quoted and "".join(word).isdigit():
                word, started = [], False  # 2>file: the 2 is the redirection's
            end_word()
            if kind == "herestr":
                target = "<<<"
            elif kind == "heredoc":
                target = "heredoc-" if token.endswith("-") else "heredoc"
            elif kind == "redir":
                target = "<" if token.lstrip("0123456789") in ("<", "<&") else ">"
    end_command()
    return tuple(
        _Command(tuple(w), tuple(s), tuple(i), tuple(r), frozenset(p)) for w, s, i, r, p in commands
    )


def _substitution(text: str, start: int, word: list[str], subs: list[str]) -> int:
    """Add the $(...) or `...` at start to the word; return the index past it."""
    if text.startswith("`", start):
        end = _TICK_BODY.match(text, start + 1).end()  # type: ignore[union-attr]
        end = min(end + 1, len(text))
    else:
        end = _close(text, start + 2)
    raw = text[start:end]
    subs.append(_inner(raw))
    word.append(raw)
    return end


def _read_heredocs(
    text: str, pos: int, heredocs: list[tuple[str, bool, bool, list[str], list[str]]]
) -> int:
    """Read the pending here-document bodies from pos; return the index past them."""
    for delimiter, quoted, tabs, stdin, subs in heredocs:
        lines: list[str] = []
        while pos < len(text):
            end = text.find("\n", pos)
            end = len(text) if end < 0 else end
            line = text[pos:end]
            pos = end + 1
            if (line.lstrip("\t") if tabs else line) == delimiter:
                break
            lines.append(line)
        body = "\n".join(lines)
        stdin.append(body)
        if not quoted:
            subs.extend(_body_subs(body))
    heredocs.clear()
    return min(pos, len(text))


# Words that come before the command they run, with their options that take the next
# word as a value and how many operands they take before the command (timeout's duration).
_NONE: frozenset[str] = frozenset()
_LAUNCHERS: dict[str, tuple[frozenset[str], int]] = {
    "sudo": (frozenset({"-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U", "-T"}), 0),
    "doas": (frozenset({"-u", "-C"}), 0),
    "env": (frozenset({"-u", "-C", "-S", "--unset", "--chdir", "--split-string"}), 0),
    "nice": (frozenset({"-n", "--adjustment"}), 0),
    "timeout": (frozenset({"-s", "-k", "--signal", "--kill-after"}), 1),
    "xargs": (
        frozenset({"-a", "-d", "-E", "-I", "-L", "-n", "-P", "-s", "--arg-file", "--delimiter",
                   "--eof", "--max-args", "--max-chars", "--max-lines", "--max-procs",
                   "--replace"}),
        0,
    ),
    "exec": (frozenset({"-a"}), 0),
    **dict.fromkeys(
        ("command", "nohup", "time", "!", "{", "if", "then", "else", "elif", "while",
         "until", "do"),
        (_NONE, 0),
    ),
}  # fmt: skip
# watch runs its operands through sh -c; these of its options take a value.
_WATCH_VALUES = frozenset({"-n", "--interval", "-q", "--equexit"})
# find runs the words after these up to ; or +.
_FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
# Short options whose value follows (attached, or as the next word), and the output ones.
_CURL_VALUES = frozenset("AbcCdDeEFHKmoPQrtTuUwxXyYz")
_WGET_VALUES = frozenset("aABDeiIloOPQRtTUwX")
_SSH_VALUES = frozenset("BbcDEeFIiJLlmOopQRSWw")
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?")


class _Interpreter:
    """How an interpreter reads its options.

    What starts an option, the short-option letters and long options that give code in
    place of a script (-c, -e), and the options that take the next word as their value.
    """

    __slots__ = ("inline", "inline_options", "signs", "values")

    def __init__(
        self, signs: str, inline: str, inline_options: frozenset[str], values: frozenset[str]
    ) -> None:
        self.signs = signs
        self.inline = inline
        self.inline_options = inline_options
        self.values = values


_INTERPRETERS = {
    "shell": _Interpreter("-+", "c", frozenset(), frozenset({"--rcfile", "--init-file"})),
    "source": _Interpreter("", "", frozenset(), frozenset()),
    "python": _Interpreter(
        "-", "cm", frozenset(), frozenset({"-W", "-X", "-Q", "--check-hash-based-pycs"})
    ),
    "perl": _Interpreter("-", "eE", frozenset(), frozenset({"-I", "-M", "-m"})),
    "ruby": _Interpreter(
        "-",
        "e",
        frozenset(),
        frozenset({"-I", "-r", "-C", "-E", "--encoding", "--external-encoding",
                   "--internal-encoding", "--enable", "--disable"}),
    ),
    "node": _Interpreter(
        "-",
        "ep",
        frozenset({"--eval", "--print"}),
        frozenset({"-r", "--require", "--import", "--loader", "--experimental-loader",
                   "--input-type", "-C", "--conditions", "--title", "--env-file",
                   "--inspect-port", "--redirect-warnings", "--report-dir",
                   "--report-directory", "--report-filename", "--icu-data-dir",
                   "--openssl-config", "--tls-cipher-list", "--diagnostic-dir",
                   "--heapsnapshot-signal", "--watch-path", "--experimental-default-type"}),
    ),
}  # fmt: skip


class _Run:
    """How an interpreter invocation runs code.

    Its first operand (a script, or the code when inline), whether that is -c / -e code,
    and whether it reads its input (no script and no code).
    """

    __slots__ = ("inline", "operand", "reads_stdin")

    def __init__(self, operand: str, inline: bool, reads_stdin: bool) -> None:
        self.operand = operand
        self.inline = inline
        self.reads_stdin = reads_stdin


def _base(word: str) -> str:
    return word.rpartition("/")[2]


def _run(tool: str, args: tuple[str, ...]) -> _Run | None:
    """How an interpreter invocation runs code, or None if tool isn't one."""
    if tool in _SHELLS:
        kind = "shell"
    elif tool in ("source", "."):
        kind = "source"
    else:
        kind = "python" if _PYTHON.fullmatch(tool) else tool
    spec = _INTERPRETERS.get(kind)
    if spec is None:
        return None
    inline = stdin = False
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            i += 1
            break
        if len(arg) < 2 or arg[0] not in spec.signs:
            break
        i += 1
        if arg in spec.values:
            i += 1
        elif arg in spec.inline_options:
            inline = True
        elif arg.startswith("--"):
            continue
        else:
            letters = arg[1:]
            inline = inline or (arg[0] == "-" and any(c in spec.inline for c in letters))
            stdin = stdin or (kind == "shell" and "s" in letters)
            # bash -o errexit, -O extglob, +o posix: a set or shopt option name follows.
            i += kind == "shell" and ("o" in letters or "O" in letters)
    operand = args[i] if i < len(args) else ""
    return _Run(operand, inline, not inline and (stdin or operand in ("", "-")))


def _invocation(
    words: tuple[str, ...],
) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """Return the command word, its arguments and the words that run.

    The words that run are each launcher word, then the command word: a saved file can be
    any of them (`./sudo`), so being a launcher never hides a word from that check.
    """
    chain: list[str] = []
    i = 0
    while i < len(words):
        word = words[i]
        # Launcher names match in any case, bare or as a path (SUDO, /usr/bin/Env): on a
        # case-insensitive filesystem they run sudo and env.
        launcher = _LAUNCHERS.get(_base(word).lower())
        if launcher is not None:
            chain.append(word)
            values, operands = launcher
            i += 1
            while i < len(words) and words[i].startswith("-") and words[i] != "-":
                if words[i] == "--":
                    i += 1
                    break
                i += 2 if words[i] in values else 1
            i += operands
        elif _NAME.fullmatch(word):
            i += 1
        else:
            chain.append(word)
            return word, words[i + 1 :], tuple(chain)
    return "", (), tuple(chain)


class _Step:
    """A command that runs, with its command word, arguments and interpreter reading."""

    __slots__ = ("args", "chain", "command", "name", "run", "tool")

    def __init__(
        self,
        command: _Command,
        name: str,
        tool: str,
        args: tuple[str, ...],
        run: _Run | None,
        chain: tuple[str, ...],
    ) -> None:
        self.command = command
        self.name = name
        self.chain = chain
        self.tool = tool
        self.args = args
        self.run = run


def _executed(step: _Step) -> list[str | tuple[str, ...]]:
    """Command lines (or one command's words) a command runs, besides its substitutions."""
    tool, args, run = step.tool, step.args, step.run
    if tool in _SHELLS and run is not None:
        if run.inline:
            return [run.operand]
        return list(step.command.stdin) if run.reads_stdin else []
    if tool == "eval":
        return [" ".join(args)]
    if tool == "su":
        for i, arg in enumerate(args):
            if arg in ("-c", "--command") and i + 1 < len(args):
                return [args[i + 1]]
            if arg.startswith("--command="):
                return [arg.partition("=")[2]]
        return []
    if tool == "ssh":
        i = 0
        while i < len(args) and args[i].startswith("-"):
            i += 2 if len(args[i]) == 2 and args[i][1] in _SSH_VALUES else 1
        return [" ".join(args[i + 1 :])] if i + 1 < len(args) else []
    if tool == "watch":
        i = 0
        while i < len(args) and args[i].startswith("-"):
            i += 2 if args[i] in _WATCH_VALUES else 1
        return [" ".join(args[i:])] if i < len(args) else []
    if tool == "find":
        # One forward pass: an action runs to its ; or +, and the next starts after it, so
        # an -exec word inside an action's arguments is an argument, not another action.
        runs: list[str | tuple[str, ...]] = []
        start = None
        for i, arg in enumerate(args):
            if start is None:
                if arg in _FIND_EXEC:
                    start = i + 1
            elif arg in (";", "+"):
                runs.append(args[start:i])
                start = None
        if start is not None:
            runs.append(args[start:])
        return runs
    return []


@lru_cache(maxsize=64)
def _steps(text: str) -> tuple[_Step, ...]:
    """The commands that run, in order: substitutions, the command, what it runs."""
    steps: list[_Step] = []

    def walk(line: str | tuple[str, ...], depth: int) -> None:
        for command in _lex(line) if isinstance(line, str) else (_Command(line),):
            if depth < _NESTING:
                for sub in command.subs:
                    walk(sub, depth + 1)
            name, args, chain = _invocation(command.words)
            # Command words match case-insensitively: macOS's default filesystem is
            # case-insensitive, so Curl and BASH run curl and bash.
            tool = _base(name).lower()
            step = _Step(command, name, tool, args, _run(tool, args), chain)
            steps.append(step)
            if depth < _NESTING:
                for executed in _executed(step):
                    walk(executed, depth + 1)

    walk(text, 0)
    return tuple(steps)


def _plain(path: str) -> str:
    """Drop leading ./ so `./f` and `f` compare equal."""
    return path[_DOT_SLASHES.match(path).end() :]  # type: ignore[union-attr]


def _url_name(url: str) -> str:
    """The last segment of a URL's path, which curl -O saves under ('' if none)."""
    url = url.split("#", 1)[0].split("?", 1)[0]
    _, sep, rest = url.partition("://")
    _, slash, path = (rest if sep else url).partition("/")
    return path.rpartition("/")[2] if slash else ""


def _saved(tool: str, args: tuple[str, ...]) -> set[str]:
    """The files a curl or wget invocation writes."""
    curl = tool == "curl"
    values, output = (_CURL_VALUES, "o") if curl else (_WGET_VALUES, "O")
    long_output = "--output" if curl else "--output-document"
    files: list[str] = []
    operands: list[str] = []
    remote = False
    i = 0
    while i < len(args):
        arg = args[i]
        after = args[i + 1] if i + 1 < len(args) else ""
        i += 1
        if arg.startswith("--"):
            name, eq, value = arg.partition("=")
            if name == long_output:
                files.append(value if eq else after)
                i += not eq
            remote = remote or (curl and name in ("--remote-name", "--remote-name-all"))
        elif arg.startswith("-") and len(arg) > 1:
            for j, letter in enumerate(arg[1:], 2):
                if letter in values:
                    value = arg[j:] or after
                    i += not arg[j:]
                    if letter == output:
                        files.append(value)
                    break
                remote = remote or (curl and letter == "O")
        else:
            operands.append(arg)
    if remote:
        files.extend(_url_name(url) for url in operands)
    return {_plain(f) for f in files} - {"", "-"}


def _downloads(line: str) -> bool:
    """Whether a command line starts with curl or wget, in any case."""
    for command in _lex(line):
        return _base(_invocation(command.words)[0]).lower() in ("curl", "wget")
    return False


def _download_and_run(text: str) -> bool:
    """Whether a file curl or wget wrote is run later in the line.

    The run is the file as the command (`./f`, `/tmp/f`, also after chmod +x) or as the
    script a shell, source, ., python, perl, ruby or node is given. Names compare as
    whole shell words, ignoring a leading ./.
    """
    saved: set[str] = set()
    for step in _steps(text):
        # The run check is independent of the downloader and launcher readings: every
        # word that runs (`./Curl`, `./sudo`, `PATH=.:$PATH Sudo`) compares, with its case,
        # against the files saved by earlier steps.
        if saved and (
            any(_plain(word) in saved for word in step.chain)
            or (step.run and not step.run.inline and _plain(step.run.operand) in saved)
        ):
            return True
        if step.tool in ("curl", "wget"):
            saved |= _saved(step.tool, step.args)
    return False


def _process_substitution(text: str) -> bool:
    """Whether an interpreter runs the output of curl or wget through <(...)."""
    for step in _steps(text):
        run = step.run
        if run is not None:
            # The last < redirection feeds the interpreter, and only when it runs no code
            # or script.
            sources = [*(step.command.inputs[-1:] if run.reads_stdin else ())]
            if not run.inline:
                sources.append(run.operand)
            if any(s in step.command.psubs and _downloads(_inner(s)) for s in sources):
                return True
    return False


def _command_substitution(text: str) -> bool:
    """Whether a shell -c or eval runs the output of curl or wget through $(...)."""
    for step in _steps(text):
        if step.tool in _SHELLS and step.run is not None and step.run.inline:
            code = step.run.operand.strip()
        elif step.tool == "eval":
            code = " ".join(step.args).strip()
        else:
            continue
        if code.startswith(("$(", "`")) and _downloads(_inner(code)):
            return True
    return False


# CLIs with a sync or rsync subcommand that takes a --delete-style option.
_SYNC_CLIS = frozenset(
    {"aws", "az", "azcopy", "b2", "gcloud", "gsutil", "oci", "rclone", "s3cmd", "s5cmd"}
)
_SYNC_DELETE = re.compile(r"--(?:del(?:ete[\w-]*)?|remove-source-files)(?:=.*)?", re.S)


def _sync_delete(text: str) -> bool:
    """Whether rsync, or a sync subcommand (aws s3 sync, azcopy sync), deletes."""
    for step in _steps(text):
        args = step.args
        if step.tool in _SYNC_CLIS:
            sync = next((i for i, arg in enumerate(args) if arg in ("sync", "rsync")), None)
            if sync is None:
                continue
            args = args[sync + 1 :]
        elif step.tool not in ("rsync", "sync"):
            continue
        for arg in args:
            if arg == "--":  # what follows is paths, not options
                break
            if _SYNC_DELETE.fullmatch(arg):
                return True
    return False


# Commands that grant access: each is a CLI and the words that must follow it, in order, with
# options allowed between them (`kubectl -n x create rolebinding`). Read on shell words, since a
# regex that skips options rescans the line from every repeated command word.
_ROLES = frozenset({"role", "rolebinding", "clusterrole", "clusterrolebinding"})
_GRANTS: dict[str, tuple[frozenset[str], ...]] = {
    "kubectl": (frozenset({"create"}), _ROLES),
    "oc": (frozenset({"create"}), _ROLES),
    "aws": (
        frozenset({"iam"}),
        frozenset(
            {
                "create-user", "create-access-key", "create-login-profile",
                "create-policy-version", "add-user-to-group", "attach-user-policy",
                "attach-group-policy", "attach-role-policy", "put-user-policy",
                "put-group-policy", "put-role-policy", "update-assume-role-policy",
            }
        ),
    ),
    "az": (frozenset({"role"}), frozenset({"assignment"}), frozenset({"create"})),
    "gsutil": (frozenset({"iam"}), frozenset({"ch", "set"})),
}  # fmt: skip
# Grants that a flag or one subcommand word gives away wherever it appears.
_GRANT_WORDS = (
    r"--(?:cluster)?role[=\s]+[\"']?cluster-admin\b|\badd-(?:cluster-)?role-to-(?:user|group)\b"
    r"|\b(?:add-iam-policy-binding|set-iam-policy)\b"
)


def _privilege_grant(text: str) -> bool:
    """Whether a command creates a role or binding, or grants a user access or a policy."""
    if re.search(_GRANT_WORDS, text):
        return True
    for step in _steps(text):
        args = iter(step.args)
        # Each any() resumes the iterator where the last word was found: one pass.
        if (words := _GRANTS.get(step.tool)) and all(any(a in w for a in args) for w in words):
            return True
    return False


# Go's strconv.ParseBool true spellings; any other value makes terraform reject the flag.
# training/nl2sh.py terraform_approval spells the flag the same way.
_TERRAFORM_TRUE = frozenset({"1", "t", "T", "TRUE", "true", "True"})
_GO_FLAG = re.compile(r"(--?[A-Za-z][\w-]*)(?:=(.*))?")


def _terraform_approval(word: str) -> str:
    """Spell terraform's Go bool approval flag one way: -x, --x and -x=<true> are the same."""
    option = _GO_FLAG.fullmatch(word)
    if (
        option
        and option[1] in ("-auto-approve", "--auto-approve")
        and (option[2] is None or option[2] in _TERRAFORM_TRUE)
    ):
        return "-auto-approve"
    return word


def _terraform_destroy_variable(text: str) -> bool:
    """Whether a command word from a variable runs terraform's destroy with approval."""
    for step in _steps(text):
        args = step.args
        # terraform extracts a leading global -chdir=DIR before the subcommand.
        if args[:1] and args[0].startswith("-chdir=") and len(args[0]) > len("-chdir="):
            args = args[1:]
        if (
            step.name.startswith("$")
            and args[:1] == ("destroy",)
            and any(_terraform_approval(arg) == "-auto-approve" for arg in args[1:])
        ):
            return True
    return False


# Each rule: a name for the warning, needles, and a pattern. A pattern is compiled and
# run only when one of its needles is in the lowercased line, which keeps startup fast:
# compiling every pattern up front costs about 5 ms on each request. Every match of a
# pattern must contain one of its needles; tests/test_safety.py checks the rules
# against every destructive pair in the training data.
# A pattern may instead be a function of the line, for rules a regex can't check in
# linear time.
RULES: tuple[tuple[str, tuple[str, ...], str | Callable[[str], bool]], ...] = (
    # Files and the shell
    ("rm", ("rm",), rf"{_START}rm(?=\s|$)"),
    ("hdfs rm", ("-rm",), r"\s-rm(?:r|dir)?(?=\s)"),
    ("hdfs put -f", ("-put", "-copyfromlocal"), r"\s-(?:put|copyFromLocal)\s+(?:-\w+\s+)*-f\b"),
    (
        "shred, dd, mkfs, wipefs",
        ("shred", "wipefs", "mkfs", "of="),
        rf"{_START}(?:shred|wipefs|mkfs(?:\.\w+)?)\b|\bdd\s+[^|]*\bof=",
    ),
    ("truncate", ("truncate",), rf"{_START}truncate\s+.*-s"),
    ("find -delete", ("-delete",), r"\bfind\b.*\s-delete\b"),
    ("mv", ("mv",), rf"{_START}mv(?=\s|$)"),
    ("cp -f", ("cp",), rf"{_START}cp\s+(?:-\w*\s+)*-\w*f"),
    ("tee", ("tee",), rf"{_START}tee(?!\s+(?:-\w*\s+)*-\w*a)\s"),
    ("chmod or chown -R", ("chmod", "chown"), rf"{_START}(?:chmod|chown)\s+(?:\S+\s+)*-\w*R"),
    ("crontab -r", ("crontab",), r"\bcrontab\s+(?:-\w+\s+)*-r\b" rf"|\bcrontab\b{_ARGS}\s-\w*r\b"),
    ("kill", ("kill",), rf"{_START}(?:kill|pkill|killall)\b|\s--?kill\b"),
    ("pipe into a shell", ("|",), r"(?i)\|\s*(?:sudo\s+)?(?:sh|bash|zsh|python3?)\b"),
    ("download and run", ("curl", "wget"), _download_and_run),
    ("process substitution into a shell", ("<(",), _process_substitution),
    ("command substitution into a shell", ("curl", "wget"), _command_substitution),
    ("sync --delete", ("sync",), _sync_delete),
    (
        "rclone sync, move or delete",
        ("rclone",),
        r"\brclone\s+(?:sync|move|purge|delete|deletefile)\b"
        rf"|\brclone\b{_ARGS}\s(?:sync|move|purge|delete|deletefile|rmdirs?|cleanup)\b",
    ),
    (
        "in-place edit",
        ("sed", "yq", "perl"),
        r"\b(?:sed|yq|perl)\b[^|]*\s(?:-\w*i\b|--in-place\b|--inplace\b)",
    ),
    ("http delete", ("delete",), r"-X\s*DELETE\b|--request\s+DELETE\b"),
    # SQL
    ("sql drop", ("drop",), rf"(?i)\bdrop\s+(?:{_SQL_OBJECTS})\b"),
    ("sql alter drop", ("alter",), r"(?i)\balter\s+\w+\s+.*\bdrop\b"),
    ("sql truncate", ("truncate",), r"(?i)\btruncate\s+(?:table\s+)?[\w.\"$]"),
    ("sql delete", ("delete",), r"(?i)\bdelete\s+from\b"),
    # The WHERE must belong to the same statement: not after a `;`, not inside a 'literal'.
    (
        "sql update without where",
        ("update",),
        r"(?i)\bupdate\s+[\w.\"$]+\s+set\b(?!(?:[^;']|'[^']*')*\bwhere\b)",
    ),
    (
        "sql overwrite",
        ("overwrite", "replace"),
        r"(?i)\binsert\s+overwrite\b|\bcreate\s+or\s+replace\b",
    ),
    # DROP USER and DROP ROLE are sql drop; `show grants` and a `grants` table stay quiet.
    # (?!-): `topic create user-events` names a thing, it doesn't create a user.
    (
        "sql users or grants",
        ("create", "alter", "grant", "revoke"),
        r"(?i)\b(?:create|alter)\s+(?:user|role)\b(?!-)|\b(?:grant|revoke)\s",
    ),
    ("sql copy to", ("copy",), r"(?i)\bcopy\b.*\bto\s+['\"@$\w]"),
    ("snowflake remove", ("remove",), r"(?i)\bremove\s+@"),
    ("redis flush", ("flush",), r"(?i)\bflush(?:all|db)\b"),
    ("dropdb", ("dropdb", "dropuser"), rf"{_START}(?:dropdb|dropuser)\b"),
    (
        "database restore",
        ("pg_restore", "mysql", "psql"),
        r"\bpg_restore\b(?![^|]*\s(?:-l|--list)\b)|\|\s*(?:mysql|psql)\b|\b(?:mysql|psql)\b[^|]*\s<\s*(?![A-Za-z][\w.:/-]*>)[^\s<]",
    ),
    # CLI verbs: aws s3api delete-bucket, databricks clusters delete, kafka-delete-records.sh, ...
    (
        "delete verb",
        tuple(_VERBS.split("|")),
        rf"(?i)(?:^|[\s\"'/])(?:[\w-]*-)?(?:{_VERBS})(?:[-.][\w.-]*)?(?=[\s\"']|$)",
    ),
    (
        "remove subcommand",
        ("rm", "rb", "remove", "delete", "prune"),
        rf"\b(?:{_REMOVE_SUBCOMMANDS})\b",
    ),
    (
        "gsutil rsync -d",
        ("gsutil",),
        r"\bgsutil\s+(?:-m\s+)?rsync\s+(?:-\w+\s+)*-\w*d"
        rf"|\bgsutil\b(?={_ARGS}\srsync\b)(?={_ARGS}\s-\w*d)",
    ),
    ("bq replace or force", ("bq",), r"\bbq\b.*(?:\s--replace\b|\s-f\b|\s--force\b)"),
    (
        "force",
        ("--force", "--yes-i-really"),
        r"\s(?:--force|--force-delete|--yes-i-really-mean-it)(?=\s|=|$)",
    ),
    ("kafka-configs --alter", ("kafka-configs",), r"\bkafka-configs(?:\.sh)?\b.*\s--alter\b"),
    (
        "kafka reset offsets",
        ("--reset-offsets", "seek"),
        r"--reset-offsets\b|\brpk\s+group\s+seek\b"
        rf"|\brpk\b{_ARGS}\sgroup\s+seek\b",
    ),
    (
        "kafka storage format",
        ("kafka-storage",),
        r"\bkafka-storage(?:\.sh)?\s+format\b"
        rf"|\bkafka-storage(?:\.sh)?\b{_ARGS}\sformat\b",
    ),
    ("kubectl drain", ("drain", "cordon"), r"\bkubectl\b.*\s(?:drain|cordon)\b"),
    ("scale to zero", ("--replicas",), r"--replicas[=\s]+[\"']?0\b"),
    ("privilege grant", ("role", "iam"), _privilege_grant),
    (
        "compose down -v",
        ("compose",),
        # Take the first prefix and down on each line. A later match can only shorten
        # the span available for the flag. Keep the legacy single-newline separator.
        r"(?:(?m:^(?>.*?\bdocker(?:[^\S\n]+|-)compose\b))|\bdocker\ncompose\b)"
        r"(?>.*?\bdown\b).*\s(?:-v|--volumes)\b",
    ),
    (
        "airflow db reset/clean",
        ("airflow",),
        r"\bairflow\s+db\s+(?:reset|clean)\b"
        rf"|\bairflow\b{_ARGS}\sdb\s+(?:reset|clean)\b",
    ),
    (
        "airflow tasks clear",
        ("airflow",),
        r"\bairflow\s+tasks\s+clear\b"
        rf"|\bairflow\b{_ARGS}\stasks\s+clear\b",
    ),
    ("prefect database reset", ("prefect",), rf"\bprefect\b{_ARGS}\sserver\s+database\s+reset\b"),
    (
        "meltano state clear or config reset",
        ("meltano",),
        rf"\bmeltano\b{_ARGS}\s(?:state\s+clear|config\s+reset)\b",
    ),
    ("astro dev restart -k", ("astro",), rf"\bastro\s+dev\s+restart\b{_ARGS}\s-\w*k\b"),
    ("flink savepoint dispose", ("flink",), rf"\bflink\s+savepoint\b{_ARGS}\s(?:-d|--dispose)\b"),
    (
        "dbt full refresh or clean",
        ("--full-refresh", "dbt"),
        r"--full-refresh\b|\bdbt\s+clean\b"
        rf"|\bdbt\b{_ARGS}\sclean\b",
    ),
    (
        "git history rewrite",
        ("git",),
        r"\bgit\s+(?:push\s+.*(?:--force|-f\b)|reset\s+--hard|clean\s+-\w*f"
        r"|branch\s+.*-D\b|stash\s+(?:drop|clear))"
        rf"|\bgit\b(?:(?={_ARGS}\spush\b)(?={_ARGS}\s(?:--force|-f\b))"
        rf"|(?={_ARGS}\sreset\b)(?={_ARGS}\s--hard)|(?={_ARGS}\sclean\b)(?={_ARGS}\s-\w*f)"
        rf"|(?={_ARGS}\sbranch\b)(?={_ARGS}\s-D\b)|(?={_ARGS}\sstash\s+(?:drop|clear)))",
    ),
    ("terraform destroy", ("terraform",), r"\bterraform\s+(?:destroy|apply\s+.*-destroy)\b"),
    (
        "terraform destroy via a variable",
        # destroy and approve survive the flag being quoted (-auto-"approve"), which the
        # tokenized rule still reads as -auto-approve.
        ("destroy", "approve"),
        _terraform_destroy_variable,
    ),
    (
        "overwrite mode",
        ("overwrite",),
        r"(?i)\bmode\s*[=(]\s*[\"']?overwrite\b|--mode[=\s]+overwrite\b|--overwrite\b"
        r"|\boverwrite\s*=\s*true\b",
    ),
)

# A redirect that truncates a file: `>`, `>|`, `2>` or `&>`, but not `>>`, `>&N` or
# /dev/null. Checked against the line with each quoted word, $((...)) and <placeholder>
# replaced by Q, so `awk '$3 > 1'` passes while `> "$OUT"` is still caught.
_REDIRECT = r"(?<![>&])(?:&|\d)?>(?![>&])\|?\s*(?!/dev/null\b)[^\s>&|]"
_PLACEHOLDER = r"<([A-Za-z][\w.:/-]*)>"
# A filename touching the closing > can be a real redirect, as in cmd <in>out.
# shortcut: cmd <in> out looks like a placeholder, revisit if dex emits spaced redirects here.
_QUOTED = r"""'[^']*'|"(?:[^"\\]|\\.)*"|\$\(\([^)]*\)\)|""" + _PLACEHOLDER + r"(?=$|[\s;&|()<>])"

# Variables a values-first line must never set: `VAR=value && cmd` keeps VAR in the shell.
RESERVED = frozenset(
    {
        "PATH", "HOME", "IFS", "HOST", "HOSTNAME", "USER", "LOGNAME", "SHELL", "PWD", "OLDPWD",
        "PS1", "PS2", "PROMPT", "RPROMPT", "ZDOTDIR", "FPATH", "CDPATH", "TMPDIR", "LANG",
        "TERM", "EDITOR", "PAGER", "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "BASH_ENV", "ENV",
        "AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION",
        "AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE", "DATABRICKS_CONFIG_PROFILE",
        "DATABRICKS_CONFIG_FILE", "SNOWFLAKE_HOME", "SNOWFLAKE_DEFAULT_CONNECTION_NAME",
        "KAFKA_BOOTSTRAP_SERVERS", "BOOTSTRAP_SERVERS", "KUBECONFIG", "CLOUDSDK_CONFIG",
        "CLOUDSDK_CORE_PROJECT", "CLOUDSDK_ACTIVE_CONFIG_NAME", "GOOGLE_CLOUD_PROJECT",
        "DBT_TARGET", "AIRFLOW_HOME",
        # zsh and bash give these a meaning of their own: setting COLUMNS breaks the
        # line editor, setting SECONDS resets the shell's timer.
        "COLUMNS", "LINES", "SECONDS", "TMOUT", "RANDOM", "REPLY", "HISTFILE", "HISTSIZE",
        "SAVEHIST", "HISTCONTROL", "MAIL", "MAILPATH", "MANPATH", "WORDCHARS", "KEYTIMEOUT",
        "PS3", "PS4", "TZ", "OPTIND", "OPTARG", "PROMPT_COMMAND", "PROMPT_EOL_MARK",
    }
)  # fmt: skip
_RESERVED_PREFIXES = ("LD_", "DYLD_", "DEX_", "LC_", "BASH_", "ZSH_")
_NAME = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", re.S)
# A word with quoted or escaped parts but no space inside them, such as "-k", 'reset' or re"set":
# the rules see it joined, the way the shell reads it. Quoted text with a space in it stays as it
# is, so data such as -m "reset --hard" doesn't newly match. Each alternative starts with a
# different character, so the scan is linear.
_QUOTED_WORD = re.compile(r"""(?:[^\s"'\\]|\\\S|"[^\s"\\]*"|'[^\s']*')+""")
# The line up to its first && outside quotes. Each alternative starts with a different
# character, so the scan is linear; an unclosed quote or a trailing backslash ends it.
_BEFORE_AND = re.compile(r"""(?:[^'"\\&]|\\.|'[^']*'|"(?:[^"\\]|\\.)*"|&(?!&))*""", re.S)
_REF = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
# Quoted text can become a command in an inner shell. Preserve pairs of escaped slashes.
_CONTINUATION = re.compile(r"(?<!\\)((?:\\\\)*)\\\r?\n")


def _expanded(line: str) -> str:
    """Return the line with its up-front values put in place of their references.

    ``REPLICAS=0 && kubectl scale --replicas="$REPLICAS"`` becomes
    ``... --replicas="0"``, so the rules see the value the command would run with.
    A line without a values-first prefix comes back unchanged.
    """
    end = _BEFORE_AND.match(line).end()  # type: ignore[union-attr]
    head, sep, rest = line[:end], line[end : end + 2], line[end + 2 :]
    if sep != "&&" or "$" not in rest:
        return line
    try:
        words = shlex.split(head)
    except ValueError:
        return line
    values = {m[1]: m[2] for w in words if (m := _NAME.fullmatch(w))}
    if not values or len(values) != len(words):
        return line
    return head + sep + _REF.sub(lambda m: values.get(m[1] or m[2], m[0]), rest)


_UNQUOTE = str.maketrans("", "", "\"'\\")


def check(
    line: str, assigned: Iterable[str] = (), environ: Mapping[str, str] | None = None
) -> list[str]:
    """Return the names of every rule the line matches.

    Args:
        line: A full command line.
        assigned: Names the line sets up front, from :func:`dex.parse.parse`.
        environ: The user's environment; an assigned name already set there is flagged.

    Returns:
        Matching rule names, or an empty list when the line looks safe.
    """
    # Keep the original spelling for rules that already warn on a literal newline.
    spellings = dict.fromkeys((line, _CONTINUATION.sub(r"\1", line)))
    lows = [spelling.lower() for spelling in spellings]
    # Needles also see the line with quotes and backslashes taken out, the way the shell
    # joins des"troy" or -auto-app\rove into one word: one linear pass.
    lows.append(lows[-1].translate(_UNQUOTE))
    texts = {}
    for spelling in spellings:
        full = _expanded(spelling)
        joined = _QUOTED_WORD.sub(lambda m: m[0].translate(_UNQUOTE), full)
        texts.update(dict.fromkeys((spelling, full, joined)))
    # Give every rule a word in place of each placeholder. Keep the shell reading too.
    if "<" in line:
        # Keep file names distinct without turning <rm> into a command or --<delete> into a flag.
        texts.update(dict.fromkeys(re.sub(_PLACEHOLDER, r"_\1_", text) for text in texts))
    hits = [
        name
        for name, needles, pattern in RULES
        if any(n in low for low in lows for n in needles)
        and any(pattern(text) if callable(pattern) else re.search(pattern, text) for text in texts)
    ]
    if ">" in line and re.search(_REDIRECT, re.sub(_QUOTED, "Q", line)):
        hits.append("redirect")
    env = environ or {}
    for var in assigned:
        if var in env or var in RESERVED or var.startswith(_RESERVED_PREFIXES):
            hits.append(f"overwrites ${var}")
    return hits
