#!/usr/bin/env python3
"""Onboard a CLI: read its real help, then generate and check its command table.

    python onboard.py read rpk       # the CLI's commands and flags -> $NL2SH_CACHE/help/rpk.json
    python onboard.py generate rpk   # that, with commands/rpk.yaml on top -> .../tables/rpk.json
    python onboard.py check rpk      # the table against the help and the CLI's own parser
    python onboard.py list rpk       # what each command is for and what can change in it

COMMANDS.md describes the table and its corrections. Nothing here depends on which tool it is: what
differs between tools is in tools/<tool>.yaml and commands/<tool>.yaml. A CLI only runs with --help
or --version. Generated commands reach only the offline parsers in nl2sh.OFFLINE_PARSERS.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import shutil
import subprocess  # nosec B404  # only its TimeoutExpired is used here
import sys
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations
from pathlib import Path
from typing import Any, NamedTuple

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I leaves the script's folder out
import nl2sh

from dex import safety
from dex.render import assemble

COMMANDS = nl2sh.ROOT / "commands"

# "Global Flags:" or "Options (see below):", not "Both flags accept values in these formats:"
HEADING = r"(?:[\w-]+ ){{0,3}}(?:{})(?:\s+(?:\(|\[|for ).*)?\s*:\s*$"
FLAG_HEADING = re.compile(HEADING.format("flags|options|optional arguments"), re.IGNORECASE)
COMMAND_HEADING = re.compile(r"(?:[\w-]+ ){0,3}(?:sub)?commands\b.*:\s*$", re.IGNORECASE)
COMMAND_LINE = re.compile(r"(?P<name>[a-z0-9][\w.-]*)(?:\s+(?P<help>\S.*))?$")
CHOICES = re.compile(r"\s+\{([\w.,-]+)\}")  # argparse lists its subcommands as {build,check}
FLAG_NAME = re.compile(r"(-(?:-\[no-\])?[^\s,=\[]+)(?:(?:[ =]|(?=\[))(.*[^:]))?")
BRACKETED = re.compile(r"<[^>]*>|\[[^\]]*\]+|\{[^}]*\}")
SIMPLE_WORD = re.compile(r"[a-z0-9][a-z0-9-]*")
REPEATS = re.compile(  # the types pflag gives a list, click's TUPLE, or words in the description
    r"\b(?:string|u?int|duration|bool|float)\d*(?:s|Array|Slice)\b|\.\.\.|\bTUPLE\b"
    r"|(?i:repeatable|\(s\)|(?:multiple|several) times|more than once|be repeated)"
)
CONFLICT = re.compile(
    r"(?i)(?:incompatible|mutually exclusive|conflicts with|can(?:no|')t be (?:used|combined))"
    r"[^.;)]*"
)
# General words, never a tool's. The first kind marks; the others are only listed for a person.
DESTROYS = re.compile(
    r"(?i)(?<![a-z])(?:delet|remov|purg|reset|trim|overwrit|drop|destroy|eras|wip(?:e|ing)|truncat"
    r"|prun|clear|uninstall)[a-z]*|(?<![a-z])clean(?:s|ed|ing)?\b"
)
MAY_DESTROY = re.compile(
    r"(?i)(?<![a-z])(?:forc(?:e|ibly)|unsafe|replac|alter(?!nat)|modif|revok|unassign|kill|terminat"
    r"|decommission|recreat|rebuild|restor|unmount|mov(?:e|ing)\b)(?![a-z]*ed\b)[a-z]*"
    r"|\b(?:writ|sav)(?:e|es|ing|ten)\b(?=.*\bfile)|\bfile\b(?=.*\bwrit(?:e|ten)\b)"
)
MAY_STOP = re.compile(
    r"(?i)(?<![a-z])(?:cancel|abort|stop|disabl)(?![a-z]*ed\b)[a-z]*"
)  # too common in options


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
        if len(loose) > 1 and not all(w.isupper() or w == "..." for w in loose):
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
            section = heading or ("arguments" if line.startswith("positional ") else "")
            column, text_column, last = 0, 1000, []
        elif (m := CHOICES.match(line)) and f"{{{m[1]}}} ..." in " ".join(text.split()):
            commands |= {name: {"help": ""} for name in m[1].split(",")}
            section, column, text_column, last = "commands", 0, 1000, []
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
    block = re.search(r"(?m)^[Uu]sage:\s*(\S[^\n]*(?:\n[ \t]+\S[^\n]*)*)", text)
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
                forms = usage_forms(val._help(exe, [*words[1:], "--help"])[1])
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
        entry.update(flags=page["flags"], unparsed=page["unparsed"])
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
def arguments(form: str, flags: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """The arguments a usage line shows after its command, and the words not understood."""
    words, depth = [""], 0
    for ch in form:
        depth += (ch in "[({<") - (ch in "])}>")
        words[-1] += ch
        if ch == " " and depth <= 0:
            words.append("")
    found: dict[str, dict[str, Any]] = {}
    unread: list[str] = []
    value_next = False
    for word in filter(None, map(str.strip, words)):
        inner, repeats = word, False
        while (m := re.fullmatch(r"(.*?)\s*(?:\.\.\.|…|\+)", inner)) or (
            m := re.fullmatch(r"\[(.*)\]|<([^<>]*)>|\(([^()]*)\)", inner)
        ):
            repeats |= m.re.groups == 1
            inner = next((g for g in m.groups() if g is not None), "")
        if value_next:
            value_next = False
        elif not inner and repeats and found:
            found[list(found)[-1]]["repeats"] = True
        elif word == "--":
            unread.append("what follows --")  # another program's words
            break
        elif inner.startswith("-"):
            flag = flags.get(inner.split("|")[0])
            value_next = inner == word and bool(flag and flag["value"])
        elif not re.search(r"(?i)\b(?:options?|flags?)\b", inner):
            name = re.sub(r"\W+", "_", inner).strip("_").upper()
            if not re.match("[A-Z]", name):
                unread.append(word)
            elif name in found:  # argparse: file [file ...]
                found[name]["repeats"] = True
            else:
                found[name] = {"type": inner} | ({"repeats": True} if repeats else {})
                if not word.startswith("["):
                    found[name]["needed"] = True
    return found, unread


class Parts(dict[str, dict[str, Any]]):
    """What can change in a command: VALUE names a part with a value, word one without."""

    def __init__(self) -> None:
        """Start empty."""
        super().__init__()
        self.of: dict[str, list[str]] = {}  # the parts each flag gave

    def put(self, name: str, add: str, **more: Any) -> str:
        """Add a part under a name nothing else has; $? in `add` stands for that name."""
        name = re.sub(r"\W", "_", name).upper() if "$?" in add else name
        name = name if "$?" not in add or name[:1].isalpha() else f"OPT_{name}"
        while name in self or ("$?" in add and nl2sh.reserved_name(name)):
            name += "_VALUE" if "$?" in add else "-flag"
        self[name] = {"add": add.replace("$?", f"${name}"), **{k: v for k, v in more.items() if v}}
        return name

    def flag(self, flag: dict[str, Any], **more: Any) -> None:
        """Add the part a flag stands for, or two if it works with and without a value."""
        spelled = next((n for n in flag["names"] if n.startswith("--")), flag["names"][0])
        word, name, text = shlex.quote(spelled), spelled.lstrip("-"), flag["help"]
        value, given = flag["value"] or "", []
        if name.startswith("no-") and f"--{name[3:]}" in self.of:
            text = f"Turns off {name[3:]}."
        if not value or "[=" in value:
            given.append(self.put(name, word, help=text, **more))
        if value:
            joint = "=" if "[=" in value or flag.get("equals") else " "
            repeats = bool(REPEATS.search(value) or REPEATS.search(text))
            more |= {"type": value.strip("<>"), "repeats": repeats}
            given.append(self.put(name, f'{word}{joint}"$?"', help=text, **more))
        elif "(default true)" in text:  # a Go flag that is on unless it is turned off
            given.append(self.put(f"no-{name}", f"{word}=false", help=f"Turns off {name}.", **more))
        self.of |= dict.fromkeys(flag["names"], given)

    def conflicts(self, flags: list[dict[str, Any]]) -> list[list[str]]:
        """The parts that undo each other, or that a flag's own help line keeps apart."""
        pairs = [(f"--{n[5:]}", n) for n in self.of if n.startswith("--no-")]
        for flag in flags:
            for clause in CONFLICT.findall(flag["help"]):
                others = re.findall(r"(?<![\w-])--?[A-Za-z][\w-]*", clause)
                pairs += [(flag["names"][0], other) for other in others]
        groups = [sorted({*self.of.get(a, []), *self.of[b]}) for a, b in pairs if b in self.of]
        groups += [names for names in self.of.values() if len(names) > 1]
        return [g for i, g in enumerate(groups) if len(g) > 1 and g not in groups[:i]]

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


