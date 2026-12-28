#!/usr/bin/env python3
"""Onboard a CLI: read its real help, then generate and check its command table.

    python onboard.py read rpk       # its help and parser, as data -> $NL2SH_CACHE/help/rpk.json
    python onboard.py generate rpk   # that, with commands/rpk.yaml on top -> .../tables/rpk.json
    python onboard.py check rpk      # the table against what the CLI says of itself
    python onboard.py list rpk       # what each command is for and what can change in it

COMMANDS.md has the details. Nothing here depends on which tool it is. A CLI only runs with --help
or --version, and generated lines reach only its parser or a Cobra CLI's hidden completion command,
which never run them.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import shutil
import subprocess  # nosec B404  # only its TimeoutExpired is used here
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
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
    r"\s*(?:(?:[\w-]+ ){{0,3}}(?:{0})(?:\s+(?:\(|\[|for |use).*)?\s*:"
    r"|(?-i:[A-Z][\w-]* )?(?-i:[A-Z])(?:{1}))\s*$"
)
FLAG_HEADING = re.compile(HEADING.format("flags|options|optional arguments", "lags|ptions"), re.I)
COMMAND_HEADING = re.compile(HEADING.format("(?:sub)?commands", "ommands|ubcommands"), re.I)
COMMAND_LINE = re.compile(r"(?P<name>[a-z0-9][\w.-]*)\*?(?:\s+(?P<help>\S.*))?$")
MORE_OF_IT = re.compile(r"[<[]([\w-]+)-1[]>] \[\1-2\] \.\.\. \[\1-[nN]\]")  # one that repeats
SIMPLE_WORD = re.compile(r"[a-z0-9][a-z0-9-]*")
REPEATS = re.compile(
    r"(?i)repeatable|(?:multiple|several) times|more than once|can specify multiple"
    r"|(?:can|may) be repeated"
)
CONFLICT = re.compile(
    r"(?i)(?:incompatib|mutually exclusive|conflicts with|can(?:no|')t be (?:used|combined))[^.;)]*"
)
# a group's own flags go before the subcommand: `docker compose [OPTIONS] COMMAND`
LEADING = re.compile(r"(?i)^.*\[[^\]]*(?:\boptions?|\bflags?|-\w)[^\]]*\] .*(?:command|\} \.\.\.)")
HELP = {"--help", "-help"}
FLAG_WORD = re.compile(r"(?<![\w-])--?[A-Za-z][\w-]*")
COMMANDISH = re.compile(r"(?i)command|\bcmd\b")
# General words, never a tool's. The first kind marks; the others are only listed for a person.
DESTROYS = re.compile(
    r"(?i)(?<![a-z-])(?:delet|remov|purg|reset|trim|overwrit|drop|destroy|eras|wip(?:e|ing)|truncat"
    r"|prun|clear|uninstall)(?:[a-z]*)(?!-?\w| in an? (?:future|later))"
    r"|(?<![a-z-])clean(?:s|ed|ing)?(?![\w.-])"
)
HARMLESS = re.compile(r"(?i)\b(?:not|never|don't|without|instead of)\s+(?:\w+\s+)?$")
MAY_DESTROY = re.compile(
    r"(?i)(?<![a-z])(?:forc(?:e|ibly)|unsafe|replac|alter(?!nat)|modif|revok|unassign|kill|terminat"
    r"|decommission|recreat|rebuild|restor|unmount|failover|mov(?:e|ing)\b)(?![a-z]*ed\b)[a-z]*"
    r"|\b(?:writ|sav)(?:e|es|ing|ten)\b(?=.*\bfile)|\bfile\b(?=.*\bwrit(?:e|ten)\b)"
)
MAY_STOP = re.compile(r"(?i)(?<![a-z])(?:cancel|abort|stop|disabl)(?![a-z]*ed\b)[a-z]*")
WARNING = re.compile(  # looked for in all of a command's help, not only its first line
    r"(?i)[^.]*(?:irreversibl|overwrit|can(?:no|')t be undone|permanently|data loss)[^.]*"
)

# a value that names the file or folder a command writes, by its description or by its name
WRITES = re.compile(
    r"(?i)\boutput (?:file|directory|path)\b"
    r"|\b(?:writ|sav|stor|redirect|export|dump|output|send|put)(?:e|es|ing|ten|s|ed|t)?\b[^.;]{0,60}?"
    r"\b(?:to|in|into|at|given|specified)\b[^.;]{0,25}?"
    r"(?:\b(?:file(?:name|s)?|path|dir(?:ectory)?|folder)\b|<file)"
    r"|\b(?:file|path|directory|folder)\b[^.;]{0,45}?\b(?:to|will be|are) (?:be )?"
    r"(?:writ(?:e|ten)|save|store|export(?:ed)?|download(?:ed)?|receive)\b"
)
OUTPUT = re.compile(r"(?i)-*(?:out(?:put)?[-_]?(?:file|dir(?:ectory)?|path|folder)|result[-_]file)")
# logs grow, a history too; the others are read, on a server, or only about how a file is written
WRITES_NOTHING = re.compile(
    r"(?i)\b(?:append|logs?\b|history|upload|import|read (?:from|by)|S3|Cloud Storage|gs:|DBFS"
    r"|bucket|must not|size|skip|characters?\b|(?:terminat|enclos|escap)ed by|working directory)"
)
# a command with such a switch leaves an existing file alone without it
ASKS_TO_OVERWRITE = re.compile(r"(?i)^(?:force )?overwrite (?:the|an|any|existing)\b(?!.*is true)")


# ------------------------------------------------------------------------------------ read the help
def read_page(text: str) -> dict[str, Any]:
    """The flags and subcommands a help page lists, and what looks like one but wasn't read."""
    flags: list[dict[str, Any]] = []
    commands: dict[str, dict[str, Any]] = {}
    # argparse ends its usage line with `COMMAND ...` and lists the subcommands under that word
    forms = nl2sh.usage_forms(text)
    word = re.search(r"(?:^| )([^\s\[\]<>]+) \.\.\.$", "".join(forms[:1]))
    asks = any(form.endswith(" [command]") for form in forms)
    over = word[1] if word else None
    unread: list[str] = []
    lines = text.splitlines()
    # `curl --help all` is a bare list of flags, with no heading over it.
    bare = not any(map(FLAG_HEADING.match, lines))
    section = "flags" if bare else ""
    column, text_column = 0, 1000  # where this list's entries and their descriptions start
    last: list[dict[str, Any]] = []  # the entries a wrapped description continues
    starts = [m.end() - m.start() for m in re.finditer(r"(?m)^ *-\S.*?\S {2,}(?=\S)", text)]
    usual = max({*starts}, key=starts.count, default=0)

    def flags_of(line: str) -> list[dict[str, Any]]:  # one space can be all before a description
        at = text_column if text_column < 1000 else usual
        split = f"{line[:at]} {line[at:]}" if line[at - 1 : at] == " " else ""
        return nl2sh.read_flags(line) or nl2sh.read_flags(split)

    for line, after in zip(lines, [*lines[1:], ""], strict=True):
        words = line.strip()
        indent = len(line) - len(line.lstrip())
        commands_here = COMMAND_HEADING.match(line) or nl2sh.HAS_SUBCOMMANDS.match(line)
        titled = re.match(r" [A-Z][\w /-]*:$", line) and after.strip()[:1] == "-"  # tar
        heading = "commands" if commands_here else ""
        heading = "flags" if FLAG_HEADING.match(line) or titled else heading
        if not words:
            last = []
            goes_on = section == "usage" or bare  # chmod has prose between its usage and its flags
            section = "flags" if goes_on and after.strip()[:1] == "-" else section
        elif heading or (not indent and not last):
            section = heading or ("arguments" if words.lower().startswith("positional ") else "")
            # git, argparse: "Usage", then flags, then other titles over more flags
            opens = (bare or flags) and after.strip()[:1] == "-"
            if opens or (bare and (flags or words[:5].lower() == "usage")):
                section = "usage" if words[0] in "Uu" else "flags"
            column, text_column, last = 0, 1000, []
        elif asks and not section and re.match(r" {2}[a-z][\w-]* {2,}\S", line):
            section, column, text_column = "commands", indent, 1000  # databricks: under any title
            name, _, about = words.partition(" ")
            last = [{"help": about.strip()}]
            commands[name] = last[0]
        elif over and words == over and (words[0] == "{" or COMMANDISH.search(words)):
            commands |= {n: {"help": ""} for n in words.strip("{}").split(",") if words[0] == "{"}
            section, column, text_column, last = "commands", 0, 1000, []
        elif over and section == "commands" and not last and re.match(r"[A-Z][\w -]*:?$", words):
            column = 0  # a title over some of the commands
        elif words[0] == "-" and indent < text_column and (found := flags_of(line)):
            if section:
                flags += found
                last = found
                if found[0]["help"]:
                    text_column = min(text_column, line.index(found[0]["help"]))
            elif found[0]["help"]:
                unread.append(words)
        elif section == "commands" and indent == (column or indent) and words[0] != "-":
            column, last = indent, []
            if m := COMMAND_LINE.match(words):
                last = [{"help": m["help"] or ""}]
                commands[m["name"]] = last[0]
            else:
                unread.append(words)
        # A flag with a description of its own is not part of the one above it.
        elif last and (
            words[0] != "-" or (indent >= text_column and not re.match(r"--?\w.*?\s{2,}\S", words))
        ):
            for entry in last:
                entry["help"] = f"{entry['help']} {words}".strip()
        elif flags and (alias := re.match(r"alias(?:es)?: (--?[\w-]+)", words)):
            flags[-1]["names"].append(alias[1])
        elif section in ("flags", "commands") or (
            not section and re.match(r" {2}[a-z][\w-]* {2,}\S", line)
        ):
            unread.append(words)
    known = {name for flag in flags for name in flag["names"]}  # an example with one is no loss
    lost = [w for w in unread if not (f := nl2sh.read_flags(w)) or not known & {*f[0]["names"]}]
    listed = {name: entry["help"] for name, entry in commands.items()}
    return {"flags": flags, "commands": listed, "unparsed": lost}


