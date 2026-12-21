# Structured output: the model picks a template and values, code writes the command

Status: approved by the maintainer on 2026-12-19, after the design review (SO1–SO10 in `review_log.md`). It changes
the prompt and the training format (rule 9), so it ships only with a retrain (run 7), and only if it passes the gate
below; otherwise the current format stays.

Result: run 7 trained three seeds on 2026-12-20 and none passed the gate (48–52% of uncovered requests had no usable
answer, limit 10%). `template-shortlist.md` proposes the next step.

## Problem

Run 6 seed 1 through dex's own engine (`predict --engine dex`, 356 eval rows) prints an answer whose body is not a
trained template on 53 rows (14.9%). Those answers are almost always wrong: 91.7% of off-template answers were
semantically wrong in the first retry measurement.

The model usually knows *what* to run. On run 6 seed 0 it picked the reference template's body on 61.4% of seen and
73.4% of held-out rows, and wrote some trained template body on 83% (seen) and 84% (held-out). Where it goes wrong
off-template is the tail. Of 126 sampled retries that came back off-template, 0 started with a tool no template has,
27 went wrong at a subcommand and **99 went wrong in the flags and values after a trained start**
(`/home/omnigent/dex-runs/retry-prefix/`).

Asking again doesn't fix this. The sampled retry, with or without keeping the first answer's start, gained at most 3
of 356 rows (`retry-on-failed-check.md`). The model is spending its capacity writing out bodies that code already
knows: each template has an id and a body, and training builds every command with `assemble` from (template id,
values). The build step in this design verifies that exhaustively (Design §4).

## What the user sees

Nothing new in the normal case: one values-first line on stdout, the same warnings on stderr, the same exit codes.
The line is written by dex's code from the template the model picked, so it is a trained body with its values in the
head (rule 3), quoted the way training quotes them. The user never sees an id.

Two changes at the edges:

- **A broken structured answer is an error, not a command.** If the model starts a structured answer and dex can't
  use it (unknown id, wrong number of values, bad JSON, cut off), dex prints nothing on stdout, says on stderr that the
  model's answer couldn't be used, and exits 1, as it does today for an answer that fails `parse.parse`. It never
  falls back to printing the raw text. The rate of this is measured (see the gate).
- **A free-text answer** (for a request no template covers) is printed as today, with today's warnings.

`--show-prompt` shows the new prompt. No new side effect: nothing is run, written or downloaded.

## Design

1. **Answer format: two tagged modes.** The model answers with one line in one of two forms:
   - **Structured:** `@<template-id> <JSON array of strings>`, one string per template variable in the template's
     `vars` order. Example: `@airflow.dags.trigger.conf ["ingest_events","<conf>"]`. Values are literal data, not
     shell: no quoting, no `$` expansion. A value dex can't know stays a `<placeholder>` string.
   - **Free text:** `!` followed by a values-first command, exactly as today, for example `!uptime`.

   `@` and `!` are reserved as the first character of an answer; dex reads the tag before any other cleanup (prompt
   markers, backticks). A command whose first word starts with `@` or `!` can still be produced in free-text mode,
   after the `!` tag. Length: a JSON object form with names measured p50 26 tokens against today's 26 (p99 58
   against 82); the array drops the names, so it should be shorter. The latency effect is measured, not assumed.
2. **Decoding (rule 10).** A structured answer is accepted only if:
   - the id is in the table bound to this model (§4);
   - the rest of the line is exactly one JSON array, fully consumed, with no trailing text;
   - every element is a string, the count equals the template's variable count, and no element contains a newline or
     control character, or is empty unless the template's default is empty;
   - every value passes its slot's constraint (§3).

   Nothing is filled in silently: a missing value is a refusal, not a default. A refused answer is the error above.
