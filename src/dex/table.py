"""Read the model's answer and write its command line from a command table.

An answer is one line: ``rpk topic consume TOPIC=orders NUM=10 print-control-records``, or ``?`` for
a request that is unclear or that no single command can do. The table says which commands, values
and switches there are and how each is written, so nothing else can be printed.

``training/ship_tables.py`` writes the tables. Training builds its lines with this same module.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import zlib

from dex.render import PLACEHOLDER, UNREADABLE, inside, quote

TYPE_CHECKING = False  # typing itself is a slow import (rule 7)
if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable, Iterable, Mapping
    from typing import Any

    Table = dict[str, Any]

TABLES = os.path.join(os.path.dirname(__file__), "tables")
PROGRAMS = os.path.join(os.path.dirname(__file__), "programs.json.z")  # program -> table name
# What a value of each type looks like. Any other type takes any text.
VALID = {
    "int": r"-?\d+",
    "float": r"-?\d+(\.\d+)?",
    "duration": r"-?(\d+(\.\d+)?(ns|us|µs|ms|s|m|h))+|0",
    "bool": "(?i)true|false|t|f|1|0",
    "datetime": r"\d{4}-\d\d-\d\d([T ]\d\d:\d\d(:\d\d(\.\d+)?)?([+-]\d\d:?\d\d|Z)?)?",
    "key=value": "[^=]+=.*",
    "url": r"\S+",
}

# Words of a value that a request may say in another way.
SAID = {
    "1": "one|single|first line|first field|first match|last|latest|most recent",
    "2": "two|both", "3": "three", "7": "week", "10": "ten",
    "20": "twenty", "60": "hour", "modified": "changed",
    "http_code": "code|status", "dev": "code|status|end up",
    "null": "code|status|end up",
    "SchedulerJob": "scheduler", "TriggererJob": "triggerer",
    "active": "still going", "HEAD": "last|latest|commits", "ago": "last|past",
    "print.key=true": "keys?", "print.timestamp=true": "timestamps?",
    "print.headers=true": "headers?",
    "-1": "since", "%{url_effective}": "end up", "unit_test": "tests", "dag_id": "dag names",
    "NEWLINE_DELIMITED_JSON": "newline delimited json",
    "workflowtemplate": "workflow template", "cronwf": "cron workflow",
    "committerdate": "commit date", "creatordate": "creator date",
    "start": "beginning|earliest|oldest|scratch", "end": "latest|newest|new|now|last",
    "beginning": "start|earliest|oldest|first|scratch|replay|everything|all|every",
}  # fmt: skip
# SQL's own words and database clients' commands, which a request needn't have when an argument
# holds a query.
QUERY = re.compile(
    r"(?:.*_)?(?:SQL|QUERY|QUERY_STRING|QUERIES|EXECUTE|COMMAND|INLINE|CMD|WHERE|(?:AFTER|BEFORE)_INSERT)"
)
STATEMENT = re.compile(
    r"\s*(?:select|with|insert|update|delete|create|drop|alter|show|describe|explain|copy|merge"
    r"|truncate|call|msck|source|summarize|from|put|get|remove|rm|list|undrop|use|grant|revoke"
    r"|optimize|system|pragma|vacuum|analyze|reindex|attach|detach|kill|refresh|import|export"
    r"|comment|rename|exchange|install|load|pivot|unpivot|\\\w+|\.\w+)(?:\s|$)",
    re.I,
)
SQL = set(
    re.findall(
        r"\w+",
        """
        select from where group by order limit offset having as on in is not null and or like ilike
        between distinct join left right inner outer full cross using union all case when then else
        end with asc desc insert into values update set delete create replace drop alter add table
        view schema database column if exists show tables schemas databases columns describe explain
        analyze copy to truncate merge matched call msck repair partitions partition over count sum
        avg min max round coalesce cast date interval current_date current_timestamp now true false
        catalogs summarize source read dump main users index indexes import backup functions explain
        format triggers processlist d dt dn du l dv di df
        put get remove rm list undrop use grant revoke comment rename optimize final system pragma
        vacuum reindex attach detach kill refresh export suspend resume identified outfile infile
        returning conflict do nothing primary foreign references default unique constraint
        partitioned qualify pivot unpivot lateral unnest semi anti asof natural recursive temporary
        temp transient materialized nulls cascade restrict exclude escape
        header delimiter csvwithnames tsvwithnames jsoneachrow type warehouse_size auto_suspend
        int integer bigint smallint double float decimal numeric varchar boolean
        """,
    )
)
# The same for a filter.
FILTER = set(
    re.findall(
        r"\w+",
        """
        length keys select map sort sort_by group_by unique unique_by min max min_by max_by add del
        has contains test startswith endswith not and or empty join split tostring tonumber type
        first last limit flatten reverse any all to_entries from_entries with_entries key value null
        true false if then else end env index inside ascii_downcase ascii_upcase ltrimstr gsub sub
        input inputs csv tsv json style tag line
        """,
    )
)
# Words a value's own notation needs, which nobody has to say: selection methods, then
# filters, files and structures, and the schemes of buckets.
SYNTAX = {
    "source", "config.materialized",
    "Name", "Values", "instance-state-name", "vpc-id", "file", "fileb", "Database",
    "OutputLocation", "s3", "gs",
}  # fmt: skip
FIXED = {"/dev/null", "-", "."}  # values a request asks for in other words
DEFERRED = {"tbd", "tba", "tbc", "later", "pending", "unknown", "name"}  # a value left for later
NUMBERS = [
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve",
]  # fmt: skip
ORDINALS = {"first": "1", "second": "2", "third": "3", "fourth": "4", "fifth": "5"}
CLIENT = re.compile(r"^\s*[\\.]\w+")  # a database client's own command

# A query's quoted parts and comments, which are read whole, and the number after a final limit.
PIECES = re.compile(
    r"""'((?:[^']|'')*)'|"[^"]*"|`[^`]*`|--.*|/\*.*?\*/|\blimit\s+(\d+)(?=\s*;?\s*$)""", re.I
)
FILE = re.compile(  # a URL, a bucket path, or a data or database file, but no pattern like '%.csv'
    r"[a-z][a-z0-9+.-]*://\S+|[^%]*[^%/]\.(?:[ctp]sv|txt|(?:nd|geo)?json|jsonl|parquet|pq|arrow|feather"
    r"|avro|orc|xlsx?|db3?|duckdb|ddb|sqlite3?)(?:\.(?:gz|zst|bz2|xz|lz4|snappy))?",
    re.I,
)