def flags_in(form: str) -> list[dict[str, Any]]:
    """The flags a usage line shows, for a command that has no page of its own."""
    shown = r"(?<![\w<-])((?:-\w ?\| ?(?=--))?--?(?:\[no-\])?\w[\w-]*)\)?((?:[ =]<[^>]+>)?)"
    texts = [re.sub(r" ?\| ?", ", ", m[1]) + m[2] for m in re.finditer(shown, form)]
    return [flag for text in texts for flag in nl2sh.read_flags(text)]


def usage_commands(name: str, page: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The subcommands that a page only shows in its usage lines, which are moved to them."""
    found: dict[str, dict[str, Any]] = {}
    under = re.compile(rf"{re.escape(name)}(?: \[-[^]]*\])* (\[?)(\(.*?\)|[a-z][a-z-]*)(?= |$)(.*)")
    for form, m in [(form, m) for form in page["usage"] if (m := under.match(form))]:
        for sub in re.findall(r"(?<![<\w-])[a-z][a-z-]*", m[2]):  # git bisect (bad|new|<term>)
            new = {"help": "", "usage": list[str](), "flags": [], "unparsed": [], "group": None}
            rest = m[3][: -len(m[1]) or None]  # [push [-p] ...]
            found.setdefault(f"{name} {sub}", new)["usage"].append(f"{name} {sub}{rest}")
        page["usage"].remove(form)
    return found


def within(name: str, groups: Iterable[str]) -> bool:
    """Whether a command is one of these or below one."""
    return f"{name} ".startswith(tuple(f"{group} " for group in groups))


def wanted(name: str, only: list[str]) -> bool:
    """Whether the corrections ask for a command, or for one below it."""
    return not only or within(name, only) or any(within(other, [name]) for other in only)


def read_cli(exes: dict[str, str], val: nl2sh.Validators, fixes: dict[str, Any]) -> dict[str, Any]:
    """Every command the CLI's help leads to, or those that the corrections ask for."""
    tree: dict[str, dict[str, Any]] = {}
    only, ask = fixes.get("only", []), fixes.get("help", "{} --help")

    def page_text(name: str, words: str) -> tuple[int, str]:
        root, _, path = name.partition(" ")
        code, text = val._help(exes[root], words.replace("{}", path).split(), page=True)
        # HOME is a new folder on each run
        return code, nl2sh.usual_layout(text.replace(str(val.tmp / "home"), "$HOME"), name)

    def add(name: str, summary: str) -> dict[str, str]:
        """Read one command's page into the tree; return its subcommands and their help."""
        shown = tree.get(name)  # in a usage line of the page above
        entry = tree[name] = {"help": summary, "usage": [], "flags": [], "unparsed": []}
        words = name.split()
        try:
            code, text = page_text(name, ask)
            if "list" in fixes and len(words) == 1:
                text += "\n\n" + page_text(name, fixes["list"])[1]
            shared = re.search(r"[Uu]se \"\S+ (\w+)\" for a list of global", text)
            if shared and len(words) == 1:
                text += "\n\nGlobal Flags:\n" + page_text(name, shared[1])[1].partition("\n\n")[2]
            forms = nl2sh.usage_forms(text)
            if forms and Path(forms[0].split()[0]).stem == Path(words[0]).stem:  # /usr/bin/x, x.py
                forms = [re.sub(r"^\S+", words[0], form) for form in forms]
            aliases = re.search(r"(?m)^Aliases:\s+(.*)", text)
            if forms and aliases and name in aliases[1].split(", "):  # docker build
                real = " ".join(forms[0].split()[: nl2sh.usage_depth(text)])
                entry |= {"same_as": real} if real != name else {}
                forms = [form.replace(real, name, 1) for form in forms]
            # terraform [global options] plan
            forms = [re.sub(r"^(\S+)(?: \[[^]]*\]| \([^)]*\))+(?= [a-z])", r"\1", f) for f in forms]
            if "help" in fixes and not forms:  # curl shows its usage line only in the short help
                short, brief = page_text(name, "{} --help")
                forms = nl2sh.usage_forms(brief)
                if short or not forms:
                    entry["unparsed"].append(f"no usage line; plain --help exited with {short}")
        except subprocess.TimeoutExpired:
            entry["failed"] = "--help timed out"
            return {}
        forms = [f for f in forms if within(f, [name])] or forms  # git show has git log's too
        entry["usage"] = forms
        # A wrong subcommand can print its parent's page. Some CLIs always exit with an error.
        if (code or len(words) > 1) and not any(within(form, [name]) for form in forms):
            why = f"exited with {code}" if code else "printed no usage line for this command"
            tree[name] = shown or entry | {"failed": f"--help {why}"}
            return {}
        page = read_page(text)
        entry |= {"flags": page["flags"], "unparsed": entry["unparsed"] + page["unparsed"]}
        prose = " ".join(re.split(r"(?m)^\s*(?:[Uu]sage\b|USAGE\b|--?\w)", text)[0].split())
        if warning := WARNING.search(prose):
            entry["warning"] = warning[0].strip()
        if not summary or summary.endswith("..."):  # click cuts a long line short
            entry["help"] = nl2sh.about(text) or summary
        # A page with a command heading takes no other word, even if no command could be read.
        entry["group"] = bool(page["commands"] or nl2sh.HAS_SUBCOMMANDS.search(text))
        subs = {f"{name} {sub}": line for sub, line in page["commands"].items()}
        if len(forms) > 1 and not entry["group"] and (below := usage_commands(name, entry)):
            tree.update(below)  # git stash has its subcommands only there
            entry["group"], subs = True, dict.fromkeys(below, "")
        return {sub: line for sub, line in subs.items() if wanted(sub, only)}

    level = dict.fromkeys(exes, "")
    while level:
        with ThreadPoolExecutor(4) as pool:
            pages = pool.map(add, level, level.values())
            level = {sub: line for page in pages for sub, line in page.items()}
            # what the corrections ask for and no page above lists: abctl, flink, clickhouse
            level = level or dict.fromkeys((name for name in only if name not in tree), "")
    return dict(sorted(tree.items()))


def locate(tool: str, val: nl2sh.Validators) -> tuple[dict[str, str], str]:
    """Each program's path, and the version: the newest pinned one, or PATH's if none is."""
    fixes = fixes_for(tool)
    cfg = {} if "binaries" in fixes else load(nl2sh.TOOLS / f"{tool}.yaml")
    exes = dict.fromkeys(fixes.get("binaries") or cfg["binaries"][:1], "")
    version = str(cfg["versions"][0]["version"]) if cfg.get("versions") else ""
    for binary in exes:
        pinned = nl2sh.env_dir(tool, version) / "bin" / binary
        exes[binary] = str(pinned) if version else shutil.which(binary) or ""
        if version and not pinned.exists():
            sys.exit(f"{pinned} is missing; run: python nl2sh.py setup-envs --only {tool}")
        if not exes[binary]:
            sys.exit(f"{binary} is not on PATH, and tools/{tool}.yaml pins no version of it")
    said = val._help(next(iter(exes.values())), fixes.get("version", "--version").split())[1]
    number = re.search(r"\d+(?:\.\d+)+", said)
    return exes, version or (number[0] if number else "unknown")


def cache_file(kind: str, tool: str) -> Path:
    """Where a CLI's help and its table are kept. Not committed: vendors own their help text."""
    path = nl2sh.CACHE / kind / f"{tool}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


# ------------------------------------------------------------------------------- generate the table
def named(text: str) -> str:
    """A variable name from a flag or a metavar."""
    name = re.sub(r"\W+", "_", text).strip("_").upper()
    return name if re.match("[A-Z]", name) else f"OPT_{name}"


def read_usage(form: str, flags: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments and flags a usage line shows, without its command.

    Brackets alone prove nothing: rpk and helm put them around arguments they need. Only a line that
    lists its flags one by one, as argparse writes it, also says what isn't needed or can't repeat.
    """
    form = MORE_OF_IT.sub(r"<\1>...", form)
    exact = "[-h]" in form or "[--help]" in form
    form = re.sub(  # KEY_1=VAL_1 ... KEY_N=VAL_N
        r"(\S*_1\b\S*) \.\.\. \S*_N\b\S*", lambda m: re.sub(r"_1\b", "", m[1]) + "...", form
    )
    found: dict[str, dict[str, Any]] = {}
    out: dict[str, Any] = {name: [] for name in ("bare", "optional", "apart", "unread")}
    out |= {"arguments": found, "flags_first": False, "exact": exact}

    def walk(words: list[str], bracketed: bool) -> None:
        either = [part.split("\0") for part in "\0".join(words).split("\0|\0")]
        if len(either) > 1:  # -f FILE | TYPE NAME: the first that isn't a flag
            flagged = [w for w in either if re.match(r"[\[(]*--?\w", w[0])]
            if flagged == either:
                out["apart"].append(re.findall(r"(?<![^\s|=])-[^\s|=]*", " ".join(words)))
                return
            words = next(w for w in either if w not in flagged)
            bracketed |= bool(flagged)
        joined = ["/".join(words)] in either  # TYPE NAME | TYPE/NAME
        value_of: str | None = None
        for at, word in enumerate(words, 1):
            inner, repeats, optional = word, False, bracketed or (joined and at > 1)
            while m := re.fullmatch(r"(.*?)\s*(?:\.\.\.|…|\+)", inner) or (
                len(nl2sh.usage_words(inner)) == 1
                and re.fullmatch(r"(\[)(.*)\]|<([^<>]*)>|\((.*)\)", inner)
            ):
                repeats |= m.re.groups == 1
                optional |= m.re.groups > 1 and m[1] == "["
                inner = next((g for g in m.groups()[m.re.groups > 1 :] if g is not None), "")
            words_for_flags = r"(?i)\b(?:options|flags)\b" + r"|\b(?:option|flag)\b" * optional
            settled = re.search(words_for_flags, inner)
            named_flag, value_of = value_of, None
            if named_flag and not inner.startswith("-") and not settled:
                if named_flag not in flags:
                    out["unread"].append(f"{named_flag} {word}: it lists no flag {named_flag}")
                continue
            out["flags_first"] |= bool(settled and not found)
            parts = nl2sh.usage_words(inner)
            if inner == "--" and word != inner and not found:  # git add [--] <path>...
                continue
            if inner == "--" and words[at:]:  # another program's words
                facts = {"repeats": True, "together": True, "raw": True, "write": "-- {}"}
                must = not (bracketed or words[at][0] == "[") or None
                found[named(words[at].strip("[].…"))] = {"type": None, "needed": must, **facts}
                return
            # not [chart URL | repo/name]
            alike = "|" in parts and not re.match(r"[a-z]+ \w", inner)
            if alike or parts[:1] == ["--"] != [inner]:  # [-- JOB_ARGS ...]
                walk(parts, optional)
            elif inner.lstrip("(").startswith("-"):
                names = [w for w in re.split(r"[\s|=]+", inner) if w.startswith("-")][:1]
                out["bare" if inner == word else "optional"] += names
                if inner == word and "=" not in word and names:
                    value_of = names[0] if flags.get(names[0], {"value": 1})["value"] else None
            elif not inner and repeats and found:
                found[list(found)[-1]]["repeats"] = True
            elif len(parts) > 1 and any(w[0] in "[<" for w in parts):  # [REPO1 [REPO2 ...]]
                walk(parts, optional)
            elif inner and not settled:
                name = named(re.sub(r"\[+\.\w+\][\w.\]]*", "", inner))  # TYPE[.VERSION][.GROUP]
                one = re.sub(r"_?\d+$", "", name)
                before = next((n for n in found if re.sub(r"_?\d+$", "", n) == one), None)
                if before and repeats:  # file [file ...]
                    found[one] = {**found.pop(before), "repeats": True}
                elif re.search(r"[A-Za-z]", inner) and name not in found:
                    needed = True if not optional else False if exact else None
                    several = True if repeats else False if exact else None
                    facts = {"type": None, "needed": needed, "repeats": several}
                    found[name] = nl2sh.read_value(inner) | facts
                else:
                    out["unread"].append(word)

    walk(nl2sh.usage_words(form), bracketed=False)
    return out


def flag_facts(flag: dict[str, Any], usage: dict[str, Any]) -> dict[str, Any]:
    """What the help says about a flag's value. None is what it doesn't say."""
    text, facts = flag["help"], nl2sh.read_value(flag["value"] or "")
    if flag["value"] in {n.lstrip("-").upper() for n in flag["names"]}:
        facts["type"] = None  # argparse repeats the flag's name: --date DATE
    default = re.search(r"""[(\[]default:? ["']?(.*?)["']?[)\]]""", text)
    # several without brackets may be alternatives
    bare = {*flag["names"]} & {*usage["bare"]} and (usage["exact"] or len(usage["bare"]) == 1)
    optional = default or ({*flag["names"]} & {*usage["optional"]} and usage["exact"])
    must = bare or re.search(r"(?i)[(\[]required[)\]]", text)
    facts["needed"] = True if must else False if optional else None
    facts["default"] = default[1] if default and default[1][:1] != "[" else None
    facts["repeats"] = bool(REPEATS.search(text)) or facts["repeats"]
    listed = r"(?i)(?:allowed values|one of):? ((?:[\w:-]+(?:, (?:or )?|\|))+(?:or )?[\w:-]+)"
    fields = " -> " in text  # `Status -> (string) One of: on, off` is about a part of the value
    if (m := re.search(listed, text)) and not facts["choices"] and not fields:
        facts["choices"] = re.split(r", (?:or )?| or |\|", m[1])
    return facts


def spelled(names: list[str]) -> str:
    """The way the table writes a flag: its first long name, if it has one."""
    return next((n for n in names if n.startswith("--")), names[0])


class Parts(dict[str, dict[str, Any]]):
    """What can change in a command: NAME for a part with a value, name for a switch."""

    def __init__(self, short: bool = False) -> None:
        """Start with no parts. `short` writes -n rather than --lines, which macOS may not know."""
        super().__init__()
        self.short = short
        self.of: dict[str, list[str]] = {}  # the parts each flag gave

    def put(
        self, name: str, kind: str, form: str, facts: dict[str, Any], known: Any = None, **more: Any
    ) -> str:
        """Add one record, under a name nothing else has. The parser object wins over the help."""
        if kind != "switch" and nl2sh.reserved_name(f"{name}_VALUE"):  # by its start: LC_...
            name = f"OPT_{name}"
        while name in self or (kind != "switch" and nl2sh.reserved_name(name)):
            name += "-flag" if kind == "switch" else "_VALUE"
        facts = {"type": "bool"} | facts if kind == "switch" else dict(facts)
        if known and kind != "switch":
            stated = ("type", "needed", "repeats", "choices", "default", "together")
            facts |= {key: known[key] for key in stated if known.get(key) is not None}
        if facts.get("choices"):
            facts["type"] = "choice"
        elif not facts.get("type"):
            facts |= {"type": "text", "assumed": True}
        part = {"kind": kind, "write": form, **facts, **more}
        always = {} if kind == "switch" else {k: part.get(k) for k in ("needed", "repeats")}
        self[name] = {k: v for k, v in part.items() if v not in (None, "", [], False)} | always
        return name

    def flag(self, flag: dict[str, Any], usage: dict[str, Any], **more: Any) -> None:
        """Add the part a flag stands for, or two if it works with and without a value."""
        long, text, value = spelled(flag["names"]), flag["help"], flag["value"]
        name, known = long.lstrip("-"), flag.get("known") or {}
        letter = next((n for n in flag["names"] if len(n) == 2), "") if self.short else ""
        word = shlex.quote(letter or long)
        if value == "true":  # terraform's -input=true
            value, text = None, f"{text} (default true)"
        elif value == "false" and text.lower().split(" ")[0] in name.split("-"):
            value = None  # -or-create=false  Create ...: it says what the flag does when it's on
        elif flag.get("bare"):
            pass  # a correction says it is a switch
        elif not value and not known and re.search(r"\w-(?:dir|file|path)$", long):
            value = "path"  # -plugin-dir  Directory ...: a help that leaves the value out
            flag = {**flag, "value": value}
        optional = known.get("optional") or (value and re.search(r"(?<![A-Z])\[=|^\[\w+\]$", value))
        if name.startswith("no-") and f"--{name[3:]}" in self.of:
            text = f"Turns off {name[3:]}."
        facts = {"help": text, **flag_facts(flag, usage)}
        need = {"needed": facts["needed"]}
        switches = {}
        if value == "false":  # -lock=false is all there is to write
            switches[f"no-{name}"], value = (f"{word}=false", {"help": text} | need), None
        elif not value or optional:
            switches[name] = word, {"help": text} | need
        if not value and "(default true)" in text:  # a Go flag that is on unless it is turned off
            switches[f"no-{name}"] = f"{word}=false", {"help": f"Turns off {name}."}
        given = [self.put(n, "switch", *x, **more) for n, x in switches.items()]
        if value:
            label = name if len(long) > 2 or nl2sh.value_type(value) else value
            joint = "=" if "[=" in value or flag.get("equals") else " "
            if letter:  # sed's -i.bak
                joint = "" if optional else " "
            form = word + joint + "{}"
            given.append(self.put(named(label), "value", form, facts, known, **more))
        self.of |= dict.fromkeys(flag["names"], given)

    def conflicts(self, flags: list[dict[str, Any]], groups: list[list[str]]) -> list[list[str]]:
        """The parts that undo each other, or that the usage or a flag's help keeps apart."""
        found = [[f"--{n[5:]}", n] for n in self.of if n.startswith("--no-")] + groups
        for flag in flags:
            for clause in CONFLICT.findall(flag["help"]):
                found += [[flag["names"][0], other] for other in FLAG_WORD.findall(clause)]
        apart = [sorted({p for n in names for p in self.of.get(n, [])}) for names in found]
        apart += [names for names in self.of.values() if len(names) > 1]
        return [g for i, g in enumerate(apart) if len(g) > 1 and g not in apart[:i]]

    def plain(self, text: str) -> str:
        """A help text with the names of the parts in place of the flags it mentions."""
        return FLAG_WORD.sub(lambda m: self.of.get(m[0], [m[0].lstrip("-")])[-1], text)

    def explained(self) -> dict[str, dict[str, Any]]:
        """The parts as plain data, with their help in a reader's words."""
        said = {n: {**p, "help": self.plain(p["help"])} for n, p in self.items() if "help" in p}
        return {**self, **said}


class Generated(NamedTuple):
    """A command table, what is wrong with it, and what a person should look at."""

    table: dict[str, Any]
    errors: list[str]
    gaps: list[str]
    notes: dict[str, list[str]]


def with_parser(saved: dict[str, Any]) -> dict[str, Any]:
    """The help pages, with what the CLI's parser object states about each command and flag."""
    pages, parser = dict(saved["commands"]), saved.get("parser") or {}
    own = {n: f for f in pages[min(pages, key=len)].get("flags", ()) for n in f["names"]}
    for name, command in parser.items():
        page = pages.get(name, {"failed": "not in the help"})
        if "failed" in page:
            if command["hidden"]:
                continue
            page = {"help": command["help"], "usage": [], "flags": [], "unparsed": []}
        flags = [dict(flag) for flag in page["flags"]]
        rows = [k for k in command["params"] if "--help" not in k["names"]]
        for known in rows:
            # by its long name if it has one: two flags can share a short one
            long = [n for n in known["names"] if n[:2] == "--"] or known["names"]
            same = [f for f in flags if {*f["names"]} & {*long}]
            for flag in same:
                flag["known"] = known
            if known["names"] and not same and not known["hidden"]:
                value = None if known["switch"] else known["type"] or known["dest"].upper()
                flag = {"names": known["names"], "value": value, "help": known["help"]}
                flags.append({**own.get(known["names"][0], flag), "known": known})
        facts = {"group": command["group"], "passes": command.get("passes")}
        pages[name] = {**page, "flags": flags, **facts}
        if not command.get("flags_only"):
            pages[name]["arguments"] = [k for k in rows if not k["names"]]
    return dict(sorted(pages.items()))


def shared_flags(tree: dict[str, Any], root: str) -> tuple[list[Any], list[Any]]:
    """The flags every command takes, and the CLI's own that go before the command word."""
    pages = [page["flags"] for name, page in tree.items() if name != root]
    had = [{name for flag in page for name in flag["names"]} for page in pages]
    own = [f for f in tree[root]["flags"] if not (HELP | {"--version", "-version"}) & {*f["names"]}]
    shared = [f for f in own if any(f in p for p in pages) and all({*f["names"]} <= n for n in had)]
    # `docker [OPTIONS] COMMAND`. Elsewhere a flag only the CLI's own page has is for it alone.
    early = [f for f in own if sum(spelled(f["names"]) in n for n in had) * 2 < len(had)]
    return shared, early if LEADING.search("\n".join(tree[root]["usage"])) else []


def missed(name: str, page: dict[str, Any], tree: dict[str, Any]) -> str | None:
    """Why a page seems to have subcommands that weren't read, or None."""
    if page["group"]:
        read = any(n.startswith(f"{name} ") for n in tree)
        return None if read else "it has a list of subcommands, but none was read"
    first, line = next(iter(page["read"]["arguments"]), ""), " ".join(page["usage"])
    asks = COMMANDISH.search(first) or re.search(r"\{[^}]*\} \.\.\.$", line)
    # its parser says it has none, or it is a subcommand from a usage line
    if not asks or "arguments" in page or name.endswith(" help") or page["group"] is None:
        return None
    return f"its usage line asks for a subcommand, but none was read: {line}"


def generate(tool: str, saved: dict[str, Any], fixes: dict[str, Any]) -> Generated:
    """The table that a CLI's saved help, its parser and its corrections give."""
    notes = defaultdict[str, list[str]](list)
    pages, errors = with_parser(saved), []
    for group in fixes.get("left_out", {}):
        gone = [name for name in pages if within(name, [group])]
        errors += [] if gone else [f"left_out names {group}, but it leaves no command out"]
        pages = {name: page for name, page in pages.items() if name not in gone}
    tree = {name: dict(page) for name, page in pages.items() if "failed" not in page}
    rewritten = {n for n, c in fixes.get("commands", {}).items() if "usage" in c}
    for name in tree.keys() & rewritten:
        tree[name]["usage"] = [f"{name} {fixes['commands'][name]['usage']}"]
    for flag in (f for page in tree.values() for f in page["flags"]):
        if {*flag["names"]} & {*fixes.get("values", ()), *(bare := fixes.get("switches", ()))}:
            # its help doesn't show that it takes one; or it can, but shouldn't: --password[=name]
            flag["bare"] = bool({*flag["names"]} & {*bare})
            flag["value"] = None if flag["bare"] else flag["value"] or "VALUE"
    root = min(pages, key=len)
    if root not in tree:
        return Generated({}, [f"{root}: {pages[root]['failed']}"], [], {})
    gaps = [f"{name}: {page['failed']}" for name, page in pages.items() if "failed" in page]
    alone = [] if saved.get("parser") else [*reversed(tree.values())]  # nothing but help to go by
    listed = {n: f for page in alone for f in page["flags"] for n in f["names"]}
    # its parser stops at an argument
    go = fixes.get("flags_first") or (bool(listed) and not any(n[:2] == "--" for n in listed))
    for name, page in tree.items():
        mine = {n: f for f in page["flags"] for n in f["names"]}
        # What comes before the command, a subcommand without a page and a corrected usage line can
        # show flags that no list has. Another page's flag of that name isn't the same one.
        lone = alone and (name == root or page["group"] is None or name in rewritten)
        for flag in (f for form in page["usage"] if lone for f in flags_in(form)):
            if not {*flag["names"]} & mine.keys():
                page["flags"] = [*page["flags"], flag]
                mine |= dict.fromkeys(flag["names"], flag)
        for flag in (f for form in page["usage"] if name in rewritten for f in flags_in(form)):
            if flag["value"] and (own := mine.get(flag["names"][0])):
                own["value"] = (
                    own["value"] or flag["value"]
                )  # its list doesn't show that it takes one
        read = [read_usage(form.partition(name)[2], listed | mine) for form in page["usage"]]
        # a CLI can show several forms; the first with arguments counts
        page["read"] = next((r for r in read if r["arguments"]), (read or [read_usage("", {})])[0])
        # what it only names is what another page says: "-state, state-out, and -backup are legacy"
        only = [n for r in read for n in [*r["bare"], *r["optional"]]]
        for m in filter(None, (re.match("(--?).* are ", line) for line in page["unparsed"])):
            only += [m[1] + n.lstrip("-") for n in re.findall(r"[\w-]+", m[0])]
        named_only = [n for n in dict.fromkeys(only) if n in listed and n not in mine]
        page["flags"] = page["flags"] + [listed[n] for n in named_only]
        for form, other in zip(page["usage"], read, strict=True):
            beyond = other["arguments"].keys() - page["read"]["arguments"].keys()
            for words in [*other["unread"], *([form] if beyond else [])] * (not page["group"]):
                notes[f"usage not fully read: {words}"].append(name)
    gaps += [f"{n}: {why}" for n, page in tree.items() if (why := missed(n, page, tree))]
    gaps += [] if any(page["flags"] for page in tree.values()) else ["no command has any option"]
    shared, early = shared_flags(tree, root)
    common = Parts(fixes.get("short", False))
    for flag in [*shared, *early]:
        common.flag(flag, tree[root]["read"], early=flag in early)
    # `dbt run --version` works too, but the version is the CLI's own.
    version = [f for f in tree[root]["flags"] if "--version" in f["names"]]
    single = {n for page in tree.values() for n in page["read"]["arguments"]}
    entries: dict[str, Any] = {}
    before: dict[str, list[dict[str, Any]]] = {}  # the flags of a group that go before a subcommand
    for name, page in tree.items():
        skip = [*shared, *early, *(version if name != root else [])]
        own = [f for f in page["flags"] if f not in skip and not HELP & {*f["names"]}]
        found = page["read"]["arguments"]
        if page["group"]:
            below = [p["flags"] for n, p in tree.items() if n.rpartition(" ")[0] == name]
            subs = {named(n.rpartition(" ")[2]) for n in tree if n.startswith(f"{name} ")}
            asks = {named(c) for n, f in found.items() for c in f.get("choices") or [n]}
            if asks & subs or any(map(COMMANDISH.search, found)):
                found = {}  # the name of a subcommand, not an argument of the group's own
            # a flag that all of them have is theirs, unless the group does something by itself
            theirs = [f for f in own if below and f not in version and all(f in c for c in below)]
            own = own if found else [f for f in own if f not in theirs]
            if not own:
                # The help doesn't say whether it does anything but print itself.
                notes["no entry, only subcommands and no flag of its own"].append(name)
                continue
            if name != root and LEADING.search("\n".join(page["usage"])):
                before[name] = own
        parts = Parts(common.short)
        if not page["group"] and "arguments" in page:
            stated = page["arguments"]
            names = [*found]
            if len(found) != len(stated):
                notes["arguments taken from its parser, its usage line shows others"].append(name)
                names = [named(k["dest"]) for k in stated]
            found = {n: found.get(n, {}) | {"known": k} for n, k in zip(names, stated, strict=True)}
        for order, (argument, facts) in enumerate(found.items(), 1):
            known = facts.pop("known", None)
            if argument.endswith("S") and argument[:-1] in single:
                argument = argument[:-1]  # TOPICS here is TOPIC elsewhere
            text = {"help": known["help"]} if known else {}
            facts = {"raw": order > 1 and page.get("passes"), "write": "{}"} | text | facts
            before_sub = {"early": known["early"]} if known and known.get("early") else {}
            form = facts.pop("write")
            parts.put(argument, "positional", form, facts, known, order=order, **before_sub)
        for flag in own:
            parts.flag(flag, page["read"])
        taken = {n for f in page["flags"] for n in f["names"]}
        for group in (g for g in before if name.startswith(f"{g} ")):
            for flag in (f for f in before[group] if spelled(f["names"]) not in taken):
                parts.flag(flag, page["read"], early=len(group.split()))
        parts.of = {**common.of, **parts.of}
        apart = [g for g in parts.conflicts(own, page["read"]["apart"]) if {*g} & parts.keys()]
        entries[name] = {"purpose": parts.plain(page["help"]), "parts": parts.explained()}
        first = found and (page["read"]["flags_first"] or go)
        more = {"apart": apart, "flags_first": first, "same_as": page.get("same_as")}
        entries[name] |= {what: value for what, value in more.items() if value}
    table = {"tool": tool, "version": saved["version"], "root": root, "options": common.explained()}
    table |= {"apart": common.conflicts([*shared, *early], []), "entries": entries}
    entries |= {n: {"purpose": text, "parts": {}} for n, text in fixes.get("plain", {}).items()}
    errors += correct(table, fixes)
    if not errors:
        mark(table, tree, notes)
    notes["no purpose in its help"] += [n for n, entry in entries.items() if not entry["purpose"]]
    return Generated(table, errors, gaps, {n: at for n, at in sorted(notes.items()) if at})


def correct(table: dict[str, Any], fixes: dict[str, Any]) -> list[str]:
    """Put the corrections into the table; say which ones name something that isn't there."""
    errors, everywhere = [], [table["options"], *(e["parts"] for e in table["entries"].values())]
    for name, change in fixes.get("options", {}).items():
        having = [parts[name] for parts in everywhere if name in parts]
        errors += [] if having else [f"options names {name}, but no command has it"]
        for part in having:
            part.update(change)
    for name, change in fixes.get("commands", {}).items():
        if change.get("keep") == []:  # a page that only repeats what its subcommands take
            table["entries"].pop(name, None)
            continue
        entry = table["entries"].get(name)
        if not entry:
            errors.append(f"commands names {name}, but the table has no such command")
            continue
        parts = entry["parts"]
        for other, names in change.get("takes", {}).items():  # `terraform apply` says: as in plan
            theirs = table["entries"].get(other, {"parts": {}})["parts"]
            errors += [f"{other} has no option {n}" for n in names if n not in theirs]
            own = [n for n in names if theirs.get(n, {}).get("kind") == "positional"]
            errors += [f"{name} can't take {n}, an argument of {other}" for n in own]
            parts |= {n: dict(theirs[n]) for n in names if n in theirs}
        if keep := change.get("keep"):
            errors += [f"{name} has no option {n}" for n in keep if n not in parts]
            for option in [n for n in parts if parts[n]["kind"] != "positional" and n not in keep]:
                del parts[option]
            left = [[n for n in group if n in parts] for group in entry.pop("apart", [])]
            entry |= {"apart": some} if (some := [g for g in left if len(g) > 1]) else {}
        for group in [*([n] for n in change.get("options", ())), *change.get("apart", ())]:
            if lost := [n for n in group if n not in parts]:
                errors.append(f"{name} has no option {', '.join(lost)}")
        for option, more in change.get("options", {}).items():
            parts.get(option, {}).update(more)
            if (after := more.get("before")) and after not in parts:
                errors.append(f"{name} has no option {after}")
        if "apart" in change:
            entry["apart"] = [*entry.get("apart", []), *change["apart"]]
        entry.update({k: v for k, v in change.items() if k in ("purpose", "destructive")})
    for parts in everywhere:
        for name in [n for n, p in parts.items() if p.get("before") in parts]:
            moved, order = parts.pop(name), [*parts.items()]
            order.insert([*parts].index(moved.pop("before")), (name, moved))
            parts.clear()
            parts.update(order)
    for name, part in (each for parts in everywhere for each in parts.items()):
        if part["type"] != "choice":
            part.pop("choices", None)
        if part["type"] not in ("choice", *nl2sh.TYPES):
            errors.append(f"{name}: no type is called {part['type']}")
        part.pop("assumed" if part["type"] != "text" else "", None)
    for name, entry in table["entries"].items():
        places: dict[int, str] = {}
        for option, part in entry["parts"].items():
            if "order" in part and (first := places.setdefault(part["order"], option)) != option:
                errors.append(f"{name}: {first} and {option} are both argument {part['order']}")
    return errors


def output_files(parts: dict[str, Any]) -> set[str]:
    """The options and arguments that name a file the command may write over."""
    if any(
        p["kind"] == "switch" and ASKS_TO_OVERWRITE.search(p.get("help", ""))
        for p in parts.values()
    ):
        return set()
    found = set()
    for name, part in parts.items():
        text, written = (
            part.get("help", "").partition(". ")[0],
            part["write"].partition("{")[0].strip(" ="),
        )
        named = OUTPUT.fullmatch(name) or OUTPUT.fullmatch(written)
        if (
            part["kind"] != "switch"
            and part["type"] in ("text", "path")
            and (named or WRITES.search(text))
        ):
            found |= set() if WRITES_NOTHING.search(text) else {name}
    return found


def mark(table: dict[str, Any], tree: dict[str, Any], notes: dict[str, list[str]]) -> None:
    """Mark what looks destructive and isn't settled by a correction; note the uncertain ones."""

    def guess(where: str, item: dict[str, Any], name: str, text: str, line: Line) -> None:
        if "destructive" in item:
            return
        word = DESTROYS.search(name.replace("-", " ").replace("_", " "))
        # some rules need a word after the option
        flagged = any(safety.check(said) for said in (line.text, f"{line.text} -"))
        if flagged or (word and not word[0].lower().endswith("ed")):
            item["destructive"] = True
            return
        if name in writing:
            item["destructive"] = True
            notes["marked destructive, it writes over a file"].append(where)
            return
        acts = False
        if found := DESTROYS.search(text):
            before, done = text[: found.start()], found[0].lower().endswith("ed")
            # "lists deleted topics" and "does not delete" describe; "is deleted" and "deletes" act
            done = done and not re.search(r"\b(?:be|is|are|gets?) $", before)
            # an argument's text says what it is; what happens to it is in the command's
            acts = not (done or HARMLESS.search(before) or item.get("kind") == "positional")
        else:
            found = word or MAY_DESTROY.search(f"{name} {text}")
        if found or ("purpose" in item and (found := MAY_STOP.search(f"{name} {text}"))):
            item |= {"destructive": True} if acts else {}
            said = "marked destructive for" if acts else "not marked, but says"
            notes[f"{said} {found[0]!r}: {text}"].append(where)
        elif "purpose" in item and (warning := tree.get(where, {}).get("warning")):
            notes[f"not marked, but its help warns: {warning}"].append(where)

    entries, writing = table["entries"], set()
    for name, entry in entries.items():
        guess(name, entry, name.rpartition(" ")[2], entry["purpose"], example_line(table, name, ()))
    # a destructive command covers its options
    groups = [(n, n, e["parts"]) for n, e in entries.items() if not e.get("destructive")]
    groups += [("every command", host, table["options"]) for host in [carrier(table)] if host]
    for where, name, parts in groups:
        writing = output_files(parts)
        for option, part in parts.items():
            line = example_line(table, name, (option,))
            guess(f"{where} [{option}]", part, option, part.get("help", ""), line)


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
    table: dict[str, Any], command: str, values: Mapping[str, Any], switches: Iterable[str] = ()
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
        path[part.get("early", 0) - 1].extend(words)
    return Line(chosen, " ".join(word for words in path for word in words), destructive)


def check_values(name: str, part: dict[str, Any], given: list[str]) -> None:
    """Refuse values the part can't take. A <placeholder> stands for one that isn't known yet."""
    if not given or (len(given) > 1 and not part["repeats"]):
        raise ValueError(f"{name} takes one value{', as far as known' * (part['repeats'] is None)}")
    for value in given:
        if PLACEHOLDER.fullmatch(value):
            continue
        if part.get("choices") and value not in part["choices"]:
            raise ValueError(f"{name} must be one of {', '.join(part['choices'])}, not {value!r}")
        # pflag's lists also take several in one value: 0,1,2
        items = value.split(",") if part["repeats"] else [value]
        valid = nl2sh.VALID.get(part["type"] or "")
        if valid and not part.get("choices") and not all(re.fullmatch(valid, i) for i in items):
            raise ValueError(f"{name} must be {part['type']}, not {value!r}")
        if part["kind"] == "positional" and not part.get("raw") and re.match(r"-.", value):
            raise ValueError(f"{name} can't start with a dash: {value!r}")


# ---------------------------------------------------------------------------------- check the table
def carrier(table: dict[str, Any]) -> str | None:
    """A command to try the shared options on: one that isn't destructive by itself."""
    entries = table["entries"].items()
    return next((n for n, e in entries if n != table["root"] and not e.get("destructive")), None)


def example(name: str, part: dict[str, Any]) -> str:
    """A value to check a part with: its first choice, its default, or one of its type."""
    if part.get("choices"):
        return str(part["choices"][0])
    default, valid = str(part.get("default", "")), nl2sh.VALID.get(part["type"] or "")
    if re.fullmatch(valid or r"\w[\w.:/-]*", default):
        return default
    samples = {"int": "1", "float": "1", "duration": "1s", "bool": "true"}
    samples |= {"datetime": "2024-01-02", "key=value": "k=v"}
    return samples.get(part["type"] or "", f"x_{name.lower()}")


def example_line(table: dict[str, Any], command: str, chosen: Iterable[str]) -> Line:
    """The command with these parts and its needed ones, with two values where it takes several."""
    parts = table["options"] | table["entries"][command]["parts"]
    needed = [n for n, p in table["entries"][command]["parts"].items() if p.get("needed")]
    names = dict.fromkeys(compatible([*chosen, *needed], table, command))
    values = {
        n: [example(n, parts[n])] * (2 if parts[n]["repeats"] and n in chosen else 1)
        for n in names
        if parts[n]["kind"] != "switch"
    }
    return build_line(table, command, values, [n for n in names if n not in values])


def compatible(names: Iterable[str], table: dict[str, Any], command: str) -> list[str]:
    """The names in order, without those kept apart from an earlier one."""
    groups, kept = [*table["apart"], *table["entries"][command].get("apart", [])], list[str]()
    for name in names:
        if not any(name in group and {*group} & {*kept} for group in groups):
            kept.append(name)
    return kept


NO_SOURCE = "no independent source for this CLI: it has no parser or manual to compare with"
KINDS = {str: "one line of text", list: "a list", bool: "true or false"}
OPTION = dict(
    help=str, type=str, before=str, destructive=bool, needed=bool, repeats=bool, raw=bool,
    omit=bool, together=bool, choices=list,
)  # fmt: skip
COMMAND = {
    "purpose": str, "destructive": bool, "usage": str, "apart": list, "takes": {"*": list},
    "keep": list, "options": {"*": OPTION},
}  # fmt: skip
FIXES = {
    "help": str, "version": str, "list": str, "binaries": list, "only": list, "values": list,
    "switches": list, "left_out": {"*": str}, "plain": {"*": str}, "short": bool,
    "flags_first": bool,
    "options": {"*": OPTION}, "commands": {"*": COMMAND},
}  # fmt: skip


def misfits(item: Any, shape: Any, where: str) -> list[str]:
    """What is wrong with a correction's fields: unknown, of the wrong type or empty."""
    if not isinstance(shape, dict):
        good = type(item) is shape and str(item).strip() and "\n" not in str(item).strip()
        return [] if good else [f"{where} must be {KINDS[shape]}"]
    if not isinstance(item, dict):
        return [f"{where}: not a mapping: {item!r}"]
    errors = []
    for name, value in item.items():
        if kind := shape.get(name, shape.get("*")):
            errors += misfits(value, kind, f"{where}, {name}")
        else:
            errors.append(f"{where}: unknown field {name}")
    return errors


def fix_errors(fixes: Any) -> list[str]:
    """What is wrong with the corrections on their own, before they meet the help."""
    if errors := misfits(fixes, FIXES, "corrections"):
        return errors
    errors = []
    for asks in (fixes[key] for key in ("help", "list", "version") if key in fixes):
        words = re.sub(r"\{\}|(?<!\S)--(?=\w)", " ", asks).split()
        bad = [w for w in words if w not in ("-h", "-a") and not SIMPLE_WORD.fullmatch(w)]
        errors += [f"{asks}: simple words, not {w!r}" for w in bad]
        if not {"help", "version", "-h"} & {*words}:
            errors.append(f"{asks} doesn't ask for help or the version")
    for name, change in fixes.get("commands", {}).items():
        for group in change.get("apart", []):
            named_all = isinstance(group, list) and all(isinstance(n, str) and n for n in group)
            if not named_all or len(group) < 2:
                errors.append(f"{name}: apart must be lists of two or more names")
        if change.get("destructive") is False and re.search(r"\b(?:delete|reset)\b", name):
            errors.append(f"{name}: a delete or reset stays marked destructive")
    return errors


# ---------------------------------------------------- compare the table with the CLI's own account
Facts = dict[str, dict[str, dict[str, Any]]]  # command -> --flag -> its kind, type and needed


def parser_facts(parser: dict[str, Any]) -> Facts:
    """What the CLI's own parser says of every flag and numbered argument."""
    facts: Facts = {name: {} for name, command in parser.items() if not command["hidden"]}
    for name in facts:
        rows = [p for p in parser[name]["params"] if not p["hidden"] and "--help" not in p["names"]]
        for i, p in enumerate((p for p in rows if not p["names"]), 1):
            facts[name][f"argument {i}"] = {**p, "kind": "positional"}
        for p in rows:
            fact = {**p, "kind": {True: "switch", False: "value", None: None}[p["switch"]]}
            # the table writes a flag's first long name, and a --no- one as another switch
            names = [n for n in p["names"] if n == spelled(p["names"]) or n.startswith("--no-")]
            facts[name] |= dict.fromkeys(names, fact)
    return facts


def manual_facts(root: str, manual: str) -> Facts:
    """The same from the option headings of a manual page."""
    found = re.findall(r"(?m)^ {2,8}(?:-., )?(?!--help)(--[\w.-]+)(?: ([<\[].*))?$", manual)
    unknown = dict.fromkeys(("type", "needed", "choices"))
    return {root: {n: {"kind": "value" if v else "switch", **unknown} for n, v in found}}


def written(part: dict[str, Any]) -> str:
    """The flag that a part writes."""
    return re.split("[= {]", shlex.split(part["write"])[0])[0]


def differences(source: Facts, table: dict[str, Any]) -> dict[str, list[str]]:
    """What the source and the table say differently, each with the commands it is about."""
    found = defaultdict[str, list[str]](list)
    root, entries = table["root"], table["entries"]
    numbered = any(flag.startswith("argument") for flags in source.values() for flag in flags)
    for name, flags in source.items():
        children = [f for n, f in source.items() if n.rpartition(" ")[0] == name]
        if name not in entries and not children:
            found["missing command"].append(name)
            continue
        mine: dict[str, dict[str, Any]] = {}  # flag -> kind -> record
        every = [*table["options"].values(), *entries.get(name, {"parts": {}})["parts"].values()]
        for part in every:
            if part.get("early") and part["kind"] != "positional" and name != root:
                continue
            if part["kind"] != "positional":
                mine.setdefault(written(part), {})[part["kind"]] = part
            elif numbered:
                mine[f"argument {part['order']}"] = {"positional": part}
        # what a group hands down to all its commands is in theirs, and the version is the CLI's
        skip = {"-h", "--version", *(f for f in flags if all(f in c for c in children or [{}]))}
        for flag in flags.keys() - mine.keys() - skip:
            found[f"missing flag {flag}"].append(name)
        # a completion can name only one of --x and --no-x
        for flag in {f for f in mine if not {f, f.replace("--no-", "--")} & flags.keys()} - skip:
            found[f"extra flag {flag}"].append(name)
        for flag in flags.keys() & mine.keys():
            fact, kinds = flags[flag], mine[flag]
            if fact["kind"] and fact["kind"] not in kinds:
                found[f"wrong kind {flag}: {min(kinds)}, not {fact['kind']}"].append(name)
                continue
            part = kinds[fact["kind"] or min(kinds)]
            for key in ("type", "choices", "needed") if fact["kind"] != "switch" else ():
                assumed = key == "type" and "assumed" in part
                theirs, ours = fact[key], None if assumed else part.get(key)
                if key == "choices":
                    theirs, ours = sorted(theirs or []), sorted(ours or []) or None
                if ours is None and theirs:
                    found[f"{key} unknown, it is {theirs}"].append(f"{name} {flag}")
                elif theirs not in (None, [], ours) and (theirs, ours) != ("text", "choice"):
                    found[f"wrong {key} {flag}: {ours}, not {theirs}"].append(name)
    for name in entries.keys() - source.keys():
        found["extra command"].append(name)
    return {what: sorted(names) for what, names in sorted(found.items())}


def refusals(
    table: dict[str, Any], skipped: Iterable[str], exe: str, val: nl2sh.Validators
) -> tuple[int, dict[str, list[str]], dict[str, list[str]]]:
    """How many lines the CLI's parser got, what it rejects, and the made-up values it refuses."""
    entries, host = table["entries"], carrier(table)
    groups = {n: e["parts"] for n, e in entries.items() if n not in {*skipped}}
    if host in groups:
        groups[host] = table["options"] | groups[host]
    # each part alone, and then all that go together in one line. A completion doesn't read what
    # goes between a group and its subcommand, nor several flags before both.
    sets = [(n, [p]) for n, ps in groups.items() for p in ps if ps[p].get("early", 1) == 1]
    late = {n: [p for p in ps if not ps[p].get("early")] for n, ps in groups.items()}
    sets += [(name, compatible(parts, table, name)) for name, parts in late.items()]
    lines, rows = [example_line(table, name, fit) for name, fit in sets], []
    for (name, _), x in zip(sets, lines, strict=True):
        body = x.body.replace(name, entries[name].get("same_as", name), 1)
        rows.append(nl2sh.concrete({"values": x.values, "_vars": [], "_body": body}))
    argvs = [nl2sh.prediction_words(*row) or [] for row in rows]  # none of it reaches bash eval
    errors, excused, blamed = dict[str, list[str]](), dict[str, list[str]](), set[str]()
    results = zip(sets, lines, rows, argvs, val.parse_all(exe, argvs), strict=True)
    for (name, fit), line, (_, values), argv, (status, error) in results:
        if argv and (status == "ok" or (len(fit) > 1 and name in blamed)):
            continue
        why = error or status if argv else "it can't be split safely"
        # A refused argument may be a subcommand the help reader missed: no excuse.
        argument = re.search(r"argument [^-\"'\s]+:", why)
        about = re.search(r"(?i)\b(?:invalid|must be|not valid|does not exist|no such file)\b", why)
        made_up = about and not argument and any(v in why for v in values.values())
        # OKX: it read the line, and then failed on a value
        (excused if made_up or why[:3] == "OKX" else errors).setdefault(why, []).append(line.body)
        blamed.add(name)
    return len(lines), errors, excused


def examine(
    table: dict[str, Any], saved: dict[str, Any], exe: str, val: nl2sh.Validators
) -> tuple[list[str], list[str]]:
    """What is wrong with a table by the CLI's own account, and what a person should know."""
    root, errors, notes, parser = Path(exe).name, list[str](), list[str](), saved.get("parser")

    def compare(source: Facts, table: dict[str, Any], by: str) -> list[str]:
        flags = sum(len(f) for f in source.values())
        notes.append(f"compared {by}: {len(source)} commands and groups, {flags} flags")
        return shortened(differences(source, table))

    if parser:
        source, skipped = parser_facts(parser), [n for n, c in parser.items() if c.get("loose")]
        alone = generate(root, {**saved, "parser": None}, {}).table
        missed = compare(source, alone, "the help reader alone with the CLI's parser")
        notes += [f"  the reader: {what}" for what in missed or ["no difference"]]
        kept = {n: f for n, f in source.items() if not within(n, saved["left_out"])}
        wrong = compare(kept, table, "the table with that parser, which it is made from")
        partial = parser[root].get("partial")  # aws's index lacks `s3 sync --delete`
        errors += [w for w in wrong if not (partial and w[:5] == "extra" and w in missed)]
        count, refused, excused = refusals(table, skipped, exe, val)
        tried = f"{count} lines, {sum(map(len, refused.values()))} rejected"
        notes.append(f"its own parser: {tried if count else 'no way to ask it about a line'}")
        notes += [f"  made-up value refused: {what}" for what in shortened(excused)]
        errors += shortened(refused)
        if skipped and count:
            notes.append(f"not parsed, they take unknown flags: {', '.join(skipped)}")
    elif "manual" in table["entries"].get(root, {"parts": {}})["parts"]:
        source = manual_facts(root, val._help(exe, ["--manual"])[1])
        errors += compare(source, table, "the table with the CLI's manual")
    else:
        notes.append(NO_SOURCE)
    if not parser:
        errors += shortened(unlisted(saved, table))
    for name, entry in table["entries"].items():
        for line in (example_line(table, name, (part,)) for part in entry["parts"]):
            if not line.destructive and safety.check(line.text):
                errors.append(f"not marked destructive, but dex.safety flags it: {line.body}")
    return errors, notes


def unlisted(saved: dict[str, Any], table: dict[str, Any]) -> dict[str, list[str]]:
    """The flags a page lists, or shows in its usage or an unparsed line, that the table lacks."""
    found = defaultdict[str, list[str]](list)
    for name, entry in table["entries"].items():
        if name in saved.get("chosen", ()):  # the corrections keep only some of its flags
            continue
        page = saved["commands"][name]
        parts = (table["options"] | entry["parts"]).values()
        shown = [flag for form in page["usage"] for flag in flags_in(form)]
        same = {n: spelled(f["names"]) for f in [*shown, *page["flags"]] for n in f["names"]}
        ours = {same.get(flag, flag) for flag in map(written, parts)}
        said = FLAG_WORD.findall("\n".join([*page["usage"], *page["unparsed"]]))
        for flag in {same.get(n, n) for n in [*same, *said]} - ours - HELP - {"-h", "--version"}:
            found[f"its help names {flag}, but the table doesn't have it"].append(name)
    return dict(sorted(found.items()))


def shortened(found: dict[str, list[str]]) -> list[str]:
    """One line for each finding, with the first places that have it."""
    more = {what: f" and {len(at) - 2} more" if len(at) > 2 else "" for what, at in found.items()}
    return [f"{what}: {', '.join(at[:2])}{more[what]}" for what, at in found.items()]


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
    val, fixes = nl2sh.Validators(None, True), fixes_for(tool)
    exes, version = locate(tool, val)
    tree, exe = read_cli(exes, val, fixes), next(iter(exes.values()))
    up = [name for name, page in tree.items() if page.get("group")]
    parser = {n: c for x in exes.values() for n, c in (val.parameters(x, up) or {}).items()} or None
    if parser:
        parser = {n: c for n, c in parser.items() if wanted(n, fixes.get("only", []))}
        for page, command in ((tree.get(n, {}), c) for n, c in parser.items() if c.get("loose")):
            # what a CLI ships for its completion lists another name of a flag as another flag
            flags = [flag["names"] for flag in page.get("flags", ())]
            other = {n for names in flags for n in names if n != spelled(names)}
            command["params"] = [p for p in command["params"] if not other & {*p["names"]}]
        parser |= {n: parser[p["same_as"]] for n, p in tree.items() if p.get("same_as") in parser}
    path = cache_file("help", tool)
    path.write_text(json.dumps({"version": version, "commands": tree, "parser": parser}, indent=1))
    print(f"{tool} {version}: {len(tree)} help pages -> {path}")
    lines = [f"  failed: {n}: {c['failed']}\n" for n, c in tree.items() if "failed" in c]
    lines += [f"  unparsed: {n}: {w}\n" for n, c in tree.items() for w in c["unparsed"]]
    print("".join(lines), end="")
    error = tree[Path(exe).name].get("failed")
    if not parser and not any(c["flags"] for c in tree.values()):
        error = error or "no flag found; the reader doesn't know this help style"
    return report(tool, [error] if error else [])


def report(tool: str, errors: list[str]) -> int:
    """Print the errors; return the exit code."""
    print("".join(f"{tool}: {error}\n" for error in errors), end="", file=sys.stderr)
    return 1 if errors else 0


def built(tool: str) -> tuple[Generated, dict[str, Any]]:
    """The tool's generated table and the saved help it comes from."""
    if not (path := cache_file("help", tool)).exists():
        sys.exit(f"{path} is missing; run: python onboard.py read {tool}")
    saved = json.loads(path.read_text())
    return generate(tool, saved, fixes_for(tool)), saved


def counted(table: dict[str, Any]) -> str:
    """How large the table is, and how many of its values have a fact that no source states."""
    everywhere = [table["options"], *(e["parts"] for e in table["entries"].values())]
    parts = [p for group in everywhere for p in group.values() if p["kind"] != "switch"]
    counts = [f"{sum(p[k] is None for p in parts)} {k}" for k in ("needed", "repeats")]
    size = f"{len(table['entries'])} commands, {sum(map(len, everywhere))} parts"
    values = f"{len(parts)} values, {sum('assumed' in p for p in parts)} assumed text"
    return f"{size}, {len(table['options'])} shared; {values}; unknown: {', '.join(counts)}"


def write_table(tool: str) -> int:
    """Write the generated table; print what a person should look at."""
    (table, errors, gaps, notes), saved = built(tool)
    if (code := report(tool, errors + gaps)) and errors:
        return code
    path = cache_file("tables", tool)
    path.write_text(json.dumps(table, indent=1) + "\n")
    print(f"{tool} {table['version']}: {counted(table)}\n  -> {path}")
    print(f"  unparsed help lines: {sum(len(c['unparsed']) for c in saved['commands'].values())}")
    print("".join(f"  {', '.join(names)}: {note}\n" for note, names in notes.items()), end="")
    return code


def check(tool: str) -> int:
    """Compare the table with what the CLI says of itself; print every difference."""
    (table, errors, gaps, doubts), saved = built(tool)
    if not saved["parser"]:  # then nothing else shows what a usage line lost
        gaps += [f"{', '.join(at)}: {what}" for what, at in doubts.items() if what[:5] == "usage"]
    errors += [f"incomplete: {gap}" for gap in gaps]
    if table and not errors:
        val = nl2sh.Validators(None, True)
        exes, version = locate(tool, val)
        if table["version"] != version:
            errors.append(f"the saved help is for {table['version']}, but the CLI is {version}")
        fixes = fixes_for(tool)
        saved["left_out"] = fixes.get("left_out", {})
        kept = {name for name, change in fixes.get("commands", {}).items() if "keep" in change}
        saved["chosen"] = kept | {*fixes.get("plain", {})}
        found, notes = examine(table, saved, next(iter(exes.values())), val)
        errors += found
        fine = "nothing found, but only its own help was checked" if NO_SOURCE in notes else "ok"
        print(f"{tool} {version}: {counted(table)}")
        print("".join(f"  {note}\n" for note in notes), end="")
    print(f"{tool}: {f'{len(errors)} problem(s)' if errors else fine}")
    return report(tool, errors)


def list_entries(tool: str) -> int:
    """Print each command, what it is for and what can change in it, without its flags."""
    table = built(tool)[0].table
    groups = {f"every {tool} command takes these too": table["options"]} if table["options"] else {}
    groups |= {f"{name}: {e['purpose']}": e["parts"] for name, e in table["entries"].items()}
    for title, parts in groups.items():
        print(title)
        for name, part in parts.items():
            word = " | ".join(part.get("choices", [])) or part["type"]
            hints = [word + "?" * ("assumed" in part)] if part["kind"] != "switch" else []
            for fact in ("needed", "repeats") if hints else ():
                hints += [f"{fact}?"] if part[fact] is None else [fact] if part[fact] else []
            hint = f" ({', '.join(hints)})" if hints else ""
            print(f"  {name}{hint}: {part.get('help', '')}".rstrip(": "))
    print(f"{counted(table)} (shown with a ?). A name in lower case is a switch.")
    return 0


def main() -> int:
    """Run one step for one tool."""
    raw = argparse.RawDescriptionHelpFormatter
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=raw)
    steps = {"read": read, "generate": write_table, "check": check, "list": list_entries}
    parser.add_argument("step", choices=steps)
    parser.add_argument("tool")
    args = parser.parse_args()
    return steps[args.step](args.tool)


if __name__ == "__main__":
    sys.exit(main())