def shared_flags(tree: dict[str, Any], root: str) -> tuple[list[Any], list[Any]]:
    """The flags every command takes, and the CLI's own that go before the command word."""
    pages = [page["flags"] for name, page in tree.items() if name != root]
    known = [{name for flag in page for name in flag["names"]} for page in pages]
    own = [f for f in tree[root]["flags"] if not {"--help", "--version"} & {*f["names"]}]
    shared = [
        flag
        for flag in own
        if pages
        and all({*flag["names"]} <= names for names in known)
        and any(flag in p for p in pages)
    ]
    # `docker [OPTIONS] COMMAND`. Elsewhere a flag only the CLI's own page has is for it alone.
    usage = " ".join(tree[root]["usage"][:1])
    if not pages or not re.search(
        r"(?i)\[[^\]]*(?:\boptions?|\bflags?|-\w)[^\]]*\] .*command", usage
    ):
        return shared, []
    return shared, [f for f in own if not any({*f["names"]} & names for names in known)]


def generate(tool: str, saved: dict[str, Any], fixes: dict[str, Any]) -> Generated:
    """The table that a CLI's saved help and its corrections give."""
    tree = {name: page for name, page in saved["commands"].items() if "failed" not in page}
    failed = [name for name in saved["commands"] if name not in tree]
    notes = {"no entry, its help failed": failed} if failed else {}
    root = min(saved["commands"], key=len)
    if root not in tree:
        return Generated({}, [f"{root}: {saved['commands'][root]['failed']}"], {})
    shared, early = shared_flags(tree, root)
    common = Parts()
    for flag in shared:
        common.flag(flag)
    for flag in early:
        common.flag(flag, early=True)
    # `dbt run --version` works too, but the version is the CLI's own.
    version = [f for f in tree[root]["flags"] if "--version" in f["names"]]
    entries: dict[str, Any] = {}
    for name, page in tree.items():
        skip = [*shared, *early, *(version if name != root else [])]
        own = [f for f in page["flags"] if f not in skip and "--help" not in f["names"]]
        flags = {n: f for f in page["flags"] for n in f["names"]}
        read = [arguments(f.partition(name)[2], flags) for f in page["usage"]]
        found, unread = next((r for r in read if r[0]), ({}, []))
        if page["group"]:
            children = [p["flags"] for n, p in tree.items() if n.rpartition(" ")[0] == name]
            own = [
                f
                for f in own
                if "--version" in f["names"] or not children or not all(f in c for c in children)
            ]
            if not own:
                # The help doesn't say whether it does anything but print itself.
                notes.setdefault("no entry, only subcommands and no flag of its own", []).append(
                    name
                )
                continue
            found, unread = {}, []  # a word after it is a subcommand
        parts = Parts()
        for argument, part in found.items():
            parts.put(argument, '"$?"', **part)
        for form, (others, _) in zip(page["usage"], read, strict=True):
            if not page["group"] and others.keys() - found.keys():
                unread.append(form)
        for words in unread:
            notes.setdefault(f"usage not fully read: {words}", []).append(name)
        for flag in own:
            parts.flag(flag)
        parts.of = {**common.of, **parts.of}
        apart = [group for group in parts.conflicts(own) if {*group} & parts.keys()]
        entries[name] = {"purpose": parts.plain(page["help"]), "parts": parts.explained()}
        entries[name] |= {"apart": apart} if apart else {}
    errors = []
    for group in fixes.get("left_out", {}):
        gone = [name for name in entries if f"{name} ".startswith(f"{group} ")]
        if not gone:
            errors.append(f"left_out names {group}, but it leaves no command out")
        for name in gone:
            del entries[name]
    table = {
        "tool": tool,
        "version": saved["version"],
        "root": root,
        "options": common.explained(),
        "apart": common.conflicts([*shared, *early]),
        "entries": entries,
    }
    errors += correct(table, fixes)
    if silent := [name for name, entry in entries.items() if not entry["purpose"]]:
        notes["no purpose in its help"] = silent
    return Generated(table, errors, notes | mark(table))


