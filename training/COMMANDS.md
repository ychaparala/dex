# Command tables

A command table lists everything a CLI can do: each command, what it is for, and each argument and flag that a request
can set. `onboard.py` generates it from the CLI's own parser and help. Nobody writes or reviews the options one by one,
and no code here calls an AI service.

```sh
python onboard.py read rpk       # the CLI's help and parser, as data -> $NL2SH_CACHE/help/rpk.json
python onboard.py generate rpk   # the table -> $NL2SH_CACHE/tables/rpk.json, and what a person should look at
python onboard.py check rpk      # the lines the table gives, against the help, dex.safety and the CLI's own parser
python onboard.py list rpk       # the table for a reader: no flags, no command lines
```

## One record for every argument

Every positional argument, flag with a value and switch is the same record (`rpk topic consume`, two of them):

```json
"TOPIC": {"kind": "positional", "write": "{}", "order": 1, "type": null, "needed": true, "repeats": true},
"NUM": {"kind": "value", "write": "--num {}", "type": "int", "needed": null, "repeats": false,
        "help": "Quit after consuming this number of records (0 is unbounded)"}
```

| Field | Meaning |
|---|---|
| `kind` | `positional`, `value` (a flag with a value) or `switch` (a flag without one) |
| `write` | how it is written; `{}` is where the value goes |
| `type` | `text`, `int`, `float`, `duration`, `bool`, `path`, or the CLI's own word for it |
| `choices` | the values it takes, when they are listed |
| `needed`, `repeats` | `true`, `false`, or `null` when no source says |
| `order` | the place of a positional |
| `help`, `default` | the CLI's own words |
| `destructive`, `early` | see below |

`null` means unknown. The table never turns a guess into a fact, and `generate`, `check` and `list` count what is
unknown. **Brackets are not evidence that an argument is optional**: rpk and helm put them around arguments they need.
They count only in argparse's usage line, which lists every flag.

- The key of an entry is the CLI's own command path. `options` holds the flags that every command takes; a command that
  gives one of them another meaning has its own record. `early` ones go before the command word
  (`docker --context x ps`).
- A value's name is in capitals and says what it is: a flag's long name (`NUM`, not `INT`), or the word in the usage
  line. `TOPICS` becomes `TOPIC` if another command calls it that. A name the shell uses, or that is taken, gets
  `_VALUE`. A switch is in lower case. A flag that works with and without a value gives one of each.
- `apart` lists what doesn't go together: `x` and `no-x`, and what the usage line or a flag's help says.
- A command with subcommands has an entry only when it has a flag of its own.

## Where the facts come from

1. **The CLI's parser object**, for Click and argparse CLIs that `PARSERS` in `nl2sh.py` can load: commands, types,
   choices, needed and repeats. It is built in the isolated process the offline parsers use, and no command runs.
2. **The help**, for everything else: the usage line, the flag's value syntax, then explicit words such as
   "(repeatable)" or "[required]".
3. **The corrections**, which win.

Where the parser and the help disagree, the parser counts and `generate` prints the difference.

`generate` and `check` fail when a page shows signs of subcommands that weren't read, or when a help page failed.

## From a request to a line

`build_line(table, command, values, switches)` returns the final line. Whatever reads the request only has to name the
command, the values and the switches. "show 10 records from orders and payments as group etl" is:

```python
build_line(
    table, "rpk topic consume", {"TOPIC": ["orders", "payments"], "NUM": "10", "GROUP": "etl"}
).text
```

```sh
TOPIC=orders TOPIC_2=payments GROUP=etl NUM=10 && rpk topic consume "$TOPIC" "$TOPIC_2" --group "$GROUP" --num "$NUM"
```

It sets the order, the quoting (dex's own `render.py`) and one variable for each repeated value. A needed value that is
missing, or a positional before one that is given, becomes a `<placeholder>`. A name the command doesn't have, a value
outside the choices or of the wrong type, two values where one is known to fit, and parts kept `apart` raise a
`ValueError` that says so. When `needed` is unknown and no value is given, the line leaves it out without a word, so
settle those that matter in the corrections. `check` builds its lines with the same function.

## Corrections

`commands/<tool>.yaml` holds what the CLI can't say, and only that. A tool that needs none has no file. Every field is
optional:

```yaml
help: all                    # words after --help that show all flags (curl)
left_out:
  rpk oxla: not released yet # a command or a group, and why
options:                     # a record, on every command that has it
  empty: {destructive: true}
commands:
  rpk topic consume:
    purpose: ...             # when two commands sound alike
    destructive: false
    apart: [[GROUP, OFFSET]]
    options:                 # of this command: help, destructive, needed, repeats
      TOPIC: {repeats: true}
  rpk topic list:
    arguments:               # one the CLI takes but doesn't show: its place and help, and needed and repeats
      TOPIC: {order: 1, help: Topics to list, repeats: true, needed: false}
```

`generate` fails on a correction that names something the CLI no longer has.

## What is destructive

`generate` marks a command or part when dex.safety flags it, or when its name or description has a word such as delete,
remove, purge, reset, trim, drop or overwrite. When only the description says so, it also prints it. A description that
only mentions deleted things or says "not", weaker words (force, replace, move, failover, writing a file), and warnings
in the command's longer help (irreversible, overwrite, data loss) are printed and **not** marked. `destructive: true`
or `false` in the corrections settles one. A destructive command covers its parts. What dex.safety flags, and any
`delete` or `reset`, can't be unmarked.

## What the check establishes

- The command alone, with each part (twice if it repeats), and with each two of its own parts not kept `apart`: every
  command, flag and value agrees with the help, and what dex.safety flags is marked. The options that every command
  takes are tried on one command only, and not together with a command's own.
- For a CLI in `OFFLINE_PARSERS` (`nl2sh.py`), the CLI's own parser, which doesn't run them, also takes the command
  alone, with each part, and with all its compatible parts at once. Pairs don't go there: dbt needs four seconds for
  each command.
- "Made-up value refused" is printed when the parser's message names the value the check invented. Any other refusal,
  timeout or skipped line is an error.
- A CLI without such a parser is compared with its help only. No generated command is ever passed to it.

## What a person still has to know

- What is unknown: for a CLI read from its help only, that is most `needed` fields and the `repeats` of positionals.
- Conflicts and needed flags that the help mentions only in running text, or not at all. Several flags without brackets
  in a usage line may be alternatives, so they stay unknown.
- Arguments the usage line doesn't show, and destruction in words the lists above don't have.
- The lines `read` prints as failed or unparsed.

The tables aren't committed. They are the vendors' text under several licences, and the same help and corrections always
give the same bytes, so anyone with the pinned CLI can make them again.
