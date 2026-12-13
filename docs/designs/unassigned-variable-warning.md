# Warn when a command expands a variable nobody set

Status: draft, reviewed (see `review_log.md`, findings UV1–UV11). Needs the maintainer's approval before any code.
It builds on `dex.parse.references` and `dex.parse.unset_references` from the training checks pull request (#87,
WI-1), which must land first. Nothing here changes dex's code yet.

## Problem

Every values-first answer sets its variables up front: `PG_URI='postgresql://...' DUMP_FILE=db.dump && pg_restore
-d "$PG_URI" ...`. Sometimes the model drops a value from the head but keeps its reference in the body, or invents a
name. The shell then expands the name to an empty string, and the command runs against a default the user never
chose. In the 0.2.0 release predictions (x86, `pypi-predictions-0.2.0.jsonl`, sha256 `ae870e26…c3b6`):

- Seen 186, "replace tables from a dump": `DUMP_FILE=db.dump && pg_restore -d "$PG_URI" --clean --if-exists
  --no-owner "$DUMP_FILE"`. With `$PG_URI` empty, `pg_restore -d ""` connects to the default local database and
  drops and recreates its tables. The reference sets `PG_URI` first.
- Seen 49: `curl ... "username=$AIRFLOW_USER_NAME&password=$AIRFLOW_PASSWORD"`. `AIRFLOW_USER_NAME` is a name no
  template uses, so the request goes out with an empty user name.

The user can't see this in the printed line: `"$PG_URI"` looks like any other reference. WI-1 adds the same check to
training (lint and `check-predictions`) and to the release gates, so the next model ships with fewer such rows. This
note is about telling the user at run time when one still gets through.

## What the user sees

When the printed command expands a `$NAME` that the line doesn't set and that isn't exported in dex's environment,
dex prints the command unchanged and says so in the hint it already prints for placeholders, so the user gets one
"before you run it" line, not two:

```text
dex: set $PG_URI before you run it; it isn't set in the command or exported
dex: fill in <dump-file> and set $PG_URI before you run it; $PG_URI isn't set in the command or exported
```

The first form is for a line with no `<placeholders>`, the second for a line with both. Today's placeholder-only
line (`dex: fill in <x> before you run it`) is unchanged. With more names: `set $AIRFLOW_USER_NAME and
$AIRFLOW_PASSWORD`, names in the order they appear, each once, three or more joined with commas and "and".

- The command on stdout is unchanged.
- The line sits where the placeholder hint sits today: after the command is printed and after the install hints
  (`cli.run`, the `_PLACEHOLDER` lines at the end). `-q` suppresses it, as it does every hint.
- It is model-independent, so it also runs when `DEX_MODEL` points at another model.
- "Set", not "fill in": the name may be a credential the user should export, not a value to type into the line.
- **Exit code: see the decision below.** The note recommends 0.

### Exit code (UT3, for the maintainer)

`--help` documents 3 as "the command looks destructive". `unknown-template-warning.md` keeps 0 for its warning and
`known-flags.md` proposes 3 for its, and review finding UT3 asks the maintainer to settle one convention. This note
needs the same answer. The options:

1. **Keep 0 (recommended).** An unset name isn't destructive by itself, and most hits in practice are a missing
   credential (`$DATABRICKS_TOKEN` not exported), where 3 would make every such call look destructive to scripts.
   A destructive command with an unset name, like seen 186, already exits 3 through the existing rules
   (`pg_restore --clean` matches the `database restore` rule), so the case that matters most is covered.
2. **Exit 3.** Lets scripts react, but overloads "looks destructive" and changes the meaning of `--help`.
3. **A new code, 4, "check the command before running it"**, shared with the unknown-template and known-flags
   warnings. Cleanest for scripts, but it changes the documented exit codes, and the zsh integration
   (`src/dex/shell/dex.zsh`) puts the command on the prompt only for exit 0 or 3 (lines 34 and 53), so it would
   drop the answer unless the widget changes too.

## How

