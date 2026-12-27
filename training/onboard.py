#!/usr/bin/env python3
"""Onboard a CLI: read its real help, then check the command table drafted from it.

    python onboard.py read rpk     # the CLI's commands and flags -> $NL2SH_CACHE/help/rpk.json
    python onboard.py check rpk    # check commands/rpk.yaml against that file and the real CLI
    python onboard.py list rpk     # what each entry is for and what can change, without its command

COMMANDS.md says how to draft the table. Nothing here depends on which tool it is: what differs
between tools is in tools/<tool>.yaml and commands/<tool>.yaml. A CLI only runs with --help or
--version. Drafted commands reach only the offline parsers in nl2sh.OFFLINE_PARSERS.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import shutil
import subprocess  # nosec B404  # only its TimeoutExpired is used here
import sys
from collections import Counter
from collections.abc import Iterator, Mapping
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
VOCABULARY = nl2sh.ROOT / "vocabulary.yaml"

FLAG_HEADING = re.compile(
    r"(?:[\w-]+ ){0,3}(?:flags|options|optional arguments)\b.*:\s*$", re.IGNORECASE
)
COMMAND_HEADING = re.compile(r"(?:[\w-]+ ){0,3}(?:sub)?commands\b.*:\s*$", re.IGNORECASE)
COMMAND_LINE = re.compile(r"(?P<name>[a-z0-9][\w.-]*)(?:\s+(?P<help>\S.*))?$")
CHOICES = re.compile(r"\s+\{([\w.,-]+)\}")  # argparse lists its subcommands as {build,check}
FLAG_NAME = re.compile(r"(-[^\s,=\[]+)(?:(?:[ =]|(?=\[))(.*[^:]))?")
BRACKETED = re.compile(r"<[^>]*>|\[[^\]]*\]+|\{[^}]*\}")
SIMPLE_WORD = re.compile(r"[a-z0-9][a-z0-9-]*")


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
        flags.append({"names": [m[1] for m in names if m], "value": value, "help": text})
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


def read_cli(exe: str, val: nl2sh.Validators, table: dict[str, Any]) -> dict[str, Any]:
    """Every command the CLI's help leads to, plus the table's `hidden` ones it doesn't list."""
    tree: dict[str, dict[str, Any]] = {}

    def add(name: str, summary: str) -> dict[str, str]:
        """Read one command's page into the tree; return its subcommands and their help."""
        entry = tree[name] = {"help": summary, "usage": "", "flags": [], "unparsed": []}
        words = name.split()
        try:
            code, text = val._help(exe, [*words[1:], "--help", *table.get("help", "").split()])
        except subprocess.TimeoutExpired:
            entry["failed"] = "--help timed out"
            return {}
        usage = re.search(r"(?m)^[Uu]sage:\s*(\S[^\n]*)", text)
        entry["usage"] = usage[1] if usage else ""
        if code:
            entry["failed"] = f"--help exited with {code}"
            return {}
        # A wrong subcommand can print its parent's page. The CLI's own page can't be another's.
        if len(words) > 1 and entry["usage"].split()[: len(words)] != words:
            entry["failed"] = "--help printed no usage line for this command"
            return {}
        page = read_page(text)
        entry.update(flags=page["flags"], unparsed=page["unparsed"])
        # A page with a command heading takes no other word, even if no command could be read.
        entry["group"] = bool(page["commands"] or nl2sh.HAS_SUBCOMMANDS.search(text))
        return {f"{name} {sub}": line for sub, line in page["commands"].items()}

    level = {Path(exe).name: ""}
    while level:
        with ThreadPoolExecutor(4) as pool:
            pages = pool.map(add, level, level.values())
            level = {sub: line for page in pages for sub, line in page.items()}
    for name in table.get("hidden", []):
        # Only under a command that has subcommands: `docker run alpine --help` would run alpine.
        if tree.get(name.rpartition(" ")[0], {}).get("group"):
            add(name, "")
        else:
            why = "it is not under a command with subcommands"
            tree[name] = {"help": "", "usage": "", "flags": [], "unparsed": [], "failed": why}
    return tree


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


def help_file(tool: str) -> Path:
    """Where `read` leaves a CLI's help. Not committed: vendors own their help text."""
    return nl2sh.CACHE / "help" / f"{tool}.json"


