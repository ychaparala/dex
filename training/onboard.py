#!/usr/bin/env python3
"""Onboard a CLI: read its real help, then generate and check its command table.

    python onboard.py read rpk       # its help and parser, as data -> $NL2SH_CACHE/help/rpk.json
    python onboard.py generate rpk   # that, with commands/rpk.yaml on top -> .../tables/rpk.json
    python onboard.py check rpk      # the lines it gives, against the help and the CLI's parser
    python onboard.py list rpk       # what each command is for and what can change in it

COMMANDS.md describes the table, its corrections and how a request becomes a line. Nothing here
depends on which tool it is: what differs between tools is in tools/<tool>.yaml and
commands/<tool>.yaml. A CLI only runs with --help or --version, and its parser object is loaded only
by nl2sh.py. Generated commands reach only the offline parsers in nl2sh.OFFLINE_PARSERS.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import shutil
import subprocess  # nosec B404  # only its TimeoutExpired is used here
import sys
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations
from pathlib import Path
from typing import Any, NamedTuple

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I leaves the script's folder out
import nl2sh

from dex import safety
from dex.render import PLACEHOLDER, assemble

COMMANDS = nl2sh.ROOT / "commands"

# "Global Flags:", "Options (see below):" or "OPTIONS", not "Both flags accept these formats:"
HEADING = (
    r"\s*(?:(?:[\w-]+ ){{0,3}}(?:{0})(?:\s+(?:\(|\[|for ).*)?\s*:"
    r"|(?-i:[A-Z][\w-]* )?(?-i:[A-Z])(?:{1}))\s*$"
)
FLAG_HEADING = re.compile(HEADING.format("flags|options|optional arguments", "lags|ptions"), re.I)
COMMAND_HEADING = re.compile(HEADING.format("(?:sub)?commands", "ommands|ubcommands"), re.I)
COMMAND_LINE = re.compile(r"(?P<name>[a-z0-9][\w.-]*)(?:\s+(?P<help>\S.*))?$")
FLAG_NAME = re.compile(r"(-(?:-\[no-\])?[^\s,=\[]+)(?:(?:[ =]|(?=\[))(\S+:|.*[^:]))?")
BRACKETED = re.compile(r"<[^>]*>|\[[^\]]*\]+|\{[^}]*\}|\([^)]*\)")
SIMPLE_WORD = re.compile(r"[a-z0-9][a-z0-9-]*")
# How help writes the type of a value: pflag's names, click's, and common placeholders.
TYPES = {
    "int": r"u?int(?:eger)?\d*(?: range)?|number|count",
    "float": r"float\d*|double",
    "duration": "duration",
    "bool": "bool(?:ean)?",
    "text": "string|text|str",
    "path": "path|file(?:name|path)?|dir(?:ectory|path)?",
}
SCALAR = r"(?:string|u?int\d*|float\d+|duration|bool)"
LIST = re.compile(rf"({SCALAR})(?:s|Array|Slice)|stringTo\w+|\w+Slice")  # pflag's lists
VALID = {
    "int": r"-?\d+",
    "float": r"-?\d+(\.\d+)?",
    "duration": r"-?(\d+(\.\d+)?(ns|us|µs|ms|s|m|h))+|0",
    "bool": "(?i)true|false|t|f|1|0",
}
REPEATS = re.compile(
    r"(?i)repeatable|(?:multiple|several) times|more than once|can specify multiple"
    r"|(?:can|may) be repeated"
)
CONFLICT = re.compile(
    r"(?i)(?:incompatible|mutually exclusive|conflicts with|can(?:no|')t be (?:used|combined))"
    r"[^.;)]*"
)
COMMANDISH = re.compile(r"(?i)command|\bcmd\b")
# General words, never a tool's. The first kind marks; the others are only listed for a person.
DESTROYS = re.compile(
    r"(?i)(?<![a-z-])(?:delet|remov|purg|reset|trim|overwrit|drop|destroy|eras|wip(?:e|ing)|truncat"
    r"|prun|clear|uninstall)(?:[a-z]*)(?!-?\w)|(?<![a-z-])clean(?:s|ed|ing)?(?![\w.-])"
)
HARMLESS = re.compile(r"(?i)\b(?:not|never|don't|without)\s+(?:\w+\s+)?$")
MAY_DESTROY = re.compile(
    r"(?i)(?<![a-z])(?:forc(?:e|ibly)|unsafe|replac|alter(?!nat)|modif|revok|unassign|kill|terminat"
    r"|decommission|recreat|rebuild|restor|unmount|failover|mov(?:e|ing)\b)(?![a-z]*ed\b)[a-z]*"
    r"|\b(?:writ|sav)(?:e|es|ing|ten)\b(?=.*\bfile)|\bfile\b(?=.*\bwrit(?:e|ten)\b)"
)
MAY_STOP = re.compile(r"(?i)(?<![a-z])(?:cancel|abort|stop|disabl)(?![a-z]*ed\b)[a-z]*")
WARNING = re.compile(  # looked for in all of a command's help, not only its first line
    r"(?i)[^.]*(?:irreversibl|overwrit|can(?:no|')t be undone|permanently|data loss)[^.]*"
)


# ------------------------------------------------------------------------------------ read the help
def read_flags(line: str) -> list[dict[str, Any]]:
    """The flags a help line introduces, or [] when it isn't a flag line this reader knows."""
    spec, _, text = re.sub(r"\s{2,}", "\0", line.strip(), count=1).partition("\0")
    flags = []
    for side in re.split(r" / (?=-)", spec):  # `--defer / --no-defer` is two flags
        names = [FLAG_NAME.fullmatch(name) for name in re.split(r", (?=-)", side)]
        value = next((m[2] for m in names if m and m[2]), None)
        # Loose words are a description one space after the flag, not a value.
        loose = BRACKETED.sub("", value or "").split()
        listed = all(w.endswith(",") for w in loose[:-1])  # queued, running, failed
        if len(loose) > 1 and not listed and not all(w.isupper() or w == "..." for w in loose):
            return []
        if value and value.endswith(":") and not text:
            return []
        spelled = [m[1] for m in names if m]
        # `--[no-]color`, or argparse's `--color, --no-color`, is two flags that undo each other
        plain = [n.replace("[no-]", "") for n in spelled]
        off = [n.replace("[no-]", "no-") for n in spelled if "[no-]" in n]
        off += [n for n in plain if n.startswith("--no-") and f"--{n[5:]}" in plain]
        equals = {"equals": True} if any(f"{n}=" in side for n in spelled) else {}
        for group in ([n for n in plain if n not in off], off):
            if group:
                flags.append({"names": group, "value": value, "help": text, **equals})
        if None in names:
            return []
    return flags