class Generated(NamedTuple):
    """A command table, what is wrong with its corrections, and what a person should look at."""

    table: dict[str, Any]
    errors: list[str]
    notes: dict[str, list[str]]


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
        for option, more in change.get("options", {}).items():
            if option in entry["parts"]:
                entry["parts"][option].update(more)
            else:
                errors.append(f"{name} has no option {option}")
        for group in change.get("apart", []):
            if lost := [n for n in group if n not in entry["parts"]]:
                errors.append(f"{name} has no option {', '.join(map(str, lost))}")
            else:
                entry["apart"] = [*entry.get("apart", []), group]
        entry.update({k: v for k, v in change.items() if k in ("purpose", "destructive")})
    return errors


def mark(table: dict[str, Any]) -> dict[str, list[str]]:
    """Mark what looks destructive and isn't settled by a correction; return the uncertain ones."""
    notes: dict[str, list[str]] = {}

    def guess(where: str, item: dict[str, Any], name: str, text: str, v: Variant) -> None:
        word = DESTROYS.search(name)
        if "destructive" in item:
            return
        # Some rules need a word after the option.
        if (
            unsafe(v)
            or unsafe(v._replace(command=f"{v.command} -"))
            or (word and not word[0].endswith("ed"))
        ):
            item["destructive"] = True
        elif word := word or DESTROYS.search(text):
            item["destructive"] = True
            notes.setdefault(f"marked destructive for {word[0]!r}: {text}", []).append(where)
        elif (word := MAY_DESTROY.search(f"{name} {text}")) or (
            "purpose" in item and (word := MAY_STOP.search(f"{name} {text}"))
        ):
            notes.setdefault(f"not marked, but says {word[0]!r}: {text}", []).append(where)

    for name, entry in table["entries"].items():
        guess(name, entry, name.rpartition(" ")[2], entry["purpose"], variant(name, entry, ()))
    options = [(n, n, e) for n, e in table["entries"].items() if not e.get("destructive")]
    options += [("every command", n, e) for n, e in shared_entry(table).items()]
    for where, name, entry in options:  # a destructive command covers its options
        for option, part in entry["parts"].items():
            tried = variant(name, entry, (option,))
            guess(f"{where} [{option}]", part, option, part.get("help", ""), tried)
    return dict(sorted(notes.items()))