# A documented setting's name before "=": the user says what it does, and gives its value.
SETTING = re.compile(
    r"^(?:(?:spark|retention|cleanup|segment|compression|min|max|delete|flush|sasl|security)\.[\w.]+"
    r"|output_format|output_file|log_file|exit_on_error|friendly|timing|header|quiet)(?==)"
)
# A word before "(" or "=>", or after pragma, is SQL's, but `insert into t(a)` has the user's table.
CALL = re.compile(
    r"(?:\b(into|table|view|index|on|references)\s+)?\b([\w.]+)\s*(?:\(|=>)|\bpragma\s+(\w+)", re.I
)
# `put ... overwrite = true` and `alter warehouse w set auto_suspend = 60` name settings.
SETTINGS = re.compile(
    r"\s*(?:put|get|copy|list|remove|create|alter|set)\b(?!.*\b(?:select|where)\b)", re.I | re.S
)
# The 0 and 1 of a filter that only pick, count or start a sum: .[0], .[1:], length > 1, += 1,
# reduce ... (0; ...). Not a value that it sets or compares a field with.
PICKED = re.compile(
    r"(?<=[\[(:])-?[01](?=[\]:;])|(?:index|length|\bfi|\bdi) *[=!<>]=? *[01]\b|(?<=[+-]= )1\b", re.I
)
# In a filter, what's in quotes or braces, or follows a dot, is the user's. Other words are its own.
OWN = re.compile(r""""[^"]*"|\{[^{}]*\}|[.$]\w+|\w+\s*:""")


class TableError(Exception):
    """A shipped table is missing or unreadable."""