def leaves(tree: dict[str, Any]) -> list[str]:
    """The commands that do something: those without subcommands."""
    groups = {name.rpartition(" ")[0] for name in tree}
    return [name for name in tree if name not in groups]


# ---------------------------------------------------------------------------------- check the table
class Variant(NamedTuple):
    """One command an entry stands for: its base, with none, one or two of its parts."""

    command: str
    values: dict[str, str]
    destructive: bool


def variants(entry: dict[str, Any]) -> Iterator[Variant]:
    """The base, the base with each part, and with each two parts that no `apart` group holds."""
    # shortcut: parts go after the base, upgrade when a CLI needs an option before its arguments
    parts, apart = entry.get("parts", {}), entry.get("apart", [])
    pairs = [p for p in combinations(parts, 2) if not any({*p} <= {*group} for group in apart)]
    for chosen in [(), *combinations(parts, 1), *pairs]:
        command = " ".join([entry["base"], *(parts[n]["add"] for n in chosen)])
        used = nl2sh.VAR_REF.findall(command)
        values = {k: str(v) for k, v in entry["values"].items() if k in used}
        marked = any(x.get("destructive", False) for x in (entry, *(parts[n] for n in chosen)))
        yield Variant(command, values, marked)


def misfits(item: Any, needed: Mapping[str, type], optional: Mapping[str, type]) -> list[str]:
    """What is wrong with one mapping's fields: missing, unknown, of the wrong type or empty."""
    if not isinstance(item, dict):
        return [f"not a mapping: {item!r}"]
    kinds = {**needed, **optional}
    return [f"no {name}" for name in needed if name not in item] + [
        f"unknown field {name}" if name not in kinds else f"{name} must be {TYPES[kinds[name]]}"
        for name, value in item.items()
        if name not in kinds or not isinstance(value, kinds[name]) or not str(value).strip()
    ]


TYPES = {str: "text", list: "a list", dict: "a mapping", bool: "true or false"}
TABLE = {"tool": str, "version": str, "entries": list, "left_out": dict}
ENTRY = {"action": str, "object": str, "purpose": str, "base": str, "values": dict}


def shell_error(text: str) -> str | None:
    """Why a base, part or value is more than plain words of one command, or None."""
    if nl2sh._SUBSTITUTION.search(text):
        return "a command or process substitution"
    bare = re.sub(r"""'[^']*'|"(?:[^"\\]|\\.)*"|\\.""", "", text)
    if re.search(r"""['"\\]""", bare):
        return "an unmatched quote"
    return "a pipe, a redirect or a second command" if re.search(r"[|&;<>()\n]", bare) else None


def help_errors(table: Any) -> list[str]:
    """Problems with the only two fields that decide what `read` runs."""
    if not isinstance(table, dict):
        return ["the table is not a mapping"]
    fields = {"help": str, "hidden": list}
    if errors := misfits({k: v for k, v in table.items() if k in fields}, {}, fields):
        return errors
    hidden = table.get("hidden", [])
    if not all(isinstance(name, str) and name for name in hidden):
        return [f"hidden must list command names as text: {hidden}"]
    words = [("help", w) for w in table.get("help", "").split()]
    words += [("hidden", w) for name in hidden for w in name.split(" ")]
    return [f"{k} takes simple words, not {w!r}" for k, w in words if not SIMPLE_WORD.fullmatch(w)]