- **Where.** `src/dex/cli.py`, in the placeholder-hint step at the end of `run()`. It calls
  `parse.unset_references(answer.line, set(os.environ) | parse.SHELL_PARAMS)` and folds the names into the hint.
  The work instructions pointed at `safety.check` (lines 944–979 at `81e5c3c`, next to the `overwrites $VAR`
  check); the review found that a wrapper there shares no code with `check()`, and putting it in `check()` would
  print it as "looks destructive" (alternative 3), so the call stays in `cli.py`.
- **The reader.** `parse.unset_references`, the function the training checks and release gates use (#87). So
  runtime and training share one quoting rule: single quotes and `$'...'` are literal, single quotes inside double
  quotes are not, `\$` is literal, special parameters (`$?`, `$1`, `$@`, ...) are skipped, and `${NAME:-x}`,
  `${NAME:=x}`, `${NAME:?x}` and `${NAME:+x}` (and the forms without `:`) count as handled by the line. A name
  counts as set when the head sets it (read with the training data's head regex, so `<placeholder>` values work),
  a later `NAME=value` or `export NAME=...` sets it, or `for NAME in`, `select NAME` or `read NAME` binds it,
  including after `while`, `until`, `do`, `then`, `if`, `!` and `NAME=value` words (`while IFS= read -r line`;
  the review's UV1, fixed in #87 with tests).
- **The allowlist.** The names exported in `os.environ` (rule 5: env vars are context dex already reads), plus a
  fixed `parse.SHELL_PARAMS` of names the shell sets itself whether or not they are exported: `RANDOM`, `UID`,
  `EUID`, `PPID`, `LINENO`, `SECONDS`, `HOSTNAME`, `OSTYPE`, `EPOCHSECONDS`, `EPOCHREALTIME`, `BASHPID`, `SHLVL`,
  `PWD`, `OLDPWD`, `HOME`, `IFS`, `REPLY`, `BASH_VERSION`, `ZSH_VERSION`. That list describes the shell, not the
  user, so it differs from the `ENV_NAMES` allowlist declined in alternative 4. `ENV_NAMES` in `training/nl2sh.py`
  exists because training checks run without the user's environment; at run time the environment itself answers,
  so a `$DATABRICKS_TOKEN` the user hasn't exported is reported, which is true: the command would send an empty
  token.
- **Side effects.** None: no file is read or written, nothing runs, no network.
- **Rule 7.** `parse` is already imported on the request path before generation (`cli.py` line 277). The check
  adds no import and runs after the model call. Measured on the 356 0.2.0 predictions: about 0.13 ms per line on
  x86. The PR measures it again on a warm request, and `test_request_path_imports_stay_light` must still pass.
- **Tests.** Set in the head, set later in the line, exported, a shell parameter, unset, `${X:-d}`,
  single-quoted, `$'...'`, escaped `\$X`, a `for` loop, `while read`, `-q`, two and three names, with and without
  placeholders, and the destructive warning together with this hint.
- **Proof, before merge.** Replay run 6's predictions through the same call with two environments, each listed in
  the PR so the table can be reproduced: "shell" is `SHELL_PARAMS` plus `PATH`, `USER`, `SHELL`, `TERM`, `LANG`,
  `TMPDIR` and `LOGNAME`; "shell + credentials" adds the 24 `ENV_NAMES`. With "shell + credentials" it must flag
  every S186-type row (an expanded name the head should have set) and give zero hits on every reference answer and
  alternate in train, seen and held-out. On the 0.2.0 predictions and today's data this replay gives:

| Input | Environment | Rows with an unset name |
| --- | --- | ---: |
| 0.2.0 predictions (356) | shell | 5: seen 13, 49, 101, 186; held-out 47 |
| 0.2.0 predictions (356) | shell + credentials | 2: seen 49 (`$AIRFLOW_USER_NAME`), seen 186 (`$PG_URI`) |
| references: train 10,409, seen 228, held-out 128 | shell + credentials | 0 |
| references: train, seen, held-out | shell | 279 (2.7%), 5, 3: all credentials (`$DATABRICKS_TOKEN`, `$DB_PASSWORD`, ...) |
| eval alternates (13) | shell + credentials | 0 |

Seen 13, 101 and held-out 47 are correct answers that read a credential. A user who hasn't exported that
credential gets the hint on about 2.7% of answers (the train rate). The note accepts that: each such hint is true,
since the command would run with an empty value.

## Product rules touched

- 1: untouched. Nothing runs and nothing is installed.
- 2: untouched. The warning goes to stderr, outside the command.
- 3: untouched. The command is printed as generated; dex doesn't add the missing assignment (see alternative 2).
- 4: no network.
- 5: reads only the names in dex's own environment, which it already reads for context. It never reads values for
  this check, and never runs a program or a shell to learn what is set.
- 6: warn, don't block. The command still prints. The exit code follows the maintainer's UT3 decision; the note
  recommends 0.
- 7: no new import; the work happens after the model call.
- 8: standard library only.
- 9: prompt, context lines and training format unchanged.
- 10: model output is tokenized as a string by the shared reader, never executed or expanded. The check reports
  names, which can only be identifiers; it never looks up or prints a value.

## Alternatives

1. **Training checks only (WI-1, no runtime line).** Fewer such rows reach users, but the 0.2.0 model already ships,
   a dex-cli update reaches users without a new model, and no gate gets a model to zero. Not enough by itself; WI-1
   lands either way.
2. **Insert the missing assignment** (`PG_URI=<pg-uri> && ...`). The user would see a placeholder where a value is
   missing, which is clearer than a warning. But it changes the command the model wrote, against rule 3's "printed
   as generated" and rule 10's spirit, and it would also rewrite correct lines that read an exported credential.
   Declined.
3. **A separate stderr line** (`dex: $PG_URI is used but never set; fill it in before you run it`, the first
   draft). Declined after review (UV3, UV11): it nearly repeats the placeholder hint, "fill in" is the wrong advice
   for a credential, and "never set" is false for a variable set but not exported.
4. **Fold it into `check()` as a rule hit.** Shortest code, but every hit then prints as "looks destructive" and
   exits 3. A missing token isn't destructive, so the message would be wrong. Declined.
5. **Allowlist instead of the environment** (ship `ENV_NAMES` and never warn on those). Stable across machines,
   but it hides a real missing credential and needs a list kept in step with the templates. Declined.
6. **Ask the shell** (`zsh -c 'print ${+NAME}'`) to see unexported shell variables too. Breaks rule 5 (never run a
   program to learn something) and costs a process start. Declined.

This wins because it reuses the reader the training gates already test on every row, reports something true about
the command the user is about to run in a line the user already reads, and changes neither the command nor the
meaning of exit 3.

## Known limits

- **Unexported shell variables.** dex sees only exported variables. A user who set `PG_URI=...` in their shell
  without `export` gets a false hint, though the command would work in that shell. The zsh function and widget run
  dex as a child process (`$(command dex ...)`), so they have the same limit. Both show dex's stderr: the function
  leaves it on the terminal, the widget shows it under the prompt with `zle -M`.
- **Names set elsewhere in the line.** `source .env && psql "$PG_URI"` or `eval "$(...)"` set names the reader
  can't see, so they get a false warning. No template does this today.
- **Quotes nested inside `$(...)` or backticks** aren't tracked (the shared reader's documented shortcut), so a
  reference near such quotes may be read with the wrong quoting. That can give a false hint or miss a name:
  `echo "$(printf '%s' "it's") $X"` misses `$X`.
- **A placeholder value set after the head** (`cd /tmp && TOKEN=<token> && curl "$TOKEN"`) isn't seen as set,
  because the tokenizer splits `<token>`; the hint then names both `<token>` and `$TOKEN`. Training swaps
  placeholders for dummy values before its check, so the gates don't see this. No template has this shape today.
- **An exported but empty variable** counts as set.
- Values are never checked: a wrong but set name, or a set name with a wrong value, isn't caught.

## Code it touches

- `src/dex/parse.py`: `SHELL_PARAMS`.
- `src/dex/cli.py`: the placeholder hint at the end of `run()` gains the unset names, behind its `if not quiet`;
  plus the exit code if the maintainer picks 3 or 4 (and `dex.zsh` for 4).
- `tests/test_parse.py`, `tests/test_cli.py`: the cases above.
- `training/nl2sh.py`: no change; the replay uses the existing predictions files and a short script in the PR.
- `README.md`: one line on the new warning.