def read_page(text: str) -> dict[str, Any]:
    """The flags and subcommands a help page lists, and what looks like one but wasn't read."""
    flags: list[dict[str, Any]] = []
    commands: dict[str, dict[str, Any]] = {}
    # argparse ends its usage line with `COMMAND ...` and lists the subcommands under that word
    forms = usage_forms(text)
    word = re.search(r"(?:^| )([^\s\[\]<>]+) \.\.\.$", forms[0]) if forms else None
    over = word[1] if word else None
    unread: list[str] = []
    lines = text.splitlines()
    # `curl --help all` is a bare list of flags, with no heading over it.
    section = "" if any(map(FLAG_HEADING.match, lines)) else "flags"
    column, text_column = 0, 1000  # where this list's entries and their descriptions start
    last: list[dict[str, Any]] = []  # the entries a wrapped description continues
    for line in lines:
        words = line.strip()
        indent = len(line) - len(line.lstrip())
        heading = (
            "flags"
            if FLAG_HEADING.match(line)
            else "commands"
            if COMMAND_HEADING.match(line) or nl2sh.HAS_SUBCOMMANDS.match(line)
            else ""
        )
        if not words:
            last = []
        elif heading or (not indent and not last):
            section = heading or ("arguments" if words.lower().startswith("positional ") else "")
            column, text_column, last = 0, 1000, []
        elif over and words == over and (words[0] == "{" or COMMANDISH.search(words)):
            commands |= {
                name: {"help": ""} for name in words.strip("{}").split(",") if words[0] == "{"
            }
            section, column, text_column, last = "commands", 0, 1000, []
        elif over and section == "commands" and not last and re.match(r"[A-Z][\w -]*:?$", words):
            column = 0  # a title over some of the commands
        elif words[0] == "-" and indent < text_column and (found := read_flags(line)):
            if section:
                flags += found
                last = found
                if found[0]["help"]:
                    text_column = min(text_column, line.index(found[0]["help"]))
            elif found[0]["help"]:
                unread.append(words)
        elif section == "commands" and indent == (column or indent) and words[0] != "-":
            column = indent
            if m := COMMAND_LINE.match(words):
                last = [{"help": m["help"] or ""}]
                commands[m["name"]] = last[0]
            else:
                unread.append(words)
                last = []
        # A flag with a description of its own is not part of the one above it.
        elif last and (
            words[0] != "-" or (indent >= text_column and not re.match(r"--?\w.*?\s{2,}\S", words))
        ):
            for entry in last:
                entry["help"] = f"{entry['help']} {words}".strip()
        elif section in ("flags", "commands") or (
            not section and re.match(r" {2}[a-z][\w-]* {2,}\S", line)
        ):
            unread.append(words)
    known = {name for flag in flags for name in flag["names"]}
    return {
        "flags": flags,
        "commands": {name: entry["help"] for name, entry in commands.items()},
        # An example that shows a flag the page also lists is not a loss.
        "unparsed": [w for w in unread if not (f := read_flags(w)) or not known & {*f[0]["names"]}],
    }


def usage_forms(text: str) -> list[str]:
    """Each way to call a command that its help's usage block shows, on one line each."""
    block = re.search(
        r"(?m)^(?:[Uu]sage:|USAGE:?(?=\s*\n))\s*(\S[^\n]*(?:\n[ \t]+\S[^\n]*)*)", text
    )
    forms: list[str] = []
    for line in block[1].splitlines() if block else []:
        if (flags := read_flags(line)) and flags[0]["help"]:
            break  # curl lists its flags right under the usage line
        words = line.split()
        words = words[1:] if words[0] == "or:" else words
        if forms and words[:1] != forms[0].split()[:1]:
            forms[-1] += " " + " ".join(words)  # argparse wraps a long line
        else:
            forms.append(" ".join(words))
    return forms


def about(text: str) -> str:
    """The first paragraph of a help page that is prose."""
    for block in re.split(r"\n\s*\n", text):
        first = block.strip().split("\n")[0]
        if first and not re.match(r"(?i)usage\b|-", first) and not first.endswith(":"):
            return " ".join(block.split())
    return ""


def read_cli(exe: str, val: nl2sh.Validators, more: str) -> dict[str, Any]:
    """Every command the CLI's help leads to. `more` is what shows all flags after --help."""
    tree: dict[str, dict[str, Any]] = {}

    def add(name: str, summary: str) -> dict[str, str]:
        """Read one command's page into the tree; return its subcommands and their help."""
        entry = tree[name] = {"help": summary, "usage": [], "flags": [], "unparsed": []}
        words = name.split()
        try:
            code, text = val._help(exe, [*words[1:], "--help", *more.split()])
            text = text.replace(str(val.tmp / "home"), "$HOME")  # a new folder on each run
            forms = usage_forms(text)
            if more and not forms:  # curl shows its usage line only in the short help
                short, brief = val._help(exe, [*words[1:], "--help"])
                forms = usage_forms(brief)
                if short or not forms:
                    entry["unparsed"].append(f"no usage line; plain --help exited with {short}")
        except subprocess.TimeoutExpired:
            entry["failed"] = "--help timed out"
            return {}
        entry["usage"] = forms
        if code:
            entry["failed"] = f"--help exited with {code}"
            return {}
        # A wrong subcommand can print its parent's page. The CLI's own page can't be another's.
        if len(words) > 1 and (not forms or forms[0].split()[: len(words)] != words):
            entry["failed"] = "--help printed no usage line for this command"
            return {}
        page = read_page(text)
        entry["flags"] = page["flags"]
        entry["unparsed"] += page["unparsed"]
        prose = " ".join(re.split(r"(?m)^\s*(?:[Uu]sage\b|USAGE\b|--?\w)", text)[0].split())
        if warning := WARNING.search(prose):
            entry["warning"] = warning[0].strip()
        if not summary or summary.endswith("..."):  # click cuts a long line short
            entry["help"] = about(text) or summary
        # A page with a command heading takes no other word, even if no command could be read.
        entry["group"] = bool(page["commands"] or nl2sh.HAS_SUBCOMMANDS.search(text))
        return {f"{name} {sub}": line for sub, line in page["commands"].items()}

    level = {Path(exe).name: ""}
    while level:
        with ThreadPoolExecutor(4) as pool:
            pages = pool.map(add, level, level.values())
            level = {sub: line for page in pages for sub, line in page.items()}
    return dict(sorted(tree.items()))