class Line:
    """A command in dex's form: the values first, then the command that uses them."""

    __slots__ = ("body", "destructive", "values")

    def __init__(self, values: dict[str, str], body: str, destructive: bool) -> None:
        """Hold the parts of a line."""
        self.values, self.body, self.destructive = values, body, destructive

    @property
    def text(self) -> str:
        """The line as dex prints it, with each <placeholder> quoted.

        Bare, bash and zsh read `FILE=<file> LIMIT=10` as redirects that empty a file named
        `LIMIT=10` and leave FILE empty. The training data keeps them bare (render.quote).
        """
        if not self.values:
            return self.body
        said = (
            f"{n}='{v}'" if PLACEHOLDER.fullmatch(v) else f"{n}={quote(v)}"
            for n, v in self.values.items()
        )
        return " ".join(said) + " && " + self.body


def _read(path: str) -> dict[str, Any]:
    try:
        with open(path, "rb") as f:
            return dict(json.loads(zlib.decompress(f.read())))
    except (OSError, ValueError, zlib.error) as e:
        raise TableError(
            f"dex's command table can't be read ({type(e).__name__}); reinstall dex-cli"
        ) from None


def load(program: str) -> Table | None:
    """Return the shipped table with this program's commands, or None if there is none.

    Raises:
        TableError: A file is missing or damaged.
    """
    name = _read(PROGRAMS).get(program)
    return _read(os.path.join(TABLES, f"{name}.json.z")) if name else None


def placeholder(name: str) -> str:
    """Return the ``<placeholder>`` for a value that isn't known."""
    return f"<{name.lower().replace('_', '-')}>"


def parts_of(table: Table, command: str) -> dict[str, dict[str, Any]]:
    """Return what can change in a command: the shared options, then its own parts."""
    own: dict[str, dict[str, Any]] = table["entries"][command]["parts"]
    return {n: p for n, p in table["options"].items() if n not in own} | own


def build_line(
    table: Table, command: str, values: Mapping[str, Any], switches: Iterable[str] = ()
) -> Line:
    """The line for a command with these values and switches. Raises ValueError on what it lacks."""
    if command not in table["entries"]:
        raise ValueError(f"no command {command!r}")
    entry, switches = table["entries"][command], [*switches]
    parts = parts_of(table, command)
    for name in [*values, *switches]:
        if name not in parts or (parts[name]["kind"] == "switch") != (name not in values):
            kind = "value" if name in values else "switch"
            raise ValueError(f"{command} has no {kind} {name!r}")
    kept_apart = [*table["apart"], *entry.get("apart", [])]
    for group in kept_apart:
        if len(both := [n for n in group if n in values or n in switches]) > 1:
            raise ValueError(f"{' and '.join(both)} don't go together")
    chosen: dict[str, str] = {}
    path = [*([word] for word in command.split()), list[str]()]  # what follows each word, and all
    at = 0 if entry.get("flags_first") else len(parts)
    rows = sorted(parts.items(), key=lambda p: (p[1]["write"][:3] == "-- ", p[1].get("order", at)))
    destructive = entry.get("destructive", False)
    # an argument before a given one can't be left out: that would take its place, but not after --
    last = max((parts[n].get("order", 0) for n in values if parts[n]["write"] == "{}"), default=0)
    for name, part in rows:
        instead = any(name in group and {*group} & {*values, *switches} for group in kept_apart)
        before = part.get("order", last + 1) < last and not part.get("omit")
        held = part.get("needed") or before
        if name not in values and name not in switches and (instead or not held):
            continue
        destructive |= part.get("destructive", False)
        words = [part["write"]]
        if part["kind"] != "switch":
            given = values.get(name, placeholder(name))
            given = [given] if isinstance(given, str) else given
            check_values(name, part, given)
            names = [name, *(f"{name}_{i}" for i in range(2, len(given) + 1))]
            if clash := {*names[1:]} & parts.keys():
                raise ValueError(f"{min(clash)} is another value of {command}")
            chosen |= dict(zip(names, given, strict=True))
            again = "{}" if part.get("together") else part["write"]
            forms = [part["write"], *[again] * (len(names) - 1)]
            words = [f'"${n}"'.join(w.rsplit("{}", 1)) for w, n in zip(forms, names, strict=True)]
        path[part.get("early", 0) - 1].extend(words)
    return Line(chosen, " ".join(word for words in path for word in words), destructive)