# ---------------------------------------------------------------------------------- check the table
class Variant(NamedTuple):
    """One command an entry stands for, with some of its parts."""

    command: str
    values: dict[str, str]
    destructive: bool


def example(name: str, part: dict[str, Any]) -> str:
    """A value to check a part with, from the flag's default, its choices or its type."""
    kind = part.get("type", "")
    default = re.search(r"""[(\[]default:? ["']?(\w[\w.:/-]*)["']?[)\]]""", part.get("help", ""))
    if default:
        return default[1]
    if choice := re.fullmatch(r"[\[{(]?([\w.-]+)[|,][\w.|,-]+[\]})]?", kind):
        return choice[1]
    if re.match(r"(?i)(?:u?int|num|float|count|port\b)", kind):
        return "1"
    if re.match(r"(?i)(?:duration|bool)", kind):
        return "1s" if kind[0] in "dD" else "true"
    return f"<{name.lower().replace('_', '-').strip('-')}>"


def variant(
    name: str, entry: dict[str, Any], chosen: Iterable[str], twice: bool = False
) -> Variant:
    """The command with its needed arguments and the chosen parts; `twice` repeats what repeats."""
    # shortcut: arguments go before the options, upgrade when a CLI needs the options first
    parts = {n: p for n, p in entry["parts"].items() if n in chosen or p.get("needed")}
    values: dict[str, str] = {}
    early: list[str] = []
    late: list[str] = []
    for n, part in parts.items():
        add = [part["add"]]
        if f"${n}" in part["add"]:
            values[n] = example(n, part)
            if twice and part.get("repeats"):
                add.append(part["add"].replace(f"${n}", f"${n}_2"))
                values[f"{n}_2"] = values[n]
        (early if part.get("early") else late).extend(add)
    tool, _, words = name.partition(" ")
    command = " ".join(filter(None, [tool, *early, words, *late]))
    marked = any(x.get("destructive", False) for x in (entry, *parts.values()))
    return Variant(command, values, marked)


def compatible(names: Iterable[str], entry: dict[str, Any]) -> list[str]:
    """The names in order, without those kept apart from an earlier one."""
    kept: list[str] = []
    for name in names:
        if not any(name in group and {*group} & {*kept} for group in entry.get("apart", [])):
            kept.append(name)
    return kept