def locate(tool: str, cfg: dict[str, Any], val: nl2sh.Validators) -> tuple[str, str]:
    """The CLI's path and version: the newest pinned one, or what PATH has when none is pinned."""
    binary = cfg["binaries"][0]
    if cfg.get("versions"):
        version = str(cfg["versions"][0]["version"])
        exe = nl2sh.env_dir(tool, version) / "bin" / binary
        if not exe.exists():
            sys.exit(f"{exe} is missing; run: python nl2sh.py setup-envs --only {tool}")
        return str(exe), version
    found = shutil.which(binary)
    if not found:
        sys.exit(f"{binary} is not on PATH, and tools/{tool}.yaml pins no version of it")
    number = re.search(r"\d+(?:\.\d+)+", val._help(found, ["--version"])[1])
    return found, number[0] if number else "unknown"


def cache_file(kind: str, tool: str) -> Path:
    """Where a CLI's help and its table are kept. Not committed: vendors own their help text."""
    return nl2sh.CACHE / kind / f"{tool}.json"


# ------------------------------------------------------------------------------- generate the table
def value_type(shown: str) -> str | None:
    """The type a help page or a parser names, or None when the name is none we know."""
    word = re.sub(r"\[=.*", "", shown).strip("<>[]")
    if m := LIST.fullmatch(word):
        word = m[1] or word
    return next((k for k, names in TYPES.items() if re.fullmatch(f"(?i:{names})", word)), None)


def read_value(shown: str) -> dict[str, Any]:
    """What the syntax of a flag's value says: its type, choices, and whether it repeats."""
    word = re.sub(r"\[=.*", "", shown)
    items = re.split(r"\s*[|,]\s*", word.strip("[](){}"))
    listed = word[:1] in {*"[({"} or ", " in word
    if not (listed and (len(items) > 1 or word[0] == "{") and not word.isupper()):
        items = []
    items = items if all(re.fullmatch(r"[\w.:+-]+", item) for item in items) else []
    repeats = True if LIST.fullmatch(word) or "..." in word else None
    if re.fullmatch(SCALAR, word):
        repeats = False  # pflag has another name for the types that take several
    return {"type": "text" if items else value_type(shown), "choices": items, "repeats": repeats}


def named(text: str) -> str:
    """A variable name from a flag or a metavar."""
    name = re.sub(r"\W+", "_", text).strip("_").upper()
    return name if re.match("[A-Z]", name) else f"OPT_{name}"


def usage_words(form: str) -> list[str]:
    """A usage line split at the spaces outside its brackets."""
    words, depth = [""], 0
    for ch in form:
        depth += (ch in "[({<") - (ch in "])}>")
        if ch == " " and depth <= 0:
            words.append("")
        else:
            words[-1] += ch
    return [word for word in words if word]


