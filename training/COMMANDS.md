# Command tables

A command table lists everything a CLI can do: each command, what it is for, and each argument and flag as a part that
a request can switch on. `onboard.py` generates it from the CLI's own help. Nobody writes or reviews the options one by
one, and no code here calls an AI service.

```sh
python onboard.py read rpk       # the CLI's help, as data -> $NL2SH_CACHE/help/rpk.json
python onboard.py generate rpk   # the table -> $NL2SH_CACHE/tables/rpk.json, and what a person should look at
python onboard.py check rpk      # the table against the help, dex.safety and the CLI's own parser
python onboard.py list rpk       # the table for a reader: no flags, no command lines
```

One entry (`rpk topic add-partitions`, shortened):

```json
"rpk topic add-partitions": {
 "purpose": "Add partitions to existing topics",
 "parts": {
  "TOPICS": {"add": "\"$TOPICS\"", "type": "TOPICS", "repeats": true},
  "force": {"add": "--force", "help": "Force change the partition count in internal topics...", "destructive": true},
  "NUM": {"add": "--num \"$NUM\"", "help": "Number of partitions to add to each topic", "type": "int"}
 }
}
```

- The key is the CLI's own command path. It is unique by construction, needs no vocabulary, and is what the command
  starts with.
- A part in capitals takes a value and is switched on by it. One in lower case takes none and is named after the flag. A
  flag that works both ways gives two parts. A name the shell already uses, or that is taken, gets `_VALUE` after it.
- `repeats`: the part is written once for each value. `needed`: the usage line shows the argument without brackets. Some
  CLIs (rpk) put brackets around arguments they do need, so its absence proves nothing.
- `apart` lists parts that don't go together: `x` and `no-x`, and what a flag's own help line calls incompatible.
- `options` at the top holds the flags that every command takes. A command that gives one of them another meaning has its
  own part of that name. `early` ones go before the command word (`docker --context x ps`).
- `--help` is left out, and `--version` belongs to the CLI itself.
- There are no default values: a part that no request asks for is not in the command.
- A command with subcommands has an entry when it has a flag of its own. `generate` names the others.

## Corrections

`commands/<tool>.yaml` holds what the help can't say, and only that. A tool that needs none has no file. Every field is
optional:

```yaml
help: all                    # words after --help that show all flags (curl)
left_out:
  rpk oxla: not released yet # a command or a group, and why
options:                     # a part, on every command that has it
  empty: {destructive: true}
commands:
  rpk topic consume:
    purpose: ...             # when two commands sound alike
    destructive: false
    apart: [[GROUP, OFFSET]]
    options:                 # a part of this command: help, destructive, repeats
      TOPICS: {repeats: true}
```

`generate` fails on a correction that names a command or part the CLI no longer has.

## What is destructive

`generate` marks a command or part when dex.safety flags it, or when its name or description has a word such as delete,
remove, purge, reset, trim, drop or overwrite. When only the description says so, it also prints it. Weaker words
(force, replace, move, stop, writing a file) are printed and **not** marked. A `destructive: true` or `false` in the
corrections settles one, and it is no longer printed. A destructive command covers its parts. What dex.safety flags, and
any `delete` or `reset`, can't be unmarked.

## What the check establishes

- The command alone, with each part (twice if it repeats), and with each two parts not kept `apart`: every command, flag
  and value agrees with the help, and what dex.safety flags is marked.
- For a CLI in `OFFLINE_PARSERS` (`nl2sh.py`), the CLI's own parser, which doesn't run them, also takes the command
  alone, with each part, and with all its compatible parts at once. Pairs don't go there: dbt needs four seconds for
  each command, and these parsers read one flag at a time, so the line with all parts shows what the pairs would.
- "Not settled" means that the parser knows the option but not the made-up value the check gave it.
- A CLI without such a parser is compared with its help only. No generated command is ever passed to it.

## What a person still has to know

- Conflicts and required flags that the help mentions only in running text, or not at all.
- Arguments the usage line doesn't show (`rpk topic list` takes topics), and that a flag repeats when nothing says so.
- What a value may be, beyond the type and description in the help.
- Destruction in words the lists above don't have.
- The lines `read` prints as failed or unparsed.

The tables aren't committed. They are the vendors' text under several licences, 35 to 130 KB for each CLI so far, and
the same help and corrections always give the same bytes, so anyone with the pinned CLI can make them again.
