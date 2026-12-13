# Known flags: name the flag the CLI doesn't have

Status: approved by the maintainer on 2026-12-13, on the condition that it meets its gate, after the design review
(`review_log.md`, findings KF1–KF11). Implemented for 0.3.0 once the prerequisites below were done and the gate held on
the 0.2.0 predictions (see "As built"). Run 6's predictions are measured again in its report.

## Problem

The model sometimes writes a flag or subcommand the CLI doesn't have. Since 0.2.0, dex already prints
`dex wasn't trained on this exact command; check it before you run it` when the body isn't a shipped template body
(`unknown-template-warning.md`, `cli.py` lines 285–289). Every line this table could flag for the shipped model is
off-template, so that warning already fires on it. What the user doesn't get is *which* part is wrong.

Examples from run 3a's report, and whether a table from today's snapshots would name the problem:

- `airflow connections delete "$CONN_ID" -c "$CONN_TYPE"`: no `-c` in either pinned Airflow snapshot. Named. The
  report notes that Airflow would reject this line rather than change what it deletes.
- `flink stop --job-id`: Flink takes the job ID as a positional argument. Not named: flink has no versioned
  snapshot.
- `dbt commit --full-refresh --switch`: dbt has no `commit` command. Named as "no such subcommand", but the real
  fault is the tool (the reference is `snow git fetch`), so the message points at the wrong fix.

## What the user sees

When the body is off-template **and** the table names a bad subcommand or flag, the specific line replaces the
generic one, so the user still gets one line:

```text
dex: dex's airflow 2.10.5/3.4.0 table has no -c for connections delete; check it before you run it
dex: dex's dbt 1.9.11/1.12.7 table has no subcommand commit; check it before you run it
dex: dex's airflow 2.10.5/3.4.0 table has no -c or --kind for connections delete; check it before you run it
```

- The versions come from the table, so the line says what dex checked against, not what the user has installed.
- The exit code is unchanged: 0, or 3 when the destructive check also fires (KF1, the same convention as UT3).
- `-q` suppresses it. When the body is on-template, nothing is printed, whatever the table says.
- With `DEX_MODEL` set, the generic line is skipped (its list describes the shipped model), but this line still
  runs, because the table describes the tools, not the model.

## Product rules touched

- 2: untouched. The line goes to stderr, outside the command.
- 5: dex reads a table that ships with it. It never runs a CLI to learn its flags.
- 6: warn, don't block. The command still prints, and exit 3 keeps its meaning.
- 7: the module is imported lazily after `parse`, as `templates.py` is, never next to `install, parse, safety`
  (line 277), and it loads only the table files for the tools the line invokes (KF7). The PR measures a warm
  request.
- 8: standard library only.
- 9: prompt and training format unchanged.
- 10: the check splits the line as a string with `parse.py`'s tokenizer and never runs it.

## Design

1. **Prerequisites (why this is 0.4).** Today's snapshots can't pass the gate. The reviewer's simulation on the
   shipped bodies flagged 114 of 361 invocations of covered tools: 62 only for short aliases (`cobra_tree` drops
   `-n`, `-t`, `-g`, `-o`), 32 for `spark-submit` (both spark snapshots are empty) and 20 for `snow` (3.7.1 holds
   only the root). The confluent snapshot is the logged-out tree, without `api-key`, `environment` or `iam`. So:
   make `cobra_tree` record short aliases and re-snapshot, and leave spark, snow and confluent out until their
   snapshots are complete.
2. **The table.** `nl2sh.py flags` reduces each complete pinned snapshot to one file per tool under
   `src/dex/flags/`: subcommand paths, the union of their long and short flags across pinned versions, the
   children of each path, and the versions covered. In the simulation the reduced table was about 166 KB (89 KB of
   it databricks), and `json.loads` of the databricks part took about 0.75 ms. A test regenerates the files from
   the snapshots and requires them to match, and the snapshot refresh steps gain a step to rerun it.
