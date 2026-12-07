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
# row backtrack in cubic time.
# shortcut: a | ; & inside $(...) or backticks before the subcommand still ends it, upgrade when
# a real command needs it.
_ARGS = r"""(?:\\(?:[^\n]|(?=\n))|[^|;&"'\\]|"(?:[^"\\]|\\.)*"|'[^']*')*"""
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

# Interpreters that run a file or a process substitution.
_RUNNERS = "sh|bash|zsh|python3?|perl|ruby|node"
# A command word in command position: at the start of the line or after a separator, a
# quote or a brace, past sudo/command/exec/env and any directory. Unlike _START, a space
# alone doesn't make a command position, so `ls bash <(...)` isn't a shell running it.
_COMMAND = (
    r"(?:^|[;&|(){}`\"'\n])\s*(?:(?:[\w.-]*/)*(?:sudo|command|exec|env|nohup)\s+)*(?:[\w.-]*/)*"
)

# Download-then-run and rsync deletes are checked on shell words rather than with a
# regex: a lookahead that captures a file name and looks for it again rescans the line
# from every curl and turns quadratic or worse. The lexer below is one linear pass. It
# keeps quoting (so "my data.json" is one word) and splits commands at ; & | ( ) and
# newlines. A word that still holds a space or separator once unquoted (`bash -c '...'`,
# `ssh host "..."`) is lexed again as commands of its own, down to _NESTING levels.
_LEX = re.compile(
    r"""(?P<sep>[;&|()\n])|(?P<space>[^\S\n]+)|\\\n|\\(?P<esc>.)|\\$"""
    r"""|'(?P<single>[^']*)'?|"(?P<double>(?:[^"\\]|\\.)*)"?|(?P<bare>[^\s;&|()'"\\]+)""",
    re.S,
)
_DOUBLE_ESCAPE = re.compile(r"""\\([\\"$`\n])""")
_SPLITS = re.compile(r"[\s;&|()]")
_NESTING = 3
# Words that come before the command they run.
_WRAPPERS = frozenset(
    {"sudo", "doas", "command", "exec", "env", "nohup", "time", "nice", "!", "{",
     "if", "then", "else", "elif", "while", "until", "do"}
)  # fmt: skip
_WRAPPER_VALUES = frozenset({"-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U", "-T", "-S"})
# Short options whose value follows (attached, or as the next word), and the output ones.
_CURL_VALUES = frozenset("AbcCdDeEFHKmoPQrtTuUwxXyYz")
_WGET_VALUES = frozenset("aABDeiIloOPQRtTUwX")
_PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?")
# Per interpreter: short-option letters that mean no script file follows (-c code), and
# options that take the next word as their value.
_INTERPRETERS: dict[str, tuple[str, frozenset[str]]] = {
    "python": ("cm", frozenset({"-W", "-X", "-Q"})),
    "perl": ("eE", frozenset({"-I", "-M", "-m"})),
    "ruby": ("e", frozenset({"-I", "-r", "-C"})),
    "node": ("ep", frozenset({"-r", "--require", "--import", "--loader", "--eval", "--print"})),
}
_SHELLS = frozenset({"sh", "bash", "zsh", "source", "."})
_SHELL_VALUES = frozenset({"--rcfile", "--init-file"})
_SYNC = re.compile(r"(?<!\w)r?sync(?!\w)")
_SYNC_DELETE = re.compile(r"--(?:del(?:ete[\w-]*)?|remove-source-files)(?:=.*)?", re.S)


@lru_cache(maxsize=32)
def _lex(text: str) -> tuple[tuple[str, ...], ...]:
    """Split a line into commands of unquoted words."""
    commands: list[tuple[str, ...]] = []
    words: list[str] = []
    word: list[str] = []
    quoted = False
    for m in _LEX.finditer(text):
        kind = m.lastgroup
        if kind in ("sep", "space", None):
            if m[0] in ("\\\n", "\\"):
                continue
            if word or quoted:
                words.append("".join(word))
                word, quoted = [], False
            if kind == "sep" and words:
                commands.append(tuple(words))
                words = []
        elif kind == "double":
            word.append(_DOUBLE_ESCAPE.sub(lambda e: "" if e[1] == "\n" else e[1], m[kind]))
            quoted = True
        else:
            word.append(m[kind])
            quoted = quoted or kind == "single"
    if word or quoted:
        words.append("".join(word))
    if words:
        commands.append(tuple(words))
    return tuple(commands)


def _commands(text: str, depth: int = 0) -> Iterable[tuple[str, ...]]:
    """Yield the line's commands in order, each nested command line before its host."""
    for words in _lex(text):
        if depth < _NESTING:
            for word in words:
                if _SPLITS.search(word):
                    yield from _commands(word, depth + 1)
        yield words


