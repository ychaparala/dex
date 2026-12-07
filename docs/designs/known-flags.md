# Known flags: catch flags the CLI doesn't have

Status: draft. Not yet through the design review in `AGENTS.md`, and needs the maintainer's approval before any code.
Nothing here changes dex's code, the prompt or the training data yet.

## Problem

The model sometimes writes a flag the CLI doesn't have. In run 3a's report:

- `airflow connections delete "$CONN_ID" -c "$CONN_TYPE"`: no `-c` in either pinned Airflow snapshot.
- `flink stop --job-id`: Flink takes the job ID as a positional argument.
- `dbt commit --full-refresh --switch`: dbt has no `commit` command.

The user can't tell such a line from a good one until they run it, and some of these lines change scope rather than
fail.

## What the user sees

When a printed command uses a subcommand or flag that dex's shipped table says the tool doesn't have, dex prints
the command unchanged and adds one line on stderr:

```
dex: airflow connections delete has no -c option in airflow 2.10 or 3.4; check the command before running it
```

The exit code is 3, as for other warnings. Commands for tools without a table get no new warning.

## Product rules touched

- Rule 2 (the command does only what was asked): untouched. The warning goes to stderr, outside the command.
- Rule 5 (context is read, never run): dex reads a table that ships with it. It never runs a CLI to learn its flags.
- Rule 6 (warn, don't block): the command is still printed.
- Rule 7 (fast startup): the table is loaded only when the command's first word is a tool it covers, and is kept
  small: subcommand paths and flag names only.
- Rule 8 (minimal dependencies): standard library only.
- Rule 10 (model output is untrusted): the check parses the line with the same `shlex` path `parse.py` uses.

## Design

1. `nl2sh.py flags` reduces each pinned snapshot to `src/dex/flags.json`: for each tool, a map from subcommand path
   to the union of its flags across pinned versions, plus the versions covered. Today that covers airflow, argo,
   astro, confluent, databricks, dbt, rpk and part of snow, from 552 KB of snapshot files. Databricks holds most
   of it, so the table stores each flag once and uses indexes.
2. After parsing, dex walks each invocation in the line: the binary, then words up to the first option, matched
   against the table's longest subcommand path. A `--long` or `-x` option missing from that path's set, or a
   subcommand path the table doesn't know, adds the warning. Values, quoted text, pipes into other tools and
   `--opt=value` forms are handled as `parse.py` already splits them.
3. A test renders every training template and requires no warning on any reference command, so the table can't
   flag dex's own training answers.
4. Later, extend the table to tools without a pinned parser by generating it offline. For example, AWS from
   botocore's service models (Apache-2.0) and kubectl and helm from their `--help`.

## Alternatives

1. **Grammar-constrained decoding.** Build a llama.cpp grammar from the table, so the model can't emit an unknown
   flag at all. That's stronger, but:
   - A grammar has to describe whole shell lines with free values, pipes and quoting, which is large and fragile.
   - llama.cpp checks the grammar on every token, which costs decode time that hasn't been measured on the
     Jetson or Apple Silicon.
   - A wrong grammar silently forces a different, possibly worse command.
2. **Regenerate on an unknown flag.** Ban the flag's tokens and generate again. It fixes some lines without the
   user's help, but doubles latency on exactly those requests and can still land on another wrong flag.
3. **Post-generation warning (proposed).** No decode cost, no change to the command, honest about what dex knows,
   and it measures how often unknown flags happen. If the rate is high, alternative 2 can follow, built on the same
   table.

## Gate

- No warning on any training, seen-eval or held-out reference command.
- On run 3a's held-out predictions, report how many lines it flags and how many of those are wrong. The warning
  ships only if flagged lines are wrong far more often than unflagged ones.
- The startup test (rule 7) still passes, and a warm request for a covered tool takes under 2 ms more.

## Not yet measured

The table's size after reduction, and the warning's hit rate on real predictions.