def pairs_of(name: str, entry: dict[str, Any]) -> list[Variant]:
    """The command with each two parts that aren't kept apart."""
    pairs = combinations(entry["parts"], 2)
    return [variant(name, entry, pair) for pair in pairs if len(compatible(pair, entry)) == 2]


def shared_entry(table: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The options every command takes, on one command that isn't destructive by itself."""
    entries = {n: e for n, e in table["entries"].items() if n != table["root"]}
    name = next((n for n, e in entries.items() if not e.get("destructive")), None)
    if not name or not table["options"]:
        return {}
    needed = {n: p for n, p in entries[name]["parts"].items() if p.get("needed")}
    return {name: {"parts": {**needed, **table["options"]}, "apart": table["apart"]}}


def misfits(item: Any, optional: Mapping[str, type]) -> list[str]:
    """What is wrong with one mapping's fields: unknown, of the wrong type or empty."""
    if not isinstance(item, dict):
        return [f"not a mapping: {item!r}"]
    return [
        f"unknown field {name}"
        if name not in optional
        else f"{name} must be {TYPES[optional[name]]}"
        for name, value in item.items()
        if name not in optional
        or not isinstance(value, optional[name])
        or not str(value).strip()
        or (isinstance(value, str) and len(value.splitlines()) > 1)
    ]


TYPES = {str: "one line of text", list: "a list", dict: "a mapping", bool: "true or false"}
FIXES = {"help": str, "left_out": dict, "options": dict, "commands": dict}
COMMAND_FIX = {"purpose": str, "destructive": bool, "apart": list, "options": dict}
OPTION_FIX = {"help": str, "destructive": bool, "repeats": bool}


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
    options = [("options", fixes.get("options", {}))]
    for name, change in fixes.get("commands", {}).items():
        if found := misfits(change, COMMAND_FIX):
            errors += [f"{name}: {e}" for e in found]
            continue
        options.append((name, change.get("options", {})))
        if not all(isinstance(g, list) and len(g) > 1 for g in change.get("apart", [])):
            errors.append(f"{name}: apart must be lists of two or more options")
        if change.get("destructive") is False and re.search(r"\b(?:delete|reset)\b", name):
            errors.append(f"{name}: a delete or reset stays marked destructive")
    for where, changes in options:
        for name, change in changes.items():
            errors += [f"{where}, {name}: {e}" for e in misfits(change, OPTION_FIX)]
    return errors


def unsafe(v: Variant) -> list[str]:
    """The dex.safety rules a command trips."""
    return safety.check(assemble([{"name": k} for k in v.values], v.values, v.command))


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
        if (
            attached
            and not flag["value"]
            and (value, "(default true)" in flag["help"]) != ("false", True)
        ):
            return f"{path} {name} takes no value"
        if flag["value"] and "[=" not in flag["value"] and not attached:
            if not rest:
                return f"{path} {name} needs a value"
            rest.pop(0)
    return None


def parser_errors(
    every: list[Variant], exe: str, val: nl2sh.Validators
) -> tuple[list[str], dict[str, str]]:
    """What the CLI's own offline parser rejects, and the commands it could not settle.

    It can't settle one when the option is right and only our made-up value isn't.
    """
    val.split = nl2sh.prediction_words  # nothing generated reaches bash eval

    def parse(v: Variant) -> tuple[str, str]:
        values = {k: nl2sh.dummy_for(d) for k, d in v.values.items()}
        row = {"values": values, "_vars": [{"name": k} for k in values], "_body": v.command}
        parser, status, error = val.run(row, Path(exe).parent)
        if parser == "bash":
            return "fail", error or "no parser took it"
        return status, error or status

    with ThreadPoolExecutor(4) as pool:
        results = list(zip(every, pool.map(parse, every), strict=True))
    unsettled = {
        v.command: why
        for v, (status, why) in results
        if status.startswith("skipped")
        or (
            status == "fail"
            and re.search(r"(?i)\binvalid (?:\w+ )?(?:argument|value|choice)\b", why)
        )
    }
    return [
        f"{v.command}: {why}"
        for v, (status, why) in results
        if status != "ok" and v.command not in unsettled
    ], unsettled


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
    """Save the CLI's help as data, and say what couldn't be read."""
    more = fixes_for(tool).get("help", "")
    val = nl2sh.Validators(None, True)
    exe, version = locate(tool, load(nl2sh.TOOLS / f"{tool}.yaml"), val)
    tree = read_cli(exe, val, more)
    path = cache_file("help", tool)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": version, "commands": tree}, indent=1))
    failed = {name: c["failed"] for name, c in tree.items() if "failed" in c}
    unparsed = [f"{name}: {line}" for name, c in tree.items() for line in c["unparsed"]]
    print(f"{tool} {version}: {len(tree)} help pages -> {path}")
    print("".join(f"  failed: {name}: {why}\n" for name, why in failed.items()), end="")
    print("".join(f"  unparsed: {line}\n" for line in unparsed), end="")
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


def write_table(tool: str) -> int:
    """Write the generated table; print what a person should look at."""
    (table, errors, notes), saved = built(tool)
    for error in errors:
        print(f"{tool}: {error}", file=sys.stderr)
    if errors:
        return 1
    path = cache_file("tables", tool)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(table, indent=1) + "\n")
    parts = sum(len(e["parts"]) for e in table["entries"].values())
    print(
        f"{tool} {table['version']}: {len(table['entries'])} commands, {parts} parts,"
        f" {len(table['options'])} options every command takes -> {path}"
    )
    print(f"  unparsed help lines: {sum(len(c['unparsed']) for c in saved['commands'].values())}")
    print("".join(f"  {', '.join(names)}: {note}\n" for note, names in notes.items()), end="")
    return 0