def _invocation(words: tuple[str, ...]) -> tuple[str, tuple[str, ...]]:
    """Return the command word and its arguments, past assignments and wrappers."""
    i, wrapped = 0, False
    while i < len(words):
        word = words[i]
        if word in _WRAPPERS:
            i, wrapped = i + 1, True
        elif wrapped and word.startswith("-"):
            i += 2 if word in _WRAPPER_VALUES else 1
        elif _NAME.fullmatch(word):
            i += 1
        else:
            return word, words[i + 1 :]
    return "", ()


def _plain(path: str) -> str:
    """Drop leading ./ so `./f` and `f` compare equal."""
    while path.startswith("./"):
        path = path[2:]
    return path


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


def _script(name: str, args: tuple[str, ...]) -> str:
    """The file an interpreter runs ('' if it runs none or isn't one)."""
    tool = name.rpartition("/")[2]
    shell = tool in _SHELLS
    kind = "python" if _PYTHON.fullmatch(tool) else tool
    if not shell and kind not in _INTERPRETERS:
        return ""
    stops, takes_value = ("", _SHELL_VALUES) if shell else _INTERPRETERS[kind]
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            return args[i + 1] if i + 1 < len(args) else ""
        if len(arg) < 2 or arg[0] not in ("-+" if shell else "-"):
            return arg
        if arg in takes_value:
            i += 2
        elif arg.startswith("--"):
            i += 1
        elif any(letter in stops for letter in arg[1:]):
            return ""
        else:
            # bash -o errexit, -O extglob, +o posix: a set or shopt option name follows.
            i += 2 if shell and ("o" in arg or "O" in arg) else 1
    return ""


def _download_and_run(text: str) -> bool:
    """Whether a file curl or wget wrote is run later in the line.

    The run is the file as the command (`./f`, `/tmp/f`, also after chmod +x) or as the
    script an interpreter in _RUNNERS, source or . is given. Names compare as whole
    shell words, ignoring a leading ./.
    """
    saved: set[str] = set()
    for words in _commands(text):
        name, args = _invocation(words)
        tool = name.rpartition("/")[2]
        if tool in ("curl", "wget"):
            saved |= _saved(tool, args)
        elif saved and (_plain(name) in saved or _plain(_script(name, args)) in saved):
            return True
    return False


def _sync_delete(text: str) -> bool:
    """Whether an rsync or sync invocation passes a delete option."""
    for words in _commands(text):
        for i, word in enumerate(words):
            if _SYNC.search(word):
                if any(_SYNC_DELETE.fullmatch(arg) for arg in words[i + 1 :]):
                    return True
                break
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
    ("pipe into a shell", ("|",), r"\|\s*(?:sudo\s+)?(?:sh|bash|zsh|python3?)\b"),
    ("download and run", ("curl", "wget"), _download_and_run),
    (
        "process substitution into a shell",
        ("<(",),
        rf"{_COMMAND}(?:{_RUNNERS}|source|\.)(?:\s+[-+][\w-]+)*\s*(?:<\s*)?<\(\s*(?:curl|wget)\b",
    ),
    (
        "command substitution into a shell",
        ("curl", "wget"),
        rf"{_COMMAND}(?:sh|bash|zsh)\s+(?:[-+][\w-]+\s+)*-(?=\w*c)(?>\w+)\s*[\"']?(?:\$\(|`)"
        r"\s*(?:curl|wget)\b",
    ),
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
_QUOTED = r"""'[^']*'|"(?:[^"\\]|\\.)*"|\$\(\([^)]*\)\)|<[A-Za-z][\w.:/-]*>"""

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
# A quoted flag such as "-k" or '--dispose': the rules see it bare.
_QUOTED_FLAG = re.compile(r"""(["'])(-[\w-]*)\1""")
_REF = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
# Quoted text can become a command in an inner shell. Preserve pairs of escaped slashes.
_CONTINUATION = re.compile(r"(?<!\\)((?:\\\\)*)\\\r?\n")


def _expanded(line: str) -> str:
    """Return the line with its up-front values put in place of their references.

    ``REPLICAS=0 && kubectl scale --replicas="$REPLICAS"`` becomes
    ``... --replicas="0"``, so the rules see the value the command would run with.
    A line without a values-first prefix comes back unchanged.
    """
    head, sep, rest = line.partition("&&")
    if not sep or "$" not in rest:
        return line
    try:
        words = shlex.split(head)
    except ValueError:
        return line
    values = {m[1]: m[2] for w in words if (m := _NAME.fullmatch(w))}
    if not values or len(values) != len(words):
        return line
    return head + sep + _REF.sub(lambda m: values.get(m[1] or m[2], m[0]), rest)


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
    texts = {}
    for spelling in spellings:
        full = _expanded(spelling)
        texts.update(dict.fromkeys((spelling, full, _QUOTED_FLAG.sub(r"\2", full))))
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