3. **The check.** For each invocation in the line (`cat "$FILE" | snow sql ...` checks `snow`), walk words up to
   the first option, matched against the longest known subcommand path. Skip the check when an option comes before
   the subcommand path (`databricks --profile P clusters list`). Flag a leftover word only when the matched path
   has children and the word isn't one of them; otherwise it's a positional. Paths at depth 3 are open, because the
   snapshot stops there. Split `--opt=value` at the first `=`, and skip clusters like `-xvf`.
4. **Runs only off-template.** The table is consulted only when `templates.unknown(body)` is true, so it can't add
   a warning to an answer the generic check passes.

## Gate

- No hit on any training, seen-eval or held-out reference command. The check isn't consulted on-template, but a
  test runs it on every reference to keep the table honest.
- On run 6's predictions, report how many off-template lines it names a bad flag or subcommand for, and how many of
  those are wrong, next to the generic warning's precision (94% in Stage 0). Ship if its precision on the lines it
  names is at least the generic warning's.
- The startup test (rule 7) still passes, and a warm request for a covered tool takes under 2 ms more.

## Alternatives

1. **The shipped unknown-template warning alone.** Covers every template with one file and no per-tool tables, and
   already fires on every line this table could name for the shipped model. It can't say what is wrong. This is
   the strongest alternative, and it's what 0.3.0 ships if this note waits for 0.4.
2. **Grammar-constrained decoding** from the table. Stronger, but a grammar for whole shell lines with free values
   is large and fragile, costs decode time not measured on the Jetson or Apple Silicon, and can silently force a
   worse command. Stage 0's template grammar is being re-measured separately (WI-10).
3. **Regenerate on an unknown flag.** Fixes some lines without the user, but doubles latency on exactly those
   requests and can land on another wrong flag.
4. **A standalone warning with exit 3** (the first draft). Declined: exit 3 means "looks destructive" in `--help`,
   and a second line beside the generic one would repeat it.

## Known limits

- The union across pinned versions can call a flag missing for a user on an older or newer version, or pass a flag
  their version lacks. The message names the versions checked.
- Tools without a complete snapshot get only the generic warning.
- A wrong tool (the `dbt commit` case) gets a message about the subcommand, not the tool.
- The tables hold no option arities, so a value that looks like a flag (`--vars '--full-run'`, `--threads -4`) can
  still be named. Words after a bare `--` are positional and never checked.

## As built (0.3.0)

- **Prerequisites.** `cobra_tree` records short aliases (`-n` beside `--namespace`) and keeps a command whose help
  exits nonzero when the usage line names that command (`astro dev run` outside a project), or names it followed by
  arguments (`argo cp my-wf ...`). argo, astro, confluent, databricks and rpk were re-snapshotted: no command or
  flag was lost, except `astro otto`, whose help downloads a binary and fails without network.
- **Tables.** `nl2sh.py flags` writes `src/dex/flags/<binary>.json` for airflow, argo, astro, databricks, dbt and rpk
  (spark, snow and confluent are left out, as above). Flags every path shares, such as cobra's global flags, are
  stored once, so the six files come to 141 KB (databricks 81 KB).
- **Where it runs.** `known_flags.py`, imported after the answer only when the body is off-template, or on every
  answer when `DEX_MODEL` is set.

Gate, measured on the 0.2.0 predictions (seen and held-out, 356 rows) with `known-flags/sim.py`:

| Measure | Result |
| --- | --- |
| Reference answers named (train, seen eval, held-out) | 0 of 11,773 (2,631 invoke a covered tool) |
| Off-template predictions (generic warning) | 74, of them SEMANTIC-wrong 72: precision 0.973 |
| Off-template predictions the table names | 5, all SEMANTIC-wrong: precision 1.000 |
| Recall against SEMANTIC-wrong predictions | 5 of 199 (5 of the 50 that invoke a covered tool) |
| Extra time on a warm request | about 1.7 ms for databricks, 0.5 ms for dbt (table read and check) |

The five lines it names: `airflow tasks states-for-run`, `astro deployment inspect --format`, `airflow jobs list`,
`dbt run --full-run` and `databricks states put`. Recall is low by design: the line only says *which* part is wrong
on lines the generic warning already covers.
