# Structured output: the model picks a template and values, code writes the command

Status: draft, revised after the design review (SO1–SO10 in `review_log.md`). Needs the maintainer's approval before
any code or training data changes. It changes the prompt and the training format (rule 9), so it ships only with a
retrain (run 7), and only if it passes the gate below; otherwise the current format stays.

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
- **A free-text answer** (for a request no template covers) is printed as today, with today's off-template warning.

`--show-prompt` shows the new prompt. No new side effect: nothing is run, written or downloaded.

## Design

1. **Answer format: two tagged modes.** The model answers with one line in one of two forms:
   - **Structured:** `@<template-id> <JSON array of strings>`, one string per template variable in the template's
     `vars` order. Example: `@airflow.dags.trigger.conf ["ingest_events","<conf>"]`. Values are literal data, not
     shell: no quoting, no `$` expansion. A value dex can't know stays a `<placeholder>` string.
   - **Free text:** `!` followed by a values-first command, exactly as today, for example `!df -h /`.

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

   Shell quoting doesn't protect a value that a body hands to another language. The table therefore records each
   variable's **slot kind**, set by an audit of every body at build time:
   - `shell` (the default): the value is only ever expanded inside double quotes as a shell word;
   - `sql`, `jq`, `glob`, `number`, or `unquoted`: the value is expanded inside SQL or jq source, deliberately split or
     globbed, used as a number, or expanded unquoted (for example DuckDB's `'$FILE'` and `limit $LIMIT`, `jq ".$FIELD"`,
     `csvstack $GLOB`).

   Non-`shell` slots accept only a conservative pattern per kind (a number for `number`; no quote, `;`, backtick or
   `$(` for `sql`, `jq` and `glob`; a placeholder or a safe word for `unquoted`) or a `<placeholder>`. A value outside
   its pattern refuses the answer. Today the model writes these values freely with no check at all, so this is
   stricter than today, not looser. The safety check still reads the rendered line, and a rendered destructive
   command keeps today's warning and exit 3 (rule 6).
4. **The shipped table.** `src/dex/templates.json` replaces `templates.txt`: id → (variables with defaults and slot
   kinds, body), built from `training/tools/*.yaml` by the same command that builds the training data. The build:
   - asserts every id is unique before building the map, and reports distinct bodies and ids that share a body;
   - asserts ids that share a body also share the same variables, defaults and slot kinds, or fails;
   - rebuilds every training and eval command byte for byte from (id, values), and round-trips every row through the
     JSON wire form, reporting any miss;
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
     A separate set of families is held out from both for evaluation.
   - Before shipping, genuine uncovered requests (ordinary shell utilities such as `df -h /`, and compositions outside
     the catalog) are added as free-text rows.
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
| Tools with no template | filesystem and ordinary shell utilities, `df -h /` |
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
- the off-template rate and the structured refusal rate are reported per slice.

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

## Open questions for the maintainer

1. **The free-text exit.** How many template families to hold out for it (the review suggests whole families, chosen
   in advance), and who writes the genuine uncovered rows and the 100-row uncovered benchmark: hand-written by you,
   or drafted by an agent and checked by you?
2. **Env-var names as context** is not in this note. It needs its own data design and would be a second contract
   change in the same run. Put it in run 7 as a separate note, or move it to 0.4?