def entry_errors(entry: Any, vocabulary: dict[str, dict[str, str]]) -> list[str]:
    """What is wrong with one entry on its own."""
    if errors := misfits(entry, ENTRY, {"parts": dict, "apart": list, "destructive": bool}):
        return errors
    parts, mark = entry.get("parts", {}), {"destructive": bool}
    if errors := [
        f"part {n}: {e}" for n, p in parts.items() for e in misfits(p, {"add": str}, mark)
    ]:
        return errors
    for field in ("action", "object"):
        if entry[field] not in vocabulary[f"{field}s"]:
            errors.append(f"{field} {entry[field]!r} is not in vocabulary.yaml")
    if entry["action"] in ("delete", "reset") and not entry.get("destructive"):
        errors.append(f"a {entry['action']} must be marked destructive")
    if len(entry["purpose"].splitlines()) > 1:
        errors.append("purpose must be one line")
    values, used, unset = entry["values"], set(nl2sh.VAR_REF.findall(entry["base"])), set()
    for name, part in parts.items():
        # YAML reads a part called on as True
        if not isinstance(name, str) or not re.fullmatch(r"\w[\w-]*", name):
            errors.append(f"a part's name must be one word of text, without a dash first: {name!r}")
        own = values.keys() & set(nl2sh.VAR_REF.findall(part["add"]))
        if own != values.keys() & {name} or name in used:
            errors.append(f"part {name} must be called after the one value it adds, or add none")
    for group in entry.get("apart", []):
        if not isinstance(group, list) or any(name not in list(parts) for name in group):
            errors.append(f"apart must be lists of this entry's parts: {group}")
    for text in (entry["base"], *(part["add"] for part in parts.values())):
        if why := shell_error(text):
            errors.append(f"{why} in: {text}")
        used |= set(nl2sh.VAR_REF.findall(text))
        # a token may come from the environment, by the same rule as for templates
        unset |= set(nl2sh.unset_values(text, values.keys() | nl2sh.ENV_NAMES))
    if odd := unset | (values.keys() - used):
        errors.append(f"used without a value, or a value never used: {', '.join(map(str, odd))}")
    for name, default in values.items():
        if nl2sh.reserved_name(str(name)):
            errors.append(f"{name} is a name the shell or a CLI already uses")
        if why := shell_error(nl2sh.dummy_for(str(default))):
            errors.append(f"{why} in {name}={default}")
        elif nl2sh.made_up_default({"name": name, "default": default}):
            errors.append(f"{name}={default} is a made-up default, use <a-placeholder>")
    return errors


def table_errors(table: Any, tool: str, vocabulary: dict[str, dict[str, str]]) -> list[str]:
    """Everything wrong with a table that shows without the CLI."""
    if errors := help_errors(table) or misfits(table, TABLE, {"help": str, "hidden": list}):
        return errors
    if table["tool"] != tool:
        errors.append(f"the table says it is for {table['tool']}, not {tool}")
    if not table["entries"]:
        errors.append("the table has no entries")
    for group, reason in table["left_out"].items():
        if not isinstance(reason, str) or not reason.strip():
            errors.append(f"left_out gives no reason for {group}")
    for number, entry in enumerate(table["entries"], 1):
        base = entry.get("base") if isinstance(entry, dict) else None
        errors += [f"entry {number} ({base}): {e}" for e in entry_errors(entry, vocabulary)]
    if not errors:
        keys = Counter((entry["action"], entry["object"]) for entry in table["entries"])
        errors += [f"{n} entries are called {' '.join(k)}" for k, n in keys.items() if n > 1]
    return errors


