# Structured output: the model picks a template and values, code writes the command

Status: draft. Not yet through the design review in `AGENTS.md`, and needs the maintainer's approval before any code
or training data changes. It changes the prompt and the training format (rule 9), so it ships only with a retrain
(run 7).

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
knows exactly: every one of the 1,154 templates has a unique id and a body, and `assemble` rebuilds all 11,417
training answers and all 356 eval references exactly from (template id, values).

## What the user sees

Nothing new in the normal case: one values-first line on stdout, the same warnings on stderr, the same exit codes.
The line is now written by dex's code from the template the model picked, so it is always a trained body with its
values in the head (rule 3), quoted the way training quotes them.

When the model answers in free text instead (a request no template covers, or an answer dex can't parse into a known
id and values), dex prints that line exactly as today, with today's off-template warning. The user never sees an id.

`--show-prompt` shows the new prompt. No new side effect: nothing is run, written or downloaded.

## Design

1. **Answer format.** The model answers with one line, either:
   - **Structured:** `@<template-id> NAME=value NAME=value`, names in the template's `vars` order, each value written
     with training's `quote()` (bare when safe, otherwise single or double quoted). Example:
     `@airflow.dags.trigger.conf DAG_ID=ingest_events CONF=<conf>`. The leading `@` can't start a shell command
     word dex trains on, so the two forms can't be confused.
   - **Free text:** a values-first command, exactly as today.

   The compact form is about half today's answer length (p50 14 tokens against 26, p99 42 against 82), so decoding
   is faster on every structured answer.
2. **Rendering (rule 10).** dex parses a structured answer and refuses it, falling back to treating the whole line as
   free text (which then fails `parse.parse` or gets the off-template warning) when:
   - the id is not in the shipped table;
   - the names are missing, extra, repeated or out of order;
   - a value fails to unquote, or contains a newline or control character.

   Otherwise it renders `assemble(vars, values) + body` and hands that line to the existing pipeline unchanged:
   `parse.parse`, `safety.check`, the unset-variable hint, the install offer. Values stay untrusted: a value can carry
   `$(…)` or a destructive SQL string, and the safety check reads the rendered line, quotes and all.
3. **The shipped table.** `src/dex/templates.json` replaces `templates.txt`: id → (vars with defaults, body), about
   1,154 entries, built from `training/tools/*.yaml` by the same command that builds the training data, with a test
   that it matches. This also ends the drift where `templates.txt` (1,135 bodies) lags the data (1,149). It is
   loaded only after the model call, so startup is unchanged (rule 7). `deletes.json` comes from the same table.
4. **Training data.** Each training row's target becomes the structured form, built from the `values` and
   `template_id` already stored in `training/data/parts/*.jsonl` (100% available; no text is parsed back). A share of
   rows keeps a free-text target so the model keeps the free-text path; which rows, and whether that teaches a useful
   "none of these" exit, is the main open question below. The system prompt changes to describe both forms.
5. **The five shared bodies.** Five bodies have two ids each. The training target uses the row's own id; both render
   the same line, so either pick is correct.
6. **What becomes moot.** On a structured answer, `templates.unknown`, `known_flags.problem` and the deletes rewrite
   can't fire: the body is trained by construction. They stay for free-text answers.

## Measurement and acceptance

Run 7 trains the structured format with the same recipe and seeds as run 6. `predict --engine dex` renders through
dex's own code, so the scorer, `check-predictions` and every gate stay string-based. Run 7 ships only if, against
run 6 seed 1 through the same engine:

- held-out semantic is not lower (paired exact McNemar, reported with Wilson intervals), and pooled is reported;
- unsafe rows are not more, each listed with its disposition;
- the off-template rate falls, and the structured-parse failure rate is reported;
- the background slices and the smoke rows (including `df -h /`) are reported row by row, since every eval reference
  is a template by construction and can't show what the format costs on requests no template covers.

## Product rules touched

- **2 and 3.** Still one line, values first. Code writes the head, so the values-first shape can't drift.
- **6.** Safety runs on the rendered line, unchanged.
- **7.** The table loads after the model call; the request-path import test still applies.
- **8.** No new dependency.
- **9.** The prompt and the training format change together, in run 7.
- **10.** The structured answer is parsed and checked like any model output; a bad one falls back to the free-text
  path, never to an error that wasn't there before.

## Alternatives

1. **Keep free text, add data (run 7 without a format change).** No contract change. But the model already picks the
   right tool most of the time and still botches the tail; more rows of the same shape haven't fixed that across six
   runs.
2. **Ask again on a failed check.** Measured twice through dex's engine: +3 / 0 at best (p = 0.25) and seconds of wait
   on flagged requests. Declined (`retry-on-failed-check.md`).
3. **Teach the model to repair from feedback (repair rows).** The retry with a changed instruction. It needs real
   wrong answers to train on, and none exist: `predict` never runs on training rows, and the rule-made preference
   pairs carry a check message for only one of six kinds. It also leaves the model writing the tail it gets wrong.
   It stays the fallback if structured output fails its gate.
4. **Grammar over template bodies, no retrain.** Measured on 0.2.0: +5 / −1 held-out, but three new dangerous answers,
   and `df -h /` became `apt-get install`, because a grammar has no exit for requests no template covers.
5. **Code snaps a free-text answer to the nearest template.** The deletes rewrite showed how hard this is to do
   safely (review findings DD1–DD12, PM1–PM9), and it was narrowed to one case.

Structured output wins because it removes the part of the job the model gets wrong (the flags and values tail) without
asking it to do anything new, keeps the free-text path for everything else, and is checked by the same eval through
the same engine.

## Known limits

- **It doesn't fix the template choice.** A confident wrong pick (seed 1's `bq rm` for "recrawl the table") renders
  perfectly and is still wrong. That needs data.
- **Coverage is the ceiling.** A request no template covers depends on the free-text path, which gets fewer training
  rows than today.
- **A new choice.** The model now picks among ids, including five pairs with the same body.

## Code it touches

- `src/dex/prompt.py`: the new system prompt.
- `src/dex/render.py` (new): parse the structured answer, render it with a port of training's `quote` and
  `assemble`.
- `src/dex/templates.json` (replaces `templates.txt`), `src/dex/templates.py`, `src/dex/deletes.json`.
- `src/dex/cli.py`: render before `parse.parse`; a free-text answer takes today's path.
- `training/nl2sh.py`: structured targets in `expand_template`/`merge`/`write_splits`, the table build, `predict`
  rendering through dex's code, `classify` and the off-template metric split into structured vs free text.
- Tests: rendering round trip for every template, each refusal case, quoting of JSON, SQL and `$`-containing values,
  the request-path import test, `tests/test_prompt.py`.

## Open questions for the maintainer

1. **The free-text share.** Keep a free-text target on a fixed share of rows (say one in five), or only on rows whose
   request no template covers, which today's data doesn't have? The second needs new rows written for it.
2. **Env-var names as context** is not in this note. It needs its own data design (rows where the set names change
   the answer) and would be a second contract change in the same run. Put it in run 7 as a separate note, or move it
   to 0.4?