def check_values(name: str, part: dict[str, Any], given: list[str]) -> None:
    """Refuse values the part can't take. A <placeholder> stands for one that isn't known yet."""
    if not given or (len(given) > 1 and not part["repeats"]):
        raise ValueError(f"{name} takes one value{', as far as known' * (part['repeats'] is None)}")
    for value in given:
        if UNREADABLE.search(value):
            raise ValueError(f"{name} holds characters that can't be seen")
        if PLACEHOLDER.fullmatch(value):
            continue
        if part.get("choices") and value not in part["choices"]:
            raise ValueError(f"{name} must be one of {', '.join(part['choices'])}, not {value!r}")
        # pflag's lists also take several in one value: 0,1,2
        items = value.split(",") if part["repeats"] else [value]
        valid = VALID.get(part["type"] or "")
        if valid and not part.get("choices") and not all(re.fullmatch(valid, i) for i in items):
            raise ValueError(f"{name} must be {part['type']}, not {value!r}")
        if part["kind"] == "positional" and not part.get("raw") and re.match(r"-.", value):
            raise ValueError(f"{name} can't start with a dash: {value!r}")


def read_answer(
    text: str, find: Callable[[str], Table | None]
) -> tuple[Table, str, dict[str, Any], list[str]] | None:
    """Split an answer into its table, command, values and switches; None for ``?``.

    Only the command is looked up here: :func:`build_line` checks the rest.

    Raises:
        ValueError: It isn't one readable line that starts with a command some table has.
    """
    text = text.strip()
    if text == "?":
        return None
    if UNREADABLE.search(text):
        raise ValueError("the answer isn't one line of readable text")
    words = shlex.split(text)
    table = find(words[0]) if words else None
    if table is None:
        raise ValueError(f"no known tool: {text!r}")
    paths = [" ".join(words[:n]) for n in range(len(words), 0, -1)]
    command = next((p for p in paths if p in table["entries"]), None)
    if command is None:
        raise ValueError(f"no known command: {text!r}")
    values: dict[str, list[str]] = {}
    switches = []
    for word in words[len(command.split()) :]:
        name, given, value = word.partition("=")
        if given:
            values.setdefault(name, []).append(value)
        else:
            switches.append(name)
    return table, command, {n: v[0] if len(v) == 1 else v for n, v in values.items()}, switches


def unsaid(value: str, request: str, name: str = "") -> list[str]:
    """The words of a value that the request doesn't have, besides SQL's own in a query."""
    known = SYNTAX
    if QUERY.fullmatch(name) and STATEMENT.match(value):
        known = SYNTAX | SQL | {(c[2] or c[3]).lower() for c in CALL.finditer(value) if not c[1]}
        if SETTINGS.match(value):
            known |= {w.lower() for w in re.findall(r"(\w+)\s*=", value)}
        value = re.sub(r"\b[a-z]\d?\.(?=[a-z_])", "", value)  # o.amount: o is an alias
    elif name == "FILTER":
        known = SYNTAX | FILTER | {*re.findall(r"[a-z]\w*", OWN.sub(" ", value))}
        known |= {*re.findall(r"(?:\bas \$|@)(\w+)", value)}  # `as $x` names x itself
        value = PICKED.sub(" ", value)
        value = re.sub(r"(?<=[a-z_])\.(?=[a-z_])", " ", value)  # .image.tag is two keys
    units = re.sub(r"(\d+)[ -](ms|[smhd])(?:ec|in|our|ay|r)\w*", r"\1\2", request)
    units += " " + re.sub(r"(?i)(\d+) ([kmgt])b\b", r"\1\2", request)  # 100 MB is 100M
    text = " ".join([request, request.replace(" ", "_"), units])
    missing = []
    value = re.sub(r"<[a-z0-9-]+>", "", value)  # a placeholder within a value
    if value not in SAID:
        value = re.sub(r"=(?:true|false)$", "", SETTING.sub("", value))  # header=false: no header
    if name == "SCRIPT":  # an editing script's own letters: s/old/new/g, 5,10p
        value = re.sub(r"^s(?=\W)|(?<=\W)g$|[pd]$", "", value)
    for word in [value] if value in SAID else re.findall(r"\w[\w.-]*", value):
        whole = rf"(?<!\d){word}(?!\d)" if word.isdigit() else re.escape(word.rstrip("."))
        forms = [whole, *([rf"\b(?:{SAID[word]})\b"] if word in SAID else [])]
        if not {word, word.lower()} & known and not re.search("|".join(forms), text, re.I):
            missing.append(word)
    return missing


