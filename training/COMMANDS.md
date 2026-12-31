# Command tables

A command table lists everything a CLI can do: each command, what it is for, and each argument and flag that a request
can set. `onboard.py` generates it from the CLI's own parser and help. Nobody writes or reviews the options one by one,
and no code here calls an AI service.

```sh
python onboard.py read rpk       # the CLI's help and parser, as data -> $NL2SH_CACHE/help/rpk.json
python onboard.py generate rpk   # the table -> $NL2SH_CACHE/tables/rpk.json, and what a person should look at
python onboard.py check rpk      # the table against what the CLI says of itself, and dex.safety
python onboard.py list rpk       # the table for a reader: no flags, no command lines
```

## One record for every argument

Every positional argument, flag with a value and switch is the same record (`rpk topic consume`, two of them):

```json
"TOPIC": {"kind": "positional", "write": "{}", "order": 1, "type": "text", "assumed": true, "needed": true, "repeats": true},
"NUM": {"kind": "value", "write": "--num {}", "type": "int", "needed": null, "repeats": false,
        "help": "Quit after consuming this number of records (0 is unbounded)"}
```

| Field | Meaning |
|---|---|
| `kind` | `positional`, `value` (a flag with a value) or `switch` (a flag without one) |
| `write` | how it is written; `{}` is where the value goes |
| `type` | always one of `text`, `int`, `float`, `bool` (a switch), `choice`, `duration`, `datetime`, `path`, `url`, `key=value` |
| `assumed` | `true` when no source gives the type; it is `text` then and takes any value |
| `choices` | the values it takes, when they are listed |
| `needed`, `repeats` | `true`, `false`, or `null` when no source says |
| `order` | the place of a positional |
| `help`, `default` | the CLI's own words |
| `destructive`, `early` | see below |
| `raw`, `together` | it may start with a dash; its values follow one another after one flag or `--` |

`null` means unknown. The table never turns a guess into a fact, and `generate`, `check` and `list` count what is
unknown or assumed. The name of an argument is not evidence of its type. **Brackets are not evidence that an argument is optional**: rpk and helm put them around arguments they need.
They count only in argparse's usage line, which lists every flag.

- The key of an entry is the CLI's own command path. `options` holds the flags that every command takes; a command that
  gives one of them another meaning has its own record. `early` ones go before the command word
  (`docker --context x ps`), and a group's own flags after the group: `early: 2` in `docker compose --file x up`.
- `flags_first` marks a command whose usage line shows its flags before its arguments. They are written there, because
  `docker run nginx -d` would hand `-d` to the container. So are those of a CLI read from its help whose flags all have one
  dash (terraform): Go's own flag parser stops at the first argument. What another program gets goes last, after `--`.
- `same_as` marks an alias with a page of its own and names the command it stands for (`docker build`).
- A value's name is in capitals and says what it is: a flag's long name (`NUM`, not `INT`), or the word in the usage
  line. `TOPICS` becomes `TOPIC` if another command calls it that. A name the shell uses, or that is taken, gets
  `_VALUE`. A switch is in lower case. A flag that works with and without a value gives one of each.
- A switch that a usage line shows without brackets is `needed`, and `build_line` always writes it
  (`terraform providers schema -json`).
- `apart` lists what doesn't go together: `x` and `no-x`, and what the usage line or a flag's help says.
- A command with subcommands has an entry only when it has a flag of its own.

## Where the facts come from

1. **The CLI's own parser**, asked without running a command. A Click or argparse CLI that `PARSERS` in `nl2sh.py` can
   load gives commands, types, choices, needed and repeats; a type without a name is learned from what its conversion
   returns. A Cobra CLI gives commands, flags, their types and which are needed, through its hidden completion command.
   It says nothing about positionals. For the AWS CLI and gcloud, `read` takes the file that they ship for their own
   completion (`ac.index`, `gcloud_completions.py`) from a folder `completion/<name>` beside the CLI's `bin`. The first
   has types, needs and positionals; the second only which flags take a value, and choices. No line can be tried on either.
