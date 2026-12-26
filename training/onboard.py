#!/usr/bin/env python3
"""Onboard a CLI: read its real help, then check the command table drafted from it.

    python onboard.py read rpk     # the CLI's commands and flags -> $NL2SH_CACHE/help/rpk.json
    python onboard.py check rpk    # check commands/rpk.yaml against that file and the real CLI

COMMANDS.md says how to draft the table. Nothing here depends on which tool it is: what differs
between tools is in tools/<tool>.yaml and commands/<tool>.yaml. The CLI only ever runs with --help
or --version, or through the offline parsers nl2sh.py already has.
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
from collections.abc import Iterator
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

FLAG_HEADING = re.compile(r"(?:[A-Z][\w ]* )?(?:Flags|Options)\b.*:\s*$")
# `-n, --num int   help`, `--defer / --no-defer   help`, `--log-level [debug|info]   help`
FLAG_LINE = re.compile(
    r"\s+(?P<names>-[^\s,=\[]+(?:(?:, | / )-[^\s,=\[]+)*)"
    r"(?:(?:[ =]|(?=\[))(?P<value>\S+(?: \S+)*))?(?:\s{2,}(?P<help>\S.*))?\s*$"
)
COMMAND_LINE = re.compile(r"\s+(?P<name>[a-z0-9][\w.-]*)(?:\s+(?P<help>\S.*))?$")


# ------------------------------------------------------------------------------------ read the help
def read_page(text: str) -> dict[str, Any]:
    """The flags and subcommands one help page lists, and the lines of those lists it can't read."""
    flags: list[dict[str, Any]] = []
    commands: dict[str, dict[str, Any]] = {}
    unparsed: list[str] = []
    # `curl --help all` is a bare list of flags, with no heading over it.
    section = "" if any(map(FLAG_HEADING.match, text.splitlines())) else "flags"
    column = 0
    last: dict[str, Any] | None = None  # the entry a wrapped help line continues
    for line in text.splitlines():
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        if not indent:
            section = (
                "flags"
                if FLAG_HEADING.match(line)
                else "commands"
                if nl2sh.HAS_SUBCOMMANDS.match(line)
                else ""
            )
            last, column = None, 0
            continue
        if not section:
            continue
        column = column or indent
        # A flag without a short form sits four columns in, under the long names.
        starts = line.lstrip()[0] == "-" and indent <= column + 4
        if section == "commands":
            starts = indent == column
        if not starts and last:
            last["help"] = f"{last['help']} {line.strip()}".strip()
        elif section == "commands" and starts and (m := COMMAND_LINE.match(line)):
            last = {"help": m["help"] or ""}
            commands[m["name"]] = last
        elif (
            section == "flags"
            and starts
            and (m := FLAG_LINE.match(line))
            and ", -" not in (m["value"] or "")  # `-f FILE, --file FILE` needs its own reader
        ):
            last = {"names": m["names"], "value": m["value"], "help": m["help"] or ""}
            flags.append(last)
        else:
            unparsed.append(line.strip())
            last = None
    return {
        # `--defer / --no-defer` is two flags, not one flag with two names.
        "flags": [
            {**flag, "names": names.split(", ")}
            for flag in flags
            for names in flag["names"].split(" / ")
        ],
        "commands": {name: entry["help"] for name, entry in commands.items()},
        "unparsed": unparsed,
    }


def add_command(
    tree: dict[str, dict[str, Any]], name: str, summary: str, text: str
) -> dict[str, str]:
    """Put a command and its help page in the tree; return its subcommands and their help."""
    usage = re.search(r"Usage:\s*(\S[^\n]*)", text)
    tree[name] = {"help": summary, "usage": usage[1] if usage else "", "flags": []}
    words = name.split()
    # A wrong subcommand can print its parent's page. The CLI's own page can't be another's.
    if len(words) > 1 and (not usage or usage[1].split()[: len(words)] != words):
        tree[name]["unparsed"] = ["--help printed no usage line for this command"]
        return {}
    page = read_page(text)
    tree[name].update(flags=page["flags"], unparsed=page["unparsed"])
    return {f"{name} {sub}": line for sub, line in page["commands"].items()}