def check(tool: str) -> int:
    """Check the commands the table stands for; print every problem."""
    (table, errors, _), saved = built(tool)
    if not errors:
        val = nl2sh.Validators(None, True)
        exe, version = locate(tool, load(nl2sh.TOOLS / f"{tool}.yaml"), val)
        if table["version"] != version:
            errors.append(f"the saved help is for {table['version']}, but the CLI is {version}")
        items = [*table["entries"].items(), *shared_entry(table).items()]
        singles = [variant(name, entry, ()) for name, entry in items]
        singles += [variant(n, e, (part,), twice=True) for n, e in items for part in e["parts"]]
        pairs = [v for item in items for v in pairs_of(*item)]
        # each problem once, with the first command that has it
        found = {
            e: v.command
            for v in reversed([*singles, *pairs])
            if (e := help_error(v.command, saved["commands"]))
        }
        errors += [f"{e}: {command}" for e, command in found.items()]
        errors += [
            f"not marked destructive, but dex.safety flags it: {v.command}"
            for v in [*singles, *pairs]
            if not v.destructive and unsafe(v)
        ]
        how, unsettled = "no parser for this CLI", dict[str, str]()
        if Path(exe).name in nl2sh.OFFLINE_PARSERS:
            # The parser runs parts of the CLI, so only commands that agree with the help reach it.
            how = "its own parser did not run, because earlier checks failed"
            if not errors:
                errors, unsettled = parser_errors(singles, exe, val)
                # then everything that goes together, in one command for each entry
                fit = {
                    n: [p for p in e["parts"] if variant(n, e, (p,), True).command not in unsettled]
                    for n, e in items
                }
                whole = [variant(n, e, compatible(fit[n], e)) for n, e in items]
                more, undecided = parser_errors(whole, exe, val)
                errors += more
                unsettled |= undecided
                how = f"its own parser: {len(singles) + len(whole)}, {len(unsettled)} not settled"
        print(f"{tool} {version}: {len(singles)} commands and {len(pairs)} pairs of parts")
        print(f"  checked against the help and dex.safety: all; {how}")
        print("".join(f"  not settled: {c}: {why}\n" for c, why in unsettled.items()), end="")
    for error in errors:
        print(f"{tool}: {error}", file=sys.stderr)
    print(f"{tool}: {f'{len(errors)} problem(s)' if errors else 'ok'}")
    return 1 if errors else 0


def list_entries(tool: str) -> int:
    """Print each command, what it is for and what can change in it, without its flags."""
    table = built(tool)[0].table
    entries = {f"every {tool} command": {"purpose": "takes these too.", "parts": table["options"]}}
    for name, entry in ({**(entries if table["options"] else {}), **table["entries"]}).items():
        print(f"{name}: {entry['purpose']}")
        for option, part in entry["parts"].items():
            hints = [part.get("type", ""), *(k for k in ("needed", "repeats") if part.get(k))]
            hint = f" ({', '.join(filter(None, hints))})" if any(hints) else ""
            print(f"  {option}{hint}: {part.get('help', '')}".rstrip(": "))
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