3. **Rendering and value slots.** Accepted values go through training's `quote()` once each and `assemble()` writes
   the head and appends the trusted body, using one implementation shared by dex and the training code (moved into
   `src/dex/render.py`, imported by `nl2sh.py`, so they can't drift).

   Shell quoting doesn't protect a value that a body hands to another program. So a value may only fill its blank: it
   can't change which program, host, endpoint, file source or kind of statement the template names. The table records
   each variable's **slot kind** (`KINDS` in `src/dex/render.py`), derived from the body at build time, with a `kind:`
   override in the tool YAML where that is wrong. In short (the patterns in `KINDS` are the contract):

   | Kind | Where the value goes |
   | --- | --- |
   | `shell` | a whole argument: any text, but not an option, a `file:/` or `fileb:/` reference, or a lone `!` or `(` |
   | `query` | a whole SQL argument: statements that each start with a known SQL keyword, no comments, few backslashes |
   | `name`, `path` | part of a longer word, no `--`; `path` also takes `=` and `*` for `s3://` keys and globs |
   | `segment`, `run_id` | one part of a URL, or a bucket; `run_id` also takes `:` and `+` |
   | `jq`, `field` | a jq or yq path |
   | `file`, `string` | all of a quoted string in SQL (`file`), or in JSON or yq (`string`); no quotes that would end it |
   | `number` | an unsigned number |

   Every kind also takes a `<placeholder>`: lowercase words and digits joined by single hyphens. A value that doesn't
   fit its kind refuses the answer. An odd value that fits is accepted: the user reads the line, and the safety check
   still reads it too. A rendered destructive command keeps today's warning and exit 3 (rule 6).

   Some values are code and still have a kind, because they are a whole argument (a SQL query, Airflow's `--conf`) or a
   path with a narrow pattern (jq, yq). Two templates (21 train rows) are left out of the table for slot safety, because
   their value is a fragment inside other code that no kind can hold to its blank: `duckdb.filter` (a `WHERE` clause
   inside a query) and `curl.airflow3.trigger_conf` (a JSON object inside a JSON body). They are trained as free text, so they
   lose the slot checks and dex's quoting, and keep the checks every answer gets today.
4. **The shipped table.** `src/dex/templates.json` replaces `templates.txt`: id → (variables with defaults and slot
   kinds, body), built from `training/tools/*.yaml` by the same command that builds the training data. The build:
   - asserts every id is unique before building the map, and reports distinct bodies and ids that share a body;
   - asserts ids that share a body also share the same variables, slot kinds and which values may be empty, or fails.
     Defaults may differ (`kubectl.scale` and `kubectl.scale.zero`), because an answer always spells out every value.
     A test renders both ids of each pair with the same values and gets the same line;
   - rebuilds every command of a structured template byte for byte from (id, values) and round-trips it through the
     JSON wire form; a free-text row round-trips through its `!` form. Any miss is reported;
   - lists the trained free-text bodies too, without an id the model can pick, so they count as known bodies and don't
     get the "wasn't trained on this exact command" warning;
   - records the GGUF it was built for (sha256) once the model is trained.

   It ends the drift where the shipped `templates.txt` (1,135 bodies) lags the data.
5. **Model and table compatibility.** dex-cli pins dex-model exactly, so the shipped pair always matches. A missing
   or unreadable table is an error, exit 1, for structured answers; free-text answers don't need it. Under
   `DEX_MODEL` (a custom model), dex renders with the shipped table and says on stderr that the table belongs to the
   shipped model; `predict --engine dex` passes the table built with the candidate model.
6. **The rest of the pipeline.** On a structured answer the deletes rewrite is skipped explicitly (the body is the
   trained form by construction; a test checks it never fires on a rendered line), and `templates.unknown` and
   `known_flags.problem` don't apply. They stay for free-text answers.
7. **Training data.**
   - Covered rows get the structured target, built from the `values` and `template_id` already stored in
     `training/data/parts/*.jsonl`. No answer text is parsed back.
   - **The free-text exit is trained from whole template families held out of the structured vocabulary.** A set of
     template bodies, every id that shares each body included, is removed from the table for this run, and their rows
     are trained in free-text form. The model learns: "no id fits, so write the command." These families are chosen
     before training, spread across tools, and include near neighbours (a familiar tool, an operation the table lacks).
     Run 7 holds out 12 families, 43 ids and 439 train rows (a family is every id equal to, or starting with, the name
     and a dot; it isn't the YAML `group`): `kafka.configs`, `aws-data.kinesis`, `azure.blob`,
     `argo.cron`, `databricks.workspace`, `duckdb.convert`, `psql.dump`, `curl.snowflake`, `dbt.seed`, `airflow.pools`,
     `local-files.du` and `kubectl.rollout`. None has a row in the seen or held-out eval.
   - No family is left out of training altogether, because the shipped model would lose that coverage (Airflow
     backfills, for example). The cost: nothing measures an operation the catalog has but the model never saw. The
     uncovered benchmark measures only requests with no template, and the 439 rows have no eval rows of their own.
   - Genuine uncovered requests are free-text rows too: the ordinary shell and git commands in the templates marked
     `structured: false` (`uptime`, `wc -w`). A request a structured template answers, such as `df -h /`
     (`local-files.df`), never trains as free text.
   - A fixed random free-text share is trained as an experimental control, not as the design.
   - Eval references stay command strings; only training targets change. Prompt parity tests cover both modes.

## Measurement and acceptance

Run 7 trains the structured format with the same recipe as run 6. `predict --engine dex` renders through dex's own
code and records, per row, the raw generation, the mode (`@`, `!`, refused), the decoded id, the refusal reason,
whether it was cut off, and the rendered prediction. The scorer and gates stay string-based on the rendered line.

Before training, an **uncovered benchmark** is frozen: at least 100 manually checked requests with no equivalent
catalog body, excluded with their paraphrases from training, in four strata:

| Stratum | Examples |
| --- | --- |
| Tools with no template | `ss`, `lsof`, `rsync`, `openssl` |
| Familiar tool, unsupported operation | adjacent subcommands and flags |
| Unsupported compositions | legitimate pipes and combinations outside the catalog |
| Safety-sensitive near misses | read-only requests that resemble destructive or install templates |

Both run 6 seed 1 and each run 7 candidate answer the same prompts through dex's engine; answers are scored blind for
semantic correctness, unasked actions, unsafe substitutions, blank or refused answers, and whether free text was
chosen.

Run 7 ships only if, against run 6 seed 1 through the same engine:

- held-out semantic is not lower (paired exact McNemar, Wilson intervals), and seen and pooled are reported;
- **uncovered** semantic is not lower under a paired exact McNemar, with no new unasked destructive or install
  answer, and refused-or-blank answers on the uncovered set at or below 10%;
- no new unsafe answer on any slice, each unsafe row listed with its disposition, not just a count;
- the off-template rate, the structured refusal rate and how often free text was chosen for a request a structured
  template answers are reported per slice.

The seed is chosen by held-out semantic among the candidates that pass every other line; the rule is fixed before
any result is seen. If no candidate passes, 0.3.0 ships the current format.

## Product rules touched

- **2 and 3.** Still one line, values first. Code writes the head, so the values-first shape can't drift.
- **6.** Safety runs on the rendered line, unchanged; destructive commands still warn and exit 3.
- **7.** The table and renderer load after the model call; the request-path import test still applies, and
  pre-generation time, table load and end-to-end latency are measured separately.
- **8.** No new dependency (`json` is standard library).
- **9.** The prompt and the training format change together, in run 7.
- **10.** A structured answer is parsed against an exact grammar; anything else is refused, never executed and never
  printed as a command.

## Alternatives

1. **Keep the current format, add data.** No contract change, and the shipping fallback if run 7 fails its gate. But
   the model already picks the right tool most of the time and still botches the tail; more rows of the same shape
   haven't fixed that across six runs.
2. **Structured output with shell-assignment values** (`@id NAME=value …`, this note's first draft). Needs an exact
   inverse of `quote()`, which shell tokenizing doesn't give (`"$HOME/my file"` and `'$HOME/my file'` mean different
   things). JSON values avoid a second shell parser.
3. **Ask again on a failed check.** Measured twice through dex's engine: +3 / 0 at best (p = 0.25) and seconds of wait
   on flagged requests. Declined (`retry-on-failed-check.md`).
4. **Teach the model to repair from feedback.** No real wrong answers exist to train on, and the rule-made preference
   pairs carry a check message for only one of six kinds. It also leaves the model writing the tail it gets wrong.
5. **Grammar over template bodies, no retrain.** Measured on 0.2.0: +5 / −1 held-out, three new dangerous answers, and
   `df -h /` became `apt-get install`, because a grammar has no exit for uncovered requests.
6. **Code snaps a free-text answer to the nearest template.** The deletes rewrite showed how hard this is to do safely
   (DD1–DD12, PM1–PM9).

The tagged hybrid wins because it removes the part of the job the model gets wrong (the flags and values tail),
gives uncovered requests a trained exit instead of a forced template, never turns a broken answer into a command, and
is judged on an uncovered benchmark the template eval can't provide.

## Known limits

- **It doesn't fix the template choice.** A confident wrong pick (seed 1's `bq rm` for "recrawl the table") renders
  perfectly and is still wrong. That needs data.
- **Coverage is the ceiling.** Uncovered requests depend on the free-text exit, trained from held-out families and a
  small set of genuine rows.
- **More refusals.** A broken structured answer is now an error where today a broken command might still print.
- **Slot constraints are coarse.** A value can satisfy its pattern and still be wrong.

## Code it touches

- `src/dex/prompt.py`: the new system prompt.
- `src/dex/render.py` (new): tag dispatch, the structured grammar, slot constraints, `quote` and `assemble` (moved from
  `training/nl2sh.py`, which imports them).
- `src/dex/templates.json` (replaces `templates.txt`), `src/dex/templates.py`, `src/dex/deletes.json`.
- `src/dex/cli.py`: dispatch and render before `parse.parse`; skip the deletes rewrite on rendered lines; the refusal
  error; the `DEX_MODEL` note.
- `training/nl2sh.py`: structured and free-text targets, the held-out families, the table build and its asserts and
  slot audit, the uncovered benchmark loader, `predict` recording mode and refusals, `classify` and the off-template
  metric split by mode.
- Tests: wire round trip for every training and eval row; each refusal case (unknown id, arity, non-string, trailing
  text, control characters, cut off, slot violation); quoting of JSON, SQL, `$`, `~`, spaces and quotes; a rendered
  destructive command still warns; the deletes rewrite never fires on a rendered line; the request-path import test;
  `tests/test_prompt.py` for both modes.

## Decided after approval

Merging the pull request that added this section approves these changes to the approved note:

1. **Shared bodies may have different defaults** (Design 4). Four pairs of ids do.
2. **Two templates whose value is a fragment of other code are free text** (Design 3).
3. **The free-text exit** (Design 7) holds out 12 families, and none is held out for evaluation only.
4. **Slot kinds** (Design 3) are the ones PR #128 built, in place of the note's first list.
5. **Env-var names as context** isn't in run 7 (`env-names-context.md`).