2. **The help**, for everything else: the usage line, the flag's value syntax, then explicit words such as
   "(repeatable)" or "[required]". Without a parser, a flag that a page only names, in its usage line or in a sentence
   such as "-state and -backup are legacy options", has the facts of a page that lists it, and a `-plugin-dir` that shows
   no value takes one.
   Four other layouts are first rewritten to the usual one, by how they look and not by the tool's name: a manual page
   (aws, gcloud), columns of options and descriptions (Kafka's scripts), `--[no]flag: text` (bq), and flags that show their
   default (kubectl). A subcommand that only a usage line shows (`git stash push`) gets its flags from that line. What the
   CLI prints on stderr is left out of a page, unless the help is there.
3. **The corrections**, which win.

Where the parser and the help disagree, the parser counts, and `check` prints what the help reader got wrong.

`generate` and `check` fail when a page shows signs of subcommands that weren't read, or when a help page failed.

## From a request to a line

`build_line(table, command, values, switches)` in `src/dex/table.py` returns the final line. Whatever reads the request only has to name the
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
missing, or a positional before one that is given, becomes a `<placeholder>`; not before one that goes after `--`, nor
when a part it is kept `apart` from is given. A name the command doesn't have, a value
outside the choices or of the wrong type, two values where one is known to fit, and parts kept `apart` raise a
`ValueError` that says so. When `needed` is unknown and no value is given, the line leaves it out without a word, so
settle those that matter in the corrections. `check` builds its lines with the same function.

## Corrections

`commands/<tool>.yaml` holds what the CLI can't say, and only that. A tool that needs none has no file. Every field is
optional:

```yaml
binaries: [box.sh, box-x.sh] # programs that make up one tool, when tools/<tool>.yaml doesn't say it
help: "{} help"              # how to ask for a command's help; {} is its path. The default is "{} --help"
list: help -a                # what lists the subcommands, when the main help shows only some (git)
version: version --client    # what prints the version, when --version doesn't (kubectl)
only: [box topic, box acl list] # the commands to read, with those below them, of a very large CLI (aws)
values: [--packages]         # flags that take a value, though the help doesn't show it (spark-submit)
switches: [--password]       # flags that can take a value, but shouldn't: it would stay in the shell's history
short: true                  # write -n rather than --lines, which macOS may not know
flags_first: true            # its parser stops at the first argument, so write its flags before (gsutil)
plain:                       # programs without arguments, whose --help would already act: not read
  box-stop.sh: Stop the box
left_out:
  rpk oxla: not released yet # a command or a group, and why
options:                     # a record, on every command that has it
  empty: {destructive: true}
commands:
  rpk topic consume:
    purpose: ...             # when two commands sound alike
    destructive: false
    apart: [[GROUP, OFFSET]]
    keep: [NUM, GROUP]       # only these options, when its help shows all of its siblings' too; [] drops the entry
    options:                 # of this command: help, type, destructive, needed, repeats, raw, before, omit,
                             # choices, and together: its values follow one flag (--arg NAME VALUE)
      TOPIC: {repeats: true}
      EXCLUDE: {before: INCLUDE} # when the order of two options matters
      NAME: {omit: true}       # an argument that can be left out though others follow it
  rpk topic list:            # a usage line in place of its own; it can add arguments, flags and the value of a flag
    usage: "[TOPIC...] [flags]"
    options: {TOPIC: {help: Topics to list, needed: false}}
  terraform apply:
    takes: {terraform plan: [TARGET]} # options its help only mentions, as another command has them
```

`generate` fails on a correction that names something the CLI no longer has.

## What is destructive

`generate` marks a command or part when dex.safety flags it, or when its name or description has a word such as delete,
remove, purge, reset, trim, drop or overwrite. When only the description says so, it also prints it. A description that
only mentions deleted things or says "not", weaker words (force, replace, move, failover), and warnings in the command's
longer help (irreversible, overwrite, data loss) are printed and **not** marked.

A value that names the file or folder a command writes is marked too, because an existing one is written over without a
question: `mysqldump --result-file`, `sort -o`. `generate` knows it by its description or its name, and prints it. An
output format, a log or history that grows, an input and a place on a server aren't marked, and neither is anything in a
command that has its own switch to overwrite. Copies between places (`aws s3 cp`, `docker cp`) aren't marked: the table
can't tell a download from an upload. Plain copies (`cp a b`) and new archives (`tar -c`) aren't marked either, because a
warning on every one is noise.

`destructive: true` or `false` in the corrections settles one. A destructive command covers its parts. What dex.safety
flags, and any `delete` or `reset`, can't be unmarked.

## What the check establishes

- **What the reader missed.** A table made from the help alone is compared with the CLI's own parser: missing and extra
  commands and flags, and wrong or unknown kinds, types, choices and needs. This is the independent comparison, and it
  is printed as "the reader". These don't fail the check, because the table takes the facts from the parser.
- **What is wrong with the table.** The table is compared with the same parser facts, which finds a stale or damaged
  table and a wrong correction. It is not independent. A difference fails the check.
- **That the parser takes the lines.** The CLI's parser gets each part alone, and for each command all parts that go
  together. "Made-up value refused" is printed when its message names the value the check invented; any other refusal
  or timeout fails the check.
- What dex.safety flags is marked.
- A CLI with neither kind of parser is compared with its manual if it has a `--manual` flag. Otherwise the check never
  says "ok", but that only the CLI's own help was checked.
- Without a parser, a flag that a page lists, or names in its usage line or in a line `read` couldn't parse, has to be in
  the table, and every usage line has to be read in full. This finds what the reader lost. It can't find what the help
  words badly (a switch that takes a value), or options it only refers to ("all options of plan"): read those yourself.

For a Cobra CLI, every probe is `<cli> __completeNoDesc <line> --not-a-flag --`. Cobra parses the flags and complains
about the made-up one, and never runs the command. The same line without `__completeNoDesc` is **not** safe: a flag can
take the made-up one as its value, and some commands (`rpk container start`) accept unknown flags. Subcommands are
listed through `help`, because a command's own completion can call a server.

Docker finds its plugins (compose, buildx) in HOME. A folder `home` beside the CLI's `bin` is copied into the empty HOME
that every CLI runs with. A group's own flags aren't tried before a subcommand, as in `docker compose --file x up`.

The check can't see how many positionals a Cobra CLI needs or their types, what a flag that repeats does with several
values, a needed flag that the CLI only checks when it runs, a flag that its author hid, or what a flag means. The lines
of commands that accept unknown flags aren't tried; the check names them.

## What a person still has to know

- What is unknown: for a CLI read from its help only, that is most `needed` fields and the `repeats` of positionals.
- Conflicts and needed flags that the help mentions only in running text, or not at all. Several flags without brackets
  in a usage line may be alternatives, so they stay unknown.
- Arguments the usage line doesn't show, and destruction in words the lists above don't have.
- The lines `read` prints as failed or unparsed.

The full tables aren't committed. They hold the vendors' text under several licences, and the same help and corrections
always give the same bytes, so anyone with the pinned CLI can make them again. `python ship_tables.py TABLES` writes the
ones dex ships: only the fields `build_line` reads, with no help text, in `src/dex/tables/`. TABLES must hold every tool.