def read_usage(form: str, flags: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments and flags a usage line shows, without its command.

    Brackets alone prove nothing: rpk and helm put them around arguments they need. Only a line that
    lists its flags one by one, as argparse writes it, also says what isn't needed or can't repeat.
    """
    exact = "[-h]" in form or "[--help]" in form
    out: dict[str, Any] = {"arguments": {}, "bare": [], "optional": [], "apart": [], "unread": []}
    found = out["arguments"]

    def walk(words: list[str], bracketed: bool) -> None:
        value_of = None
        for word in words:
            inner, repeats, optional = word, False, bracketed
            while (m := re.fullmatch(r"(.*?)\s*(?:\.\.\.|…|\+)", inner)) or (
                m := re.fullmatch(r"(\[)(.*)\]|<([^<>]*)>|\(([^()]*)\)", inner)
            ):
                repeats |= m.re.groups == 1
                optional |= m.re.groups > 1 and m[1] == "["
                inner = next((g for g in m.groups()[m.re.groups > 1 :] if g is not None), "")
            settled = re.search(
                r"(?i)\b(?:options|flags)\b" + r"|\b(?:option|flag)\b" * optional, inner
            )
            if value_of and not inner.startswith("-") and not settled:
                if value_of not in flags:
                    out["unread"].append(f"{value_of} {word}: it lists no flag {value_of}")
                value_of = None
                continue
            value_of = None
            parts = usage_words(inner)
            if inner == "--" and word == inner:
                out["unread"].append("what follows --")  # another program's words
                return
            if inner.startswith("-"):
                names = [w for w in re.split(r"[\s|=]+", inner) if w.startswith("-")]
                if " | " in inner:
                    out["apart"].append(names)
                elif inner == word:
                    out["bare"] += names[:1]
                    flag = flags.get(names[0]) if names else None
                    value_of = names[0] if names and (not flag or flag["value"]) else None
                    if "=" in inner:
                        value_of = None
                else:
                    out["optional"] += names[:1]
            elif not inner and repeats and found:
                found[list(found)[-1]]["repeats"] = True
            elif len(parts) > 1 and any(w[0] in "[<" for w in parts):  # [REPO1 [REPO2 ...]]
                walk(parts, optional)
            elif inner and not settled:
                name = named(inner)
                one = re.sub(r"_?\d+$", "", name)
                before = next((n for n in found if re.sub(r"_?\d+$", "", n) == one), None)
                if before and repeats:  # file [file ...]
                    found[one] = {**found.pop(before), "repeats": True}
                elif re.search(r"[A-Za-z]", inner) and name not in found:
                    needed = True if not optional else False if exact else None
                    several = True if repeats else False if exact else None
                    found[name] = {**read_value(inner), "needed": needed, "repeats": several}
                else:
                    out["unread"].append(word)

    walk(usage_words(form), bracketed=False)
    out["exact"] = exact
    return out


def flag_facts(flag: dict[str, Any], usage: dict[str, Any]) -> dict[str, Any]:
    """What the help says about a flag's value. None is what it doesn't say."""
    text, facts = flag["help"], read_value(flag["value"])
    default = re.search(r"""[(\[]default:? ["']?(.*?)["']?[)\]]""", text)
    needed = None
    if re.search(r"(?i)[(\[]required[)\]]", text):
        needed = True
    elif {*flag["names"]} & {*usage["bare"]} and (usage["exact"] or len(usage["bare"]) == 1):
        needed = True  # several without brackets may be alternatives
    elif default or ({*flag["names"]} & {*usage["optional"]} and usage["exact"]):
        needed = False
    if REPEATS.search(text):
        facts["repeats"] = True
    facts |= {
        "needed": needed,
        "default": default[1] if default and default[1][:1] != "[" else None,
    }
    if m := re.search(
        r"(?i)(?:allowed values|one of):? ((?:[\w-]+, (?:or )?)+(?:or )?[\w-]+)", text
    ):
        facts["choices"] = facts["choices"] or re.split(r", (?:or )?| or ", m[1])
    if not facts["type"] and named(flag["value"]) not in {named(n) for n in flag["names"]}:
        facts["type"] = flag["value"].strip("<>")  # says something, though not a type we can test
    return facts


class Parts(dict[str, dict[str, Any]]):
    """What can change in a command: NAME for a part with a value, name for a switch."""

    def __init__(self, disagree: Callable[[str], None]) -> None:
        """Start empty; `disagree` hears where the help and the parser differ."""
        super().__init__()
        self.of: dict[str, list[str]] = {}  # the parts each flag gave
        self.disagree = disagree

    def put(
        self,
        name: str,
        kind: str,
        write: str,
        facts: dict[str, Any],
        known: Any = None,
        **more: Any,
    ) -> str:
        """Add one record, under a name nothing else has. The parser object wins over the help."""
        while name in self or (kind != "switch" and nl2sh.reserved_name(name)):
            name += "-flag" if kind == "switch" else "_VALUE"
        part = {"kind": kind, "write": write, **facts}
        if known and kind != "switch":
            stated = {k: known[k] for k in ("needed", "repeats", "choices", "default")}
            kind_of = value_type(known["type"]) or ("text" if known["choices"] else None)
            stated["type"] = kind_of or known["type"].lower() or part.get("type")
            for key, value in stated.items():
                old = part.get(key)
                if (
                    key != "default"
                    and not (key == "type" and not {old, value} <= TYPES.keys())
                    and old not in (None, "", [], value)
                    and not (key == "choices" and sorted(old) == sorted(value))
                ):
                    self.disagree(f"{name}: {key} is {old} in its help, {value} in its parser")
            part |= {k: v for k, v in stated.items() if k != "default" or v is not None}
            part["together"] = known.get("together")
        always = {} if kind == "switch" else {k: part.get(k) for k in ("type", "needed", "repeats")}
        self[name] = {k: v for k, v in (part | more).items() if v not in (None, "", [], False)}
        self[name] |= always
        return name

    def flag(self, flag: dict[str, Any], usage: dict[str, Any], **more: Any) -> None:
        """Add the part a flag stands for, or two if it works with and without a value."""
        long = [n for n in flag["names"] if n.startswith("--")]
        spelled, text, value = (long or flag["names"])[0], flag["help"], flag["value"]
        word, name, known = shlex.quote(spelled), spelled.lstrip("-"), flag.get("known")
        optional = bool(value and re.search(r"\[=|^\[\w+\]$", value)) or (known or {}).get(
            "optional"
        )
        given = []
        if name.startswith("no-") and f"--{name[3:]}" in self.of:
            text = f"Turns off {name[3:]}."
        if not value or optional:
            given.append(self.put(name, "switch", word, {"help": text}, **more))
        if value:
            label = name if long or value_type(value) else value
            joint = "=" if "[=" in value or flag.get("equals") else " "
            facts = {"help": text, **flag_facts(flag, usage)}
            given.append(
                self.put(named(label), "value", f"{word}{joint}{{}}", facts, known, **more)
            )
        elif "(default true)" in text:  # a Go flag that is on unless it is turned off
            off = {"help": f"Turns off {name}."}
            given.append(self.put(f"no-{name}", "switch", f"{word}=false", off, **more))
        self.of |= dict.fromkeys(flag["names"], given)

    def conflicts(self, flags: list[dict[str, Any]], groups: list[list[str]]) -> list[list[str]]:
        """The parts that undo each other, or that the usage or a flag's help keeps apart."""
        found = [[f"--{n[5:]}", n] for n in self.of if n.startswith("--no-")] + groups
        for flag in flags:
            for clause in CONFLICT.findall(flag["help"]):
                others = re.findall(r"(?<![\w-])--?[A-Za-z][\w-]*", clause)
                found += [[flag["names"][0], other] for other in others]
        apart = [sorted({p for n in names for p in self.of.get(n, [])}) for names in found]
        apart += [names for names in self.of.values() if len(names) > 1]
        return [g for i, g in enumerate(apart) if len(g) > 1 and g not in apart[:i]]

    def plain(self, text: str) -> str:
        """A help text with the names of the parts in place of the flags it mentions."""
        return re.sub(
            r"(?<![\w-])--?[A-Za-z][\w-]*",
            lambda m: self.of.get(m[0], [m[0].lstrip("-")])[-1],
            text,
        )

    def explained(self) -> dict[str, dict[str, Any]]:
        """The parts as plain data, with their help in a reader's words."""
        return {
            name: part | ({"help": self.plain(part["help"])} if "help" in part else {})
            for name, part in self.items()
        }


class Generated(NamedTuple):
    """A command table, what is wrong with it, and what a person should look at."""

    table: dict[str, Any]
    errors: list[str]
    gaps: list[str]
    notes: dict[str, list[str]]


def with_parser(saved: dict[str, Any], note: Callable[[str, str], None]) -> dict[str, Any]:
    """The help pages, with what the CLI's parser object states about each command and flag."""
    pages, parser = dict(saved["commands"]), saved.get("parser") or {}
    for name in pages.keys() - parser.keys() if parser else ():
        note("in its help, but not in its parser", name)
    for name, command in parser.items():
        page = pages.get(name, {"failed": "not in the help"})
        if "failed" in page:
            if command["hidden"]:
                continue
            note("not in its help, taken from its parser", name)
            page = {"help": command["help"], "usage": [], "flags": [], "unparsed": []}
        flags = [dict(flag) for flag in page["flags"]]
        for known in command["params"]:
            same = [f for f in flags if {*f["names"]} & {*known["names"]}]
            for flag in same:
                flag["known"] = known
            if (
                known["names"]
                and not same
                and not known["hidden"]
                and "--help" not in known["names"]
            ):
                note("flag not in its help, taken from its parser", f"{name} {known['names'][-1]}")
                value = None if known["switch"] else known["type"] or known["dest"].upper()
                flags.append(
                    {"names": known["names"], "value": value, "help": known["help"], "known": known}
                )
        arguments = [k for k in command["params"] if not k["names"]]
        pages[name] = {**page, "group": command["group"], "flags": flags, "arguments": arguments}
    return dict(sorted(pages.items()))


def shared_flags(tree: dict[str, Any], root: str) -> tuple[list[Any], list[Any]]:
    """The flags every command takes, and the CLI's own that go before the command word."""
    pages = [page["flags"] for name, page in tree.items() if name != root]
    known = [{name for flag in page for name in flag["names"]} for page in pages]
    own = [f for f in tree[root]["flags"] if not {"--help", "--version"} & {*f["names"]}]
    shared = [
        flag
        for flag in own
        if pages and all({*flag["names"]} <= n for n in known) and any(flag in p for p in pages)
    ]
    # `docker [OPTIONS] COMMAND`. Elsewhere a flag only the CLI's own page has is for it alone.
    usage = " ".join(tree[root]["usage"][:1])
    leading = re.search(r"(?i)\[[^\]]*(?:\boptions?|\bflags?|-\w)[^\]]*\] .*command", usage)
    early = own if pages and leading else []
    return shared, [f for f in early if not any({*f["names"]} & names for names in known)]


def missed(name: str, page: dict[str, Any], tree: dict[str, Any]) -> str | None:
    """Why a page seems to have subcommands that weren't read, or None."""
    if page["group"]:
        below = any(n.startswith(f"{name} ") for n in tree)
        return None if below else "it has a list of subcommands, but none was read"
    first = next(iter(page["read"]["arguments"]), "")
    line = " ".join(page["usage"])
    if "arguments" in page or name.endswith(" help"):  # its parser says it has none; `help COMMAND`
        return None
    if COMMANDISH.search(first) or re.search(r"\{[^}]*\} \.\.\.$", line):
        return f"its usage line asks for a subcommand, but none was read: {line}"
    return None


def generate(tool: str, saved: dict[str, Any], fixes: dict[str, Any]) -> Generated:
    """The table that a CLI's saved help, its parser and its corrections give."""
    notes: dict[str, list[str]] = {}

    def note(what: str, where: str) -> None:
        notes.setdefault(what, []).append(where)

    pages = with_parser(saved, note)
    tree = {name: page for name, page in pages.items() if "failed" not in page}
    root = min(pages, key=len)
    if root not in tree:
        return Generated({}, [f"{root}: {pages[root]['failed']}"], [], {})
    outside = tuple(f"{group} " for group in fixes.get("left_out", {}))
    settled = fixes.get("commands", {})
    gaps = [
        f"{name}: {page['failed']}"
        for name, page in pages.items()
        if "failed" in page and not f"{name} ".startswith(outside)
    ]
    for name, page in tree.items():
        flags = {n: f for f in page["flags"] for n in f["names"]}
        read = [read_usage(form.partition(name)[2], flags) for form in page["usage"]]
        # a CLI can show several forms; the first with arguments counts
        page["read"] = next((r for r in read if r["arguments"]), (read or [read_usage("", {})])[0])
        for form, other in zip(page["usage"], read, strict=True):
            for words in other["unread"]:
                note(f"usage not fully read: {words}", name)
            if not page["group"] and other["arguments"].keys() - page["read"]["arguments"].keys():
                note(f"usage not fully read: {form}", name)
        why = missed(name, page, tree)
        known = settled.get(name, {}).get("options", {})
        if why and not known.keys() & page["read"]["arguments"].keys():
            gaps.append(f"{name}: {why}")
    shared, early = shared_flags(tree, root)
    common = Parts(lambda what: note(what, "every command"))
    for flag in shared:
        common.flag(flag, tree[root]["read"])
    for flag in early:
        common.flag(flag, tree[root]["read"], early=True)
    # `dbt run --version` works too, but the version is the CLI's own.
    version = [f for f in tree[root]["flags"] if "--version" in f["names"]]
    single = {n for page in tree.values() for n in page["read"]["arguments"]}
    entries: dict[str, Any] = {}
    for name, page in tree.items():
        skip = [*shared, *early, *(version if name != root else [])]
        own = [f for f in page["flags"] if f not in skip and "--help" not in f["names"]]
        if page["group"]:
            below = [p["flags"] for n, p in tree.items() if n.rpartition(" ")[0] == name]
            own = [f for f in own if f in version or not below or not all(f in c for c in below)]
            if not own:
                # The help doesn't say whether it does anything but print itself.
                note("no entry, only subcommands and no flag of its own", name)
                continue
        parts = Parts(lambda what, name=name: note(what, name))  # type: ignore[misc]
        found = {} if page["group"] else page["read"]["arguments"]
        if not page["group"] and "arguments" in page:
            stated = page["arguments"]
            names = [*found]
            if len(found) != len(stated):
                note("arguments taken from its parser, its usage line shows others", name)
                names = [named(k["dest"]) for k in stated]
            found = {n: found.get(n, {}) | {"known": k} for n, k in zip(names, stated, strict=True)}
        for order, (argument, facts) in enumerate(found.items(), 1):
            known = facts.pop("known", None) if "known" in facts else None
            if argument.endswith("S") and argument[:-1] in single:
                argument = argument[:-1]  # TOPICS here is TOPIC elsewhere
            text = {"help": known["help"]} if known else {}
            parts.put(argument, "positional", "{}", {**text, **facts}, known, order=order)
        for flag in own:
            parts.flag(flag, page["read"])
        parts.of = {**common.of, **parts.of}
        apart = [g for g in parts.conflicts(own, page["read"]["apart"]) if {*g} & parts.keys()]
        entries[name] = {"purpose": parts.plain(page["help"]), "parts": parts.explained()}
        entries[name] |= {"apart": apart} if apart else {}
    errors = []
    for group in fixes.get("left_out", {}):
        gone = [name for name in pages if f"{name} ".startswith(f"{group} ")]
        if not gone:
            errors.append(f"left_out names {group}, but it leaves no command out")
        for name in gone:
            entries.pop(name, None)
    table = {
        "tool": tool,
        "version": saved["version"],
        "root": root,
        "options": common.explained(),
        "apart": common.conflicts([*shared, *early], []),
        "entries": entries,
    }
    errors += correct(table, fixes)
    if not errors:
        mark(table, tree, note)
    for name, entry in entries.items():
        if not entry["purpose"]:
            note("no purpose in its help", name)
    return Generated(table, errors, gaps, dict(sorted(notes.items())))


def correct(table: dict[str, Any], fixes: dict[str, Any]) -> list[str]:
    """Put the corrections into the table; say which ones name something that isn't there."""
    errors, everywhere = [], [table["options"], *(e["parts"] for e in table["entries"].values())]
    for name, change in fixes.get("options", {}).items():
        having = [parts[name] for parts in everywhere if name in parts]
        for part in having:
            part.update(change)
        if not having:
            errors.append(f"options names {name}, but no command has it")
    for name, change in fixes.get("commands", {}).items():
        entry = table["entries"].get(name)
        if not entry:
            errors.append(f"commands names {name}, but the table has no such command")
            continue
        parts = entry["parts"]
        for argument, facts in change.get("arguments", {}).items():
            inside = [n for n, p in parts.items() if p["kind"] == "positional"]
            if argument in parts or not 1 <= facts["order"] <= len(inside) + 1:
                errors.append(f"{name} has {argument} already, or no place {facts['order']} for it")
                continue
            for other in inside[facts["order"] - 1 :]:
                parts[other]["order"] += 1
            unknown = {"type": None, "needed": None, "repeats": None}
            parts[argument] = {"kind": "positional", "write": "{}", **unknown, **facts}
        for option, more in change.get("options", {}).items():
            if option in parts:
                parts[option].update(more)
            else:
                errors.append(f"{name} has no option {option}")
        for group in change.get("apart", []):
            if lost := [n for n in group if n not in parts]:
                errors.append(f"{name} has no option {', '.join(lost)}")
            else:
                entry["apart"] = [*entry.get("apart", []), group]
        entry.update({k: v for k, v in change.items() if k in ("purpose", "destructive")})
    return errors


def mark(table: dict[str, Any], tree: dict[str, Any], note: Callable[[str, str], None]) -> None:
    """Mark what looks destructive and isn't settled by a correction; note the uncertain ones."""

    def guess(where: str, item: dict[str, Any], name: str, text: str, line: Line) -> None:
        if "destructive" in item:
            return
        word = DESTROYS.search(name.replace("-", " ").replace("_", " "))
        # Some rules need a word after the option.
        if (
            safety.check(line.text)
            or safety.check(f"{line.text} -")
            or (word and not word[0].lower().endswith("ed"))
        ):
            item["destructive"] = True
        elif found := DESTROYS.search(text):
            before = text[: found.start()]
            # "lists deleted topics" and "does not delete" describe; "is deleted" and "deletes" act
            acts = not found[0].lower().endswith("ed") or re.search(
                r"\b(?:be|is|are|gets?) $", before
            )
            # an argument's text says what it is; what happens to it is in the command's
            if acts and not HARMLESS.search(before) and item.get("kind") != "positional":
                item["destructive"] = True
                note(f"marked destructive for {found[0]!r}: {text}", where)
            else:
                note(f"not marked, but says {found[0]!r}: {text}", where)
        elif (found := word or MAY_DESTROY.search(f"{name} {text}")) or (
            "purpose" in item and (found := MAY_STOP.search(f"{name} {text}"))
        ):
            note(f"not marked, but says {found[0]!r}: {text}", where)
        elif "purpose" in item and (warning := tree[where].get("warning")):
            note(f"not marked, but its help warns: {warning}", where)

    for name, entry in table["entries"].items():
        guess(name, entry, name.rpartition(" ")[2], entry["purpose"], example_line(table, name, ()))
        if not entry.get("destructive"):  # a destructive command covers its options
            for option, part in entry["parts"].items():
                line = example_line(table, name, (option,))
                guess(f"{name} [{option}]", part, option, part.get("help", ""), line)
    if host := carrier(table):
        for option, part in table["options"].items():
            line = example_line(table, host, (option,))
            guess(f"every command [{option}]", part, option, part.get("help", ""), line)


# ------------------------------------------------------------------------ from a request to a line
class Line(NamedTuple):
    """A command in dex's form: the values first, then the command that uses them."""

    values: dict[str, str]
    body: str
    destructive: bool

    @property
    def text(self) -> str:
        """The line as dex prints it."""
        return assemble([{"name": name} for name in self.values], self.values, self.body)


def build_line(
    table: dict[str, Any],
    command: str,
    values: Mapping[str, str | list[str]],
    switches: Iterable[str] = (),
) -> Line:
    """The line for a command with these values and switches. Raises ValueError on what it lacks."""
    if command not in table["entries"]:
        raise ValueError(f"no command {command!r}")
    entry, switches = table["entries"][command], [*switches]
    parts = {n: p for n, p in table["options"].items() if n not in entry["parts"]} | entry["parts"]
    for name in [*values, *switches]:
        if name not in parts or (parts[name]["kind"] == "switch") != (name not in values):
            kind = "value" if name in values else "switch"
            raise ValueError(f"{command} has no {kind} {name!r}")
    for group in [*table["apart"], *entry.get("apart", [])]:
        if len(both := [n for n in group if n in values or n in switches]) > 1:
            raise ValueError(f"{' and '.join(both)} don't go together")
    chosen: dict[str, str] = {}
    early: list[str] = []
    late: list[str] = []
    ordered = sorted(parts.items(), key=lambda item: item[1].get("order", len(parts)))
    destructive = entry.get("destructive", False)
    # an argument before a given one can't be left out: the next would take its place
    last = max((parts[n].get("order", 0) for n in values), default=0)
    for name, part in ordered:
        held = part.get("needed") or part.get("order", last + 1) < last
        if name not in values and name not in switches and not held:
            continue
        destructive |= part.get("destructive", False)
        words = [part["write"]]
        if part["kind"] != "switch":
            given = values.get(name, f"<{name.lower().replace('_', '-')}>")
            given = [given] if isinstance(given, str) else given
            check_values(name, part, given)
            names = [name, *(f"{name}_{i}" for i in range(2, len(given) + 1))]
            if clash := {*names[1:]} & parts.keys():
                raise ValueError(f"{min(clash)} is another value of {command}")
            chosen |= dict(zip(names, given, strict=True))
            again = "{}" if part.get("together") else part["write"]
            forms = [part["write"], *[again] * (len(names) - 1)]
            words = [f'"${n}"'.join(w.rsplit("{}", 1)) for w, n in zip(forms, names, strict=True)]
        (early if part.get("early") else late).extend(words)
    first, _, rest = command.partition(" ")
    return Line(chosen, " ".join(filter(None, [first, *early, rest, *late])), destructive)


def check_values(name: str, part: dict[str, Any], given: list[str]) -> None:
    """Refuse values the part can't take. A <placeholder> stands for one that isn't known yet."""
    if not given or (len(given) > 1 and not part["repeats"]):
        raise ValueError(
            f"{name} takes one value" + (", as far as known" * (part["repeats"] is None))
        )
    for value in given:
        if PLACEHOLDER.fullmatch(value):
            continue
        if part.get("choices") and value not in part["choices"]:
            raise ValueError(f"{name} must be one of {', '.join(part['choices'])}, not {value!r}")
        # pflag's lists also take several in one value: 0,1,2
        items = value.split(",") if part["repeats"] else [value]
        valid = VALID.get(part["type"] or "")
        if valid and not part.get("choices") and not all(re.fullmatch(valid, i) for i in items):
            raise ValueError(f"{name} must be {part['type']}, not {value!r}")
        if part["kind"] == "positional" and re.match(r"-.", value):
            raise ValueError(f"{name} can't start with a dash: {value!r}")


# ---------------------------------------------------------------------------------- check the table
def carrier(table: dict[str, Any]) -> str | None:
    """A command to try the shared options on: one that isn't destructive by itself."""
    entries = table["entries"].items()
    names = (n for n, e in entries if n != table["root"] and not e.get("destructive"))
    return next(names, None)


def example(name: str, part: dict[str, Any]) -> str:
    """A value to check a part with: its first choice, its default, or one of its type."""
    if part.get("choices"):
        return str(part["choices"][0])
    default, valid = str(part.get("default", "")), VALID.get(part["type"] or "")
    if re.fullmatch(valid or r"\w[\w.:/-]*", default):
        return default
    samples = {"int": "1", "float": "1", "duration": "1s", "bool": "true"}
    return samples.get(part["type"] or "", f"<{name.lower().replace('_', '-')}>")


def example_line(table: dict[str, Any], command: str, chosen: Iterable[str]) -> Line:
    """The command with these parts and its needed ones, with two values where it takes several."""
    parts = table["options"] | table["entries"][command]["parts"]
    needed = [n for n, p in table["entries"][command]["parts"].items() if p.get("needed")]
    names = dict.fromkeys([*needed, *chosen])
    values = {
        n: [example(n, parts[n])] * (2 if parts[n]["repeats"] and n in chosen else 1)
        for n in names
        if parts[n]["kind"] != "switch"
    }
    return build_line(table, command, values, [n for n in names if n not in values])


def compatible(names: Iterable[str], table: dict[str, Any], command: str) -> list[str]:
    """The names in order, without those kept apart from an earlier one."""
    entry, kept = table["entries"][command], list[str]()
    for name in names:
        groups = [g for g in [*table["apart"], *entry.get("apart", [])] if name in g]
        if not any({*group} & {*kept} for group in groups):
            kept.append(name)
    return kept


def misfits(item: Any, optional: Mapping[str, type]) -> list[str]:
    """What is wrong with one mapping's fields: unknown, of the wrong type or empty."""
    if not isinstance(item, dict):
        return [f"not a mapping: {item!r}"]
    return [
        f"unknown field {name}"
        if name not in optional
        else f"{name} must be {KINDS[optional[name]]}"
        for name, value in item.items()
        if name not in optional
        or type(value) is not optional[name]
        or not str(value).strip()
        or (isinstance(value, str) and len(value.splitlines()) > 1)
    ]


KINDS = {
    str: "one line of text",
    list: "a list",
    dict: "a mapping",
    bool: "true or false",
    int: "a number",
}
FIXES = {"help": str, "left_out": dict, "options": dict, "commands": dict}
COMMAND_FIX = {
    "purpose": str, "destructive": bool, "apart": list, "options": dict, "arguments": dict,
}  # fmt: skip
OPTION_FIX = {"help": str, "destructive": bool, "needed": bool, "repeats": bool}


def fix_errors(fixes: Any) -> list[str]:
    """What is wrong with the corrections on their own, before they meet the help."""
    if errors := misfits(fixes, FIXES):
        return errors
    errors = [
        f"help takes simple words, not {w!r}"
        for w in fixes.get("help", "").split()
        if not SIMPLE_WORD.fullmatch(w)
    ]
    for group, reason in fixes.get("left_out", {}).items():
        if not isinstance(reason, str) or not reason.strip():
            errors.append(f"left_out gives no reason for {group}")
    options = [("options", fixes.get("options", {}), OPTION_FIX)]
    for name, change in fixes.get("commands", {}).items():
        if found := misfits(change, COMMAND_FIX):
            errors += [f"{name}: {e}" for e in found]
            continue
        options.append((name, change.get("options", {}), OPTION_FIX))
        options.append((name, change.get("arguments", {}), OPTION_FIX | {"order": int}))
        for argument, facts in change.get("arguments", {}).items():
            if not re.fullmatch(r"[A-Z][A-Z0-9_]*", str(argument)) or nl2sh.reserved_name(argument):
                errors.append(f"{name}: an argument's name is in capitals, and not {argument}")
            if isinstance(facts, dict) and not {"order", "help"} <= facts.keys():
                errors.append(f"{name}, {argument}: a missing argument needs its order and help")
        for group in change.get("apart", []):
            texts = isinstance(group, list) and all(isinstance(n, str) and n for n in group)
            if not texts or len(group) < 2:
                errors.append(f"{name}: apart must be lists of two or more names")
        if change.get("destructive") is False and re.search(r"\b(?:delete|reset)\b", name):
            errors.append(f"{name}: a delete or reset stays marked destructive")
    for where, changes, fields in options:
        for name, change in changes.items():
            errors += [f"{where}, {name}: {e}" for e in misfits(change, fields)]
    return errors


def help_error(command: str, tree: dict[str, Any]) -> str | None:
    """Where a command disagrees with the CLI's collected help, or None."""
    path, *rest = shlex.split(command)
    if path not in tree:
        return f"{path} is not this CLI"
    while rest:
        word = rest.pop(0)
        if not word.startswith("-"):
            if f"{path} {word}" in tree:
                path = f"{path} {word}"
            elif tree[path]["group"]:  # nor may nl2sh.py's walk down the subcommands meet this word
                return f"{path} has no command {word}"
            continue
        name, attached, value = word.partition("=")
        flag = next((f for f in tree[path]["flags"] if name in f["names"]), None)
        if not flag:
            return f"{path} has no flag {name}"
        off = value == "false" and "(default true)" in flag["help"]
        if attached and not flag["value"] and not off:
            return f"{path} {name} takes no value"
        if flag["value"] and not re.search(r"\[=|^\[\w+\]$", flag["value"]) and not attached:
            if not rest:
                return f"{path} {name} needs a value"
            rest.pop(0)
    return None


def parser_errors(
    every: list[Line], exe: str, val: nl2sh.Validators
) -> tuple[list[str], dict[str, str]]:
    """What the CLI's own offline parser rejects, and the lines whose made-up value it refuses."""
    val.split = nl2sh.prediction_words  # nothing generated reaches bash eval

    def parse(line: Line) -> tuple[str, str]:
        names = [{"name": k} for k in line.values]
        row = {"values": line.values, "_vars": names, "_body": line.body}
        parser, status, error = val.run(row, Path(exe).parent)
        return ("fail", error or "no parser took it") if parser == "bash" else (status, error or "")

    with ThreadPoolExecutor(4) as pool:
        results = list(zip(every, pool.map(parse, every), strict=True))
    errors, refused = [], {}
    for line, (status, why) in results:
        made_up = [v for v in map(nl2sh.dummy_for, line.values.values()) if v in why]
        # A refused argument may be a subcommand the help reader missed, so that is no excuse.
        about_value = re.search(r"(?i)\b(?:invalid|must be|not valid|does not exist)\b", why)
        if (
            status != "ok"
            and made_up
            and about_value
            and not re.search(r"argument [^-\"'\s]+:", why)
        ):
            refused[line.body] = why
        elif status != "ok":
            errors.append(f"{line.body}: {status}: {why}")
    return errors, refused


def load(path: Path) -> Any:
    """One YAML file, or a clear exit."""
    try:
        return yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as e:
        sys.exit(f"can't read {path}: {e}")


def fixes_for(tool: str) -> dict[str, Any]:
    """The tool's corrections, or a clear exit when they are malformed. None are needed."""
    path = COMMANDS / f"{tool}.yaml"
    fixes = load(path) if path.exists() else {}
    if errors := fix_errors(fixes):
        sys.exit("\n".join(f"{tool}: {error}" for error in errors))
    return dict(fixes)


def read(tool: str) -> int:
    """Save the CLI's help and its parser's facts as data, and say what couldn't be read."""
    more = fixes_for(tool).get("help", "")
    val = nl2sh.Validators(None, True)
    exe, version = locate(tool, load(nl2sh.TOOLS / f"{tool}.yaml"), val)
    tree, parser = read_cli(exe, val, more), val.parameters(exe)
    path = cache_file("help", tool)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": version, "commands": tree, "parser": parser}, indent=1))
    failed = {name: c["failed"] for name, c in tree.items() if "failed" in c}
    print(f"{tool} {version}: {len(tree)} help pages -> {path}")
    print("".join(f"  failed: {name}: {why}\n" for name, why in failed.items()), end="")
    print(
        "".join(f"  unparsed: {n}: {w}\n" for n, c in tree.items() for w in c["unparsed"]), end=""
    )
    error = failed.get(Path(exe).name)
    if not error and not any(c["flags"] for c in tree.values()):
        error = "no flag found; the reader doesn't know this help style"
    if error:
        print(f"{tool}: {error}", file=sys.stderr)
    return 1 if error else 0


def built(tool: str) -> tuple[Generated, dict[str, Any]]:
    """The tool's generated table and the saved help it comes from."""
    path = cache_file("help", tool)
    if not path.exists():
        sys.exit(f"{path} is missing; run: python onboard.py read {tool}")
    saved = json.loads(path.read_text())
    return generate(tool, saved, fixes_for(tool)), saved


def unknown(table: dict[str, Any]) -> str:
    """How many of the table's values have a fact that no source states."""
    everywhere = [table["options"], *(e["parts"] for e in table["entries"].values())]
    parts = [p for group in everywhere for p in group.values() if p["kind"] != "switch"]
    counts = [f"{sum(p[k] is None for p in parts)} {k}" for k in ("type", "needed", "repeats")]
    return f"of {len(parts)} arguments with a value, unknown: {', '.join(counts)}"


def write_table(tool: str) -> int:
    """Write the generated table; print what a person should look at."""
    (table, errors, gaps, notes), saved = built(tool)
    for error in errors + gaps:
        print(f"{tool}: {error}", file=sys.stderr)
    if errors:
        return 1
    path = cache_file("tables", tool)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(table, indent=1) + "\n")
    parts = sum(len(e["parts"]) for e in table["entries"].values())
    print(
        f"{tool} {table['version']}: {len(table['entries'])} commands, {parts} parts,"
        f" {len(table['options'])} options every command takes -> {path}\n  {unknown(table)}"
    )
    print(f"  unparsed help lines: {sum(len(c['unparsed']) for c in saved['commands'].values())}")
    print("".join(f"  {', '.join(names)}: {note}\n" for note, names in notes.items()), end="")
    return 1 if gaps else 0


def check(tool: str) -> int:
    """Check the lines the table gives, as build_line writes them; print every problem."""
    (table, errors, gaps, _), saved = built(tool)
    errors += [f"incomplete: {gap}" for gap in gaps]
    if table and not errors:
        val = nl2sh.Validators(None, True)
        exe, version = locate(tool, load(nl2sh.TOOLS / f"{tool}.yaml"), val)
        if table["version"] != version:
            errors.append(f"the saved help is for {table['version']}, but the CLI is {version}")
        tree = with_parser(saved, lambda *_: None)
        groups = [(name, [*entry["parts"]]) for name, entry in table["entries"].items()]
        if host := carrier(table):
            groups.append((host, [*table["options"]]))
        # a command with subcommands does nothing without a flag
        lines = [example_line(table, n, ()) for n in table["entries"] if not tree[n]["group"]]
        lines += [example_line(table, name, (part,)) for name, parts in groups for part in parts]
        pairs = [
            example_line(table, name, pair)
            for name, parts in groups
            for pair in combinations(parts, 2)
            if len(compatible(pair, table, name)) == 2
        ]
        # each problem once, with the first command that has it
        found = {
            e: line.body for line in reversed(lines + pairs) if (e := help_error(line.body, tree))
        }
        errors += [f"{e}: {command}" for e, command in found.items()]
        errors += [
            f"not marked destructive, but dex.safety flags it: {line.body}"
            for line in lines + pairs
            if not line.destructive and safety.check(line.text)
        ]
        how, refused = "no parser for this CLI", dict[str, str]()
        if Path(exe).name in nl2sh.OFFLINE_PARSERS:
            # The parser runs parts of the CLI, so only commands that agree with the help reach it.
            how = "its own parser did not run, because earlier checks failed"
            if not errors:
                errors, refused = parser_errors(lines, exe, val)
                # then everything that goes together, in one command for each entry
                whole = [
                    example_line(table, name, compatible(fit, table, name))
                    for name, parts in groups
                    if (fit := [p for p in parts
                                if example_line(table, name, (p,)).body not in refused])
                ]  # fmt: skip
                more, also = parser_errors(whole, exe, val)
                errors, refused = errors + more, refused | also
                how = f"its own parser: {len(lines) + len(whole)}"
        print(f"{tool} {version}: {len(lines)} commands and {len(pairs)} pairs of parts")
        print(f"  checked against the help and dex.safety: all; {how}\n  {unknown(table)}")
        print("".join(f"  made-up value refused: {c}: {w}\n" for c, w in refused.items()), end="")
    for error in errors:
        print(f"{tool}: {error}", file=sys.stderr)
    print(f"{tool}: {f'{len(errors)} problem(s)' if errors else 'ok'}")
    return 1 if errors else 0


def list_entries(tool: str) -> int:
    """Print each command, what it is for and what can change in it, without its flags."""
    table = built(tool)[0].table

    def show(title: str, parts: dict[str, dict[str, Any]]) -> None:
        print(title)
        for name, part in parts.items():
            hints = [" | ".join(part.get("choices", [])) or part.get("type")]
            for fact in ("needed", "repeats") if part["kind"] != "switch" else ():
                hints.append(f"{fact}?" if part[fact] is None else fact if part[fact] else None)
            hint = f" ({', '.join(filter(None, hints))})" if any(hints) else ""
            print(f"  {name}{hint}: {part.get('help', '')}".rstrip(": "))

    if table["options"]:
        show(f"every {tool} command takes these too", table["options"])
    for name, entry in table["entries"].items():
        show(f"{name}: {entry['purpose']}", entry["parts"])
    print(f"{unknown(table)} (shown with a ?)")
    return 0


def main() -> int:
    """Run one step for one tool."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    steps = {"read": read, "generate": write_table, "check": check, "list": list_entries}
    parser.add_argument("step", choices=steps)
    parser.add_argument("tool")
    args = parser.parse_args()
    return steps[args.step](args.tool)


if __name__ == "__main__":
    sys.exit(main())