def read_cli(exe: str, val: nl2sh.Validators, table: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Every command the CLI's help leads to, plus the table's `hidden` ones it doesn't list."""
    full_help = table.get("help", "--help").split()

    def page_text(name: str) -> str:
        try:
            return val._help(exe, [*name.split()[1:], *full_help])[1]
        except subprocess.TimeoutExpired:
            return ""

    out: dict[str, dict[str, Any]] = {}
    level = {Path(exe).name: "", **dict.fromkeys(table.get("hidden", []), "")}
    while level:
        with ThreadPoolExecutor(4) as pool:
            texts = dict(zip(level, pool.map(page_text, level), strict=True))
        level = {
            sub: line
            for name, text in texts.items()
            for sub, line in add_command(out, name, level[name], text).items()
        }
    return out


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

    details: tuple[str, ...]
    command: str
    values: dict[str, str]
    destructive: bool


def variants(entry: dict[str, Any]) -> Iterator[Variant]:
    """The base, the base with each part, and with each two parts of a `together` group."""
    # shortcut: parts go after the base, upgrade when a CLI needs an option before its arguments
    parts = {part["detail"]: part for part in entry.get("parts") or []}
    pairs = {
        pair
        for group in entry.get("together") or []
        for pair in combinations([d for d in parts if d in group], 2)
    }
    # Every part, not `parts`: a label used twice must show up twice for the duplicate check.
    for details in [(), *((p["detail"],) for p in entry.get("parts") or []), *sorted(pairs)]:
        command = " ".join([entry["base"], *(parts[d]["add"] for d in details)])
        used = nl2sh.VAR_REF.findall(command)
        yield Variant(
            details,
            command,
            {name: str(value) for name, value in entry["values"].items() if name in used},
            any(x.get("destructive", False) for x in (entry, *(parts[d] for d in details))),
        )


def shape_errors(table: dict[str, Any], vocabulary: dict[str, dict[str, str]]) -> list[str]:
    """Missing or misspelt fields, words outside the vocabulary, and values that don't add up."""
    if missing := {"tool", "version", "entries", "left_out"} - table.keys():
        return [f"the table has no {', '.join(sorted(missing))}"]
    errors: list[str] = []
    needed, optional = {"action", "object", "base", "values"}, {"parts", "together", "destructive"}
    for number, entry in enumerate(table["entries"], 1):
        where = f"entry {number} ({entry.get('base', '?')})"
        before = len(errors)
        for part in entry.get("parts") or []:
            if not {"detail", "add"} <= part.keys() <= {"detail", "add", "destructive"}:
                errors.append(f"{where}: a part has detail, add and maybe destructive: {part}")
        if not needed <= entry.keys() <= needed | optional:
            wrong = sorted((needed - entry.keys()) | (entry.keys() - needed - optional))
            errors.append(f"{where}: missing or unknown fields: {', '.join(wrong)}")
        if len(errors) > before:
            continue
        for field in ("action", "object"):
            if entry[field] not in vocabulary[f"{field}s"]:
                errors.append(f"{where}: {field} {entry[field]!r} is not in vocabulary.yaml")
        parts = entry.get("parts") or []
        named = {d for group in entry.get("together") or [] for d in group}
        if unknown := named - {part["detail"] for part in parts}:
            errors.append(f"{where}: together names no part: {', '.join(sorted(unknown))}")
        used: set[str] = set()
        unset: set[str] = set()
        for text in (entry["base"], *(part["add"] for part in parts)):
            used |= set(nl2sh.VAR_REF.findall(text))
            # a token may come from the environment, by the same rule as for templates
            unset |= set(nl2sh.unset_values(text, entry["values"].keys() | nl2sh.ENV_NAMES))
            if nl2sh.split_first_command(text) != text or "\n" in text:
                errors.append(f"{where}: more than one command: {text}")
        if odd := ", ".join(sorted(unset | (entry["values"].keys() - used))):
            errors.append(f"{where}: used without a value, or a value never used: {odd}")
        for name, default in entry["values"].items():
            if nl2sh.reserved_name(name):
                errors.append(f"{where}: {name} is a name the shell or a CLI already uses")
            if nl2sh.made_up_default({"name": name, "default": default}):
                errors.append(
                    f"{where}: {name}={default} is a made-up default, use <a-placeholder>"
                )
    return errors


def duplicate_errors(table: dict[str, Any]) -> list[str]:
    """Two commands that the same (tool, action, object, details) would look up."""
    keys = Counter(
        (e["action"], e["object"], tuple(sorted(v.details)))
        for e in table["entries"]
        for v in variants(e)
    )
    return [
        f"{n} commands share the key ({table['tool']}, {action}, {thing}, {list(details)})"
        for (action, thing, details), n in keys.items()
        if n > 1
    ]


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


def unknown_word(command: str, tree: dict[str, Any]) -> str | None:
    """The first subcommand or flag of a command that the CLI's help doesn't list, or None."""
    words = shlex.split(command)
    path, rest = words[0], words[1:]
    if path not in tree:
        return f"{path} is not this CLI"
    while rest and f"{path} {rest[0]}" in tree:
        path = f"{path} {rest.pop(0)}"
    flags = {name: flag for flag in tree[path]["flags"] for name in flag["names"]}
    group = path not in leaves(tree)
    while rest:
        word = rest.pop(0)
        if word == "--":
            break
        if not word.startswith("-") or word == "-":
            if group:
                return f"{path} has no command {word}"
            continue
        name, equals, _ = word.partition("=")
        flag, attached = flags.get(name), bool(equals)
        if not flag and not word.startswith("--"):  # -sSL or -n5
            for i, letter in enumerate(word[1:], 2):
                flag = flags.get(f"-{letter}")
                if not flag or flag["value"]:
                    attached = i < len(word)
                    break
        if not flag:
            return f"{path} has no flag {name}"
        if flag["value"] and "[=" not in flag["value"] and not attached:
            if not rest:
                return f"{path} {name} needs a value"
            rest.pop(0)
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


def parse_error(v: Variant, exe: str, val: nl2sh.Validators) -> str | None:
    """What the real CLI's parser says is wrong with a command, or None. Nothing is executed."""
    values = {k: nl2sh.dummy_for(d) for k, d in v.values.items()}
    names = [{"name": k} for k in values]
    parser, status, error = val.run(
        {"values": values, "_vars": names, "_body": v.command}, Path(exe).parent
    )
    if parser == "bash" and status == "ok":  # nl2sh.py has no parser for this CLI: ask its --help
        words = val.split(v.command, values) or []
        try:
            code, out = val._help(exe, [*words[1:], "--help"])
        except subprocess.TimeoutExpired:
            return "--help timed out"
        return out.strip()[:200] or f"exit {code}" if code else None
    return None if status == "ok" else error or status


def parser_errors(table: dict[str, Any], exe: str, val: nl2sh.Validators) -> list[str]:
    """The commands the CLI's own parser rejects."""
    # Some parsers open the file an option names (curl -d @FILE); <file> is an empty one.
    (val.tmp / nl2sh.dummy_for("<file>")).touch()
    every = [v for e in table["entries"] for v in variants(e)]
    bogus = every[0]._replace(command=f"{every[0].command} --dex-no-such-flag")
    if not parse_error(bogus, exe, val):
        return ["the CLI's parser accepts a made-up flag, so its passes would mean nothing"]
    with ThreadPoolExecutor(4) as pool:
        results = pool.map(lambda v: parse_error(v, exe, val), every)
        return [f"{v.command}: {e}" for v, e in zip(every, results, strict=True) if e]


def not_rebuilt(table: dict[str, Any], templates: list[dict[str, Any]]) -> list[str]:
    """The training templates whose words, in any order, and default values no variant gives."""
    built = [
        (sorted(shlex.split(v.command)), v.values) for e in table["entries"] for v in variants(e)
    ]
    return [
        t["id"]
        for t in templates
        if (
            sorted(shlex.split(t["body"])),
            {x["name"]: str(x["default"]) for x in t.get("vars") or []},
        )
        not in built
    ]


def load(path: Path) -> dict[str, Any]:
    """One YAML file."""
    data: dict[str, Any] = yaml.safe_load(path.read_text())
    return data


def read(tool: str) -> int:
    """Save the CLI's help as data, and say what couldn't be read."""
    val = nl2sh.Validators(None, True)
    exe, version = locate(tool, load(nl2sh.TOOLS / f"{tool}.yaml"), val)
    table = COMMANDS / f"{tool}.yaml"
    tree = read_cli(exe, val, load(table) if table.exists() else {})
    path = help_file(tool)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": version, "commands": tree}, indent=1))
    unparsed = [f"{name}: {line}" for name, c in tree.items() for line in c["unparsed"]]
    print(f"{tool} {version}: {len(leaves(tree))} commands, {len(unparsed)} unparsed -> {path}")
    print("".join(f"  unparsed: {line}\n" for line in unparsed), end="")
    if not any(c["flags"] for c in tree.values()):
        print(f"{tool}: no flag found; the reader doesn't know this help style", file=sys.stderr)
        return 1
    return 0


def check(tool: str) -> int:
    """Check one table; print its coverage and every problem."""
    table = load(COMMANDS / f"{tool}.yaml")
    errors = shape_errors(table, load(VOCABULARY))
    if not errors:
        cfg, val = load(nl2sh.TOOLS / f"{tool}.yaml"), nl2sh.Validators(None, True)
        exe, version = locate(tool, cfg, val)
        if not help_file(tool).exists():
            sys.exit(f"{help_file(tool)} is missing; run: python onboard.py read {tool}")
        saved = json.loads(help_file(tool).read_text())
        for source, other in (("the CLI", version), ("the saved help", saved["version"])):
            if str(table["version"]) != other:
                errors.append(f"the table is for {table['version']}, but {source} is {other}")
        tree = saved["commands"]
        every = [v for e in table["entries"] for v in variants(e)]
        # each unknown word once, with the first command that has it
        found = {e: v.command for v in reversed(every) if (e := unknown_word(v.command, tree))}
        unknown = [f"{e}: {command}" for e, command in found.items()]
        unmarked, unflagged = destructive_marks(table)
        uncovered, lines = coverage(table, tree)
        errors += duplicate_errors(table) + unknown + unmarked + uncovered
        # A missing value could swallow the --help that keeps a command from running.
        errors += [] if unknown else parser_errors(table, exe, val)
        lost = not_rebuilt(table, cfg["templates"])
        print(f"{tool} {version}: {len(table['entries'])} entries, {len(every)} commands checked")
        print("\n".join(lines))
        print(f"  unparsed help lines: {sum(len(c['unparsed']) for c in tree.values())}")
        print(f"  marked destructive, not flagged by dex.safety: {', '.join(unflagged) or 'none'}")
        rebuilt = len(cfg["templates"]) - len(lost)
        print(f"  templates rebuilt: {rebuilt} of {len(cfg['templates'])}", end="")
        print(f"; not: {', '.join(lost)}" if lost else "")
    for error in errors:
        print(f"{tool}: {error}", file=sys.stderr)
    print(f"{tool}: {f'{len(errors)} problem(s)' if errors else 'ok'}")
    return 1 if errors else 0


def main() -> int:
    """Run `read` or `check` for one tool."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("step", choices=("read", "check"))
    parser.add_argument("tool")
    args = parser.parse_args()
    return {"read": read, "check": check}[args.step](args.tool)


if __name__ == "__main__":
    sys.exit(main())