def destructive_marks(table: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Commands dex.safety flags without a mark (errors), and marked ones it doesn't (reported)."""
    unmarked, unflagged = [], []
    for v in (v for e in table["entries"] for v in variants(e)):
        rules = safety.check(assemble([{"name": k} for k in v.values], v.values, v.command))
        if rules and not v.destructive:
            unmarked.append(f"not marked destructive, but dex.safety flags it: {v.command} {rules}")
        if v.destructive and not rules:
            unflagged.append(v.command)
    return unmarked, unflagged


def help_error(command: str, tree: dict[str, Any]) -> str | None:
    """Where a command disagrees with the CLI's collected help, or None."""
    words = shlex.split(command)
    path, rest = words[0], words[1:]
    if path not in tree:
        return f"{path} is not this CLI"
    while rest and f"{path} {rest[0]}" in tree:
        path = f"{path} {rest.pop(0)}"
    if failed := tree[path].get("failed"):
        return f"{path}: {failed}"
    flags = {name: flag for flag in tree[path]["flags"] for name in flag["names"]}
    given = []
    while rest:
        word = rest.pop(0)
        if not word.startswith("-") or word in ("-", "--"):
            if tree[path]["group"]:  # nor may nl2sh.py's walk down the subcommands meet this word
                return f"{path} has no command {word}"
            if word == "--":
                break
            continue
        name, attached, _ = word.partition("=")
        flag = flags.get(name)
        if not flag and not word.startswith("--"):  # -sSL or -n5
            for i, letter in enumerate(word[1:], 2):
                flag = flags.get(f"-{letter}")
                if not flag or flag["value"] or i == len(word):
                    attached = word[i:]
                    break
                given.append(flag)
        if not flag:
            return f"{path} has no flag {name}"
        given.append(flag)
        if attached and not flag["value"]:
            return f"{path} {name} takes no value"
        if flag["value"] and "[=" not in flag["value"] and not attached:
            if not rest:
                return f"{path} {name} needs a value"
            rest.pop(0)
    for flag in given:
        if given.count(flag) > 1 and not re.search(r"repeatable|\(s\)", flag["help"]):
            return f"{path} {flag['names'][-1]} is given twice, and its help doesn't say it repeats"
        for clause in re.findall(r"(?i)(?:incompatible|mutually exclusive)[^.;)]*", flag["help"]):
            for name in re.findall(r"(?<![\w-])--?[A-Za-z][\w-]*", clause):
                other = flags.get(name)
                if other and other is not flag and other in given:
                    return f"{path} {flag['names'][-1]} is incompatible with {name}, says its help"
    return None


def coverage(table: dict[str, Any], tree: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Errors for commands neither in the table nor left out, and the coverage lines to print."""
    commands = leaves(tree)
    covered = set()
    for entry in table["entries"]:
        words = shlex.split(entry["base"])
        covered |= {p for i in range(len(words)) if (p := " ".join(words[: i + 1])) in tree}
    todo = [c for c in commands if c not in covered]
    errors, lines = [], []
    groups: dict[str, list[str]] = {group: [] for group in table["left_out"]}
    for command in todo:
        # the most specific group gives the reason
        match = [g for g in groups if f"{command} ".startswith(f"{g} ")]
        if match:
            groups[max(match, key=len)].append(command)
        else:
            errors.append(f"neither in the table nor under left_out: {command}")
    for group, members in groups.items():
        if not members:
            errors.append(f"left_out names {group}, but it leaves no command out")
        lines.append(f"    {group} ({len(members)}): {table['left_out'][group]}")
    done = len(commands) - len(todo)
    head = f"  commands: {len(commands)} in the CLI, {done} in the table, {len(todo)} left out"
    return errors, [head, *lines]


def parser_errors(every: list[Variant], exe: str, val: nl2sh.Validators) -> list[str]:
    """The commands the CLI's own offline parser rejects. Only for nl2sh.OFFLINE_PARSERS."""
    val.split = nl2sh.prediction_words  # a draft never reaches bash eval

    def parse(v: Variant) -> str | None:
        values = {k: nl2sh.dummy_for(d) for k, d in v.values.items()}
        row = {"values": values, "_vars": [{"name": k} for k in values], "_body": v.command}
        parser, status, error = val.run(row, Path(exe).parent)
        if parser == "bash":
            return error or "no parser took it"
        return None if status == "ok" else error or status

    with ThreadPoolExecutor(4) as pool:
        results = pool.map(parse, every)
        return [f"{v.command}: {e}" for v, e in zip(every, results, strict=True) if e]


def not_rebuilt(table: dict[str, Any], templates: list[dict[str, Any]]) -> list[str]:
    """The training templates whose words and default values no variant gives."""
    built = [(shlex.split(v.command), v.values) for e in table["entries"] for v in variants(e)]
    lost = []
    for t in templates:
        values = {x["name"]: str(x["default"]) for x in t.get("vars") or []}
        if (shlex.split(t["body"]), values) not in built:
            lost.append(t["id"])
    return lost


def load(path: Path) -> Any:
    """One YAML file, or a clear exit."""
    try:
        return yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as e:
        sys.exit(f"can't read {path}: {e}")


def read(tool: str) -> int:
    """Save the CLI's help as data, and say what couldn't be read."""
    drafted = COMMANDS / f"{tool}.yaml"
    table = load(drafted) if drafted.exists() else {}
    if errors := help_errors(table):
        sys.exit("\n".join(f"{tool}: {error}" for error in errors))
    val = nl2sh.Validators(None, True)
    exe, version = locate(tool, load(nl2sh.TOOLS / f"{tool}.yaml"), val)
    tree = read_cli(exe, val, table)
    path = help_file(tool)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": version, "commands": tree}, indent=1))
    failed = {name: c["failed"] for name, c in tree.items() if "failed" in c}
    unparsed = [f"{name}: {line}" for name, c in tree.items() for line in c["unparsed"]]
    print(f"{tool} {version}: {len(leaves(tree))} commands -> {path}")
    print("".join(f"  failed: {name}: {why}\n" for name, why in failed.items()), end="")
    print("".join(f"  unparsed: {line}\n" for line in unparsed), end="")
    # A page that fails deeper down only matters if the table uses it; `check` says so.
    errors = [
        f"{n}: {failed[n]}" for n in (Path(exe).name, *table.get("hidden", [])) if n in failed
    ]
    if not errors and not any(c["flags"] for c in tree.values()):
        errors = ["no flag found; the reader doesn't know this help style"]
    for error in errors:
        print(f"{tool}: {error}", file=sys.stderr)
    return 1 if errors else 0


def check(tool: str) -> int:
    """Check one table; print its coverage and every problem."""
    table = load(COMMANDS / f"{tool}.yaml")
    errors = table_errors(table, tool, load(VOCABULARY))
    if not errors:
        cfg, val = load(nl2sh.TOOLS / f"{tool}.yaml"), nl2sh.Validators(None, True)
        exe, version = locate(tool, cfg, val)
        if not help_file(tool).exists():
            sys.exit(f"{help_file(tool)} is missing; run: python onboard.py read {tool}")
        saved = json.loads(help_file(tool).read_text())
        for source, other in (("the CLI", version), ("the saved help", saved["version"])):
            if table["version"] != other:
                errors.append(f"the table is for {table['version']}, but {source} is {other}")
        tree = saved["commands"]
        failed = [n for n in table.get("hidden", []) if tree.get(n, {"failed": 1}).get("failed")]
        errors += [f"hidden command {name} has no help; run read again" for name in failed]
        every = [v for e in table["entries"] for v in variants(e)]
        # each problem once, with the first command that has it
        found = {e: v.command for v in reversed(every) if (e := help_error(v.command, tree))}
        errors += [f"{e}: {command}" for e, command in found.items()]
        unmarked, unflagged = destructive_marks(table)
        uncovered, lines = coverage(table, tree)
        errors += unmarked + uncovered
        how = "the CLI's help only, not a parser"
        if Path(exe).name in nl2sh.OFFLINE_PARSERS:
            # The parser runs parts of the CLI, so only commands that agree with the help reach it.
            how = "the CLI's help; its own parser did not run, because earlier checks failed"
            if not errors:
                how = "the CLI's help and its own parser"
                errors += parser_errors(every, exe, val)
        lost = not_rebuilt(table, cfg["templates"])
        print(f"{tool} {version}: {len(table['entries'])} entries, {len(every)} commands")
        print(f"  checked against: {how}")
        print("\n".join(lines))
        print(f"  commands whose help failed: {sum('failed' in c for c in tree.values())}")
        print(f"  unparsed help lines: {sum(len(c['unparsed']) for c in tree.values())}")
        print(f"  marked destructive, not flagged by dex.safety: {', '.join(unflagged) or 'none'}")
        rebuilt = len(cfg["templates"]) - len(lost)
        print(f"  templates rebuilt: {rebuilt} of {len(cfg['templates'])}", end="")
        print(f"; not: {', '.join(lost)}" if lost else "")
    for error in errors:
        print(f"{tool}: {error}", file=sys.stderr)
    print(f"{tool}: {f'{len(errors)} problem(s)' if errors else 'ok'}")
    return 1 if errors else 0


def list_entries(tool: str) -> int:
    """Print what each entry is for and what can change in it, without its command."""
    for e in load(COMMANDS / f"{tool}.yaml")["entries"]:
        options = [name for name in e.get("parts", {}) if name not in e["values"]]
        print(f"{e['action']} {e['object']}: {e['purpose']}")
        print(f"  values: {', '.join(e['values'])}\n  options: {', '.join(options)}")
    return 0


def main() -> int:
    """Run one step for one tool."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("step", choices=("read", "check", "list"))
    parser.add_argument("tool")
    args = parser.parse_args()
    return {"read": read, "check": check, "list": list_entries}[args.step](args.tool)


if __name__ == "__main__":
    sys.exit(main())