def invented(value: str, request: str, name: str, part: dict[str, Any]) -> bool:
    """Whether the request doesn't account for a value."""
    if not value.strip():  # "" can be meant for an option, but not for what a command acts on
        return part.get("kind") == "positional" or bool(part.get("needed"))
    if PLACEHOLDER.fullmatch(value) or value in FIXED or value in part.get("choices", ()):
        return False
    if value.lower() in DEFERRED or value.lower() == name.lower():  # "name TBD", "ID=id"
        return True
    if QUERY.fullmatch(name):
        value = CLIENT.sub("", value, count=1)
    said = re.findall(r"\w+", request.lower())
    digits = [str(NUMBERS.index(w)) for w in said if w in NUMBERS]
    digits += [ORDINALS[w] for w in said if w in ORDINALS]
    missing = unsaid(value, " ".join([request, *digits]), name)
    # "config maps" is configmaps, and "the pod x" is pods
    return any(w not in "".join(said) and w.removesuffix("s") not in said for w in missing)


def ground(
    values: dict[str, Any], parts: dict[str, dict[str, Any]], request: str
) -> dict[str, Any]:
    """Put a placeholder in place of each value the request doesn't have."""
    out: dict[str, Any] = {}
    for name, value in values.items():
        given = [value] if isinstance(value, str) else value
        part = parts.get(name, {})  # build_line refuses a name the command lacks
        kept = [placeholder(name) if invented(v, request, name, part) else v for v in given]
        out[name] = kept[0] if isinstance(value, str) else [*dict.fromkeys(kept)]
    return out


def split_query(query: str) -> tuple[dict[str, str], str]:
    """Take the file names and the final limit out of a query: their variables, and the rest.

    The rest is written for the inside of double quotes, so that bash and zsh make the same query of
    it. There are no variables if nothing can be taken out.
    """
    names: dict[str, str] = {}  # value -> variable
    rest, end = "", 0
    for piece in PIECES.finditer(query):
        file, limit = piece.groups()
        if not limit and not (file and FILE.fullmatch(file)):
            continue
        value = limit or file
        if "'" in value or value[0] in "~=":  # the shell expands these two after NAME=
            return {}, ""
        number = f"_{len(names) + 1}" if names else ""
        name = names.setdefault(value, "LIMIT" if limit else f"FILE{number}")
        start, after = piece.span(2 if limit else 1)
        rest += f"{inside(query[end:start])}${name}"
        end = after
    return {name: value for value, name in names.items()}, rest + inside(query[end:])


def values_first(line: Line) -> Line:
    """Give the likely-to-change values within a query their own variables (rule 3)."""
    values, body = line.values, line.body
    for name, query in line.values.items():
        if not (QUERY.fullmatch(re.sub(r"_\d+$", "", name)) and STATEMENT.match(query)):
            continue
        taken, rest = split_query(query)
        if taken and not taken.keys() & values.keys():
            before = values
            values = {}
            for other, value in before.items():
                values |= taken if other == name else {other: value}
            body = body.replace(f'"${name}"', f'"{rest}"')
    return Line(values, body, line.destructive)


def answer_line(text: str, request: str) -> tuple[str, Line] | None:
    """Return the command an answer names and its line, from the shipped tables; None for ``?``.

    Raises:
        ValueError: The answer names something the table lacks, or a value it doesn't take.
        TableError: A shipped table is missing or damaged.
    """
    answer = read_answer(text, load)
    if answer is None:
        return None
    table, command, values, switches = answer
    values = ground(values, parts_of(table, command), request)
    return command, values_first(build_line(table, command, values, switches))
