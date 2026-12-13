# Placeholders for values the request doesn't give

Status: approved by the maintainer on 2026-12-13 and implemented for 0.3.0, after the design review (`review_log.md`,
"Review of placeholder-defaults"). The pull request lists each template decided by hand.

## Problem

Rule 3 says values dex can't know stay as `<placeholders>`. The training data often does the opposite. When an intent
doesn't name a variable, the row uses the template's `default`, and many defaults are made-up names: `FILE=data.csv`,
`TOPIC=orders`, `DAG_ID=daily_sales_etl`, `TABLE=public.orders`, `QUERY='select current_version()'`.
`hidden_values` in `training/nl2sh.py` only stops non-default values that the request can't explain, so a made-up
default always passes.

Measured on `training/data/train.jsonl` at `main` (5,400 rows): 2,119 rows (39.2%), from 636 templates, carry at
least one value that is not a placeholder, doesn't appear in the request or context, and isn't a conventional one (a
number, `default`, `localhost` or a loopback URL). The most common are `FILE` (333 rows), `TOPIC` (254), `OUT_FILE`
(115), `TABLE` (91), `DAG_ID` (89) and `QUERY` (84). Counting values that have a placeholder inside but a made-up rest (`s3://<bucket>/jobs/etl.py`)
too, it is 2,261 rows from 661 templates. The held-out slice has none, because its audit removed every
row with a value the request doesn't explain (`docs/designs/heldout-eval.md`, H2). So the model is trained to invent
values and graded on not inventing them, and SEMANTIC requires a placeholder wherever the reference has one.

## What the user sees

For "consume from kafka" dex suggests `BOOTSTRAP=localhost:9092 TOPIC=<topic> && ...` instead of `TOPIC=orders`. The
cursor already lands on the first placeholder (README), so the user types the topic instead of spotting and
replacing a plausible but wrong name. Nothing else changes: same prompt, same context lines, same command shapes. No side effect on the user's machine.

## Product rules touched

Rule 3 (values first, unknown values as placeholders): this enforces it in the data. Rule 9: the prompt is
unchanged, but the training data changes, so the next model has to be retrained on it.

## Proposal

Fix the defaults in the template files, with a one-off script and a lint rule, so the YAML stays the single source
of what the model learns. `TOOL_SPEC.md` already says a default is a placeholder when no sensible value exists; this
enforces it.

1. **Script.** For every variable whose default is a made-up name, rewrite the default to `<name>` (the variable's
   name in lower case with dashes, as existing placeholders are written). An intent that names the variable already
   takes a sample (`sample_for`), and lint requires samples for named variables, so requests that give a value still
   get a concrete one. The script leaves three cases for a person to decide per template, and lists them:
   - **The request writes the default out** (77 train rows, for example "find failed emr steps" with
     `STATE=FAILED`). The value is given, so it stays.
   - **Defaults with a placeholder inside** (135 rows, 48 templates), such as `postgresql://<user>@<host>:5432/<db>`
     or `s3://<bucket>/jobs/etl.py`. The made-up part (`jobs/etl.py`) becomes a placeholder segment
     (`s3://<bucket>/<script>`), and the URI shape stays, because it tells the user what to fill in.
   - **Enum defaults** that the CLI documents as its standard value.
2. **Conventional values stay:** numbers and versions, `default`/`DEFAULT` for connections and profiles,
   `localhost`/`127.0.0.1` with or without a port, and loopback URLs. A Kubernetes namespace is not one of them:
   `NAMESPACE=default` becomes `<namespace>`, as the held-out slice's acceptance criteria already require. A
   template can mark another default as conventional with `keep_default: true`.
3. **Lint.** `nl2sh.py lint` fails on a default that is not a placeholder, a conventional value, or marked
   `keep_default`, so new templates follow the rule.
4. **Validation.** The validators replace a placeholder with a dummy (`dummy_for`). New placeholder names such as
   `<query>`, `<key>` or `<field>` would become `example-query`, which is not valid SQL or jq. `DUMMY` gets an entry
   for each new name that lands in SQL, jq or another parsed position (for example `<query>` to `select 1`,
   `<field>` to `id`), and the rebuild reports any template the change drops.
5. **Eval.** Pins built on made-up defaults stop fitting, and `merge` lists them. Each gets its placeholder form,
   with no alternate for the old value: `semantic_match` already accepts a placeholder prediction against a concrete
   reference, so new models don't need one, and old runs are rescored on the new slice instead.

## Alternatives

1. **Script and lint on the YAML (proposed).** The data follows rule 3, train and held-out agree, and each unclear
   case is a decision about one template.
2. **A generator rule:** render an unnamed default as `<name>` in `expand_template` unless it is conventional. One
   code path, but the YAML default then differs from what the model learns, `hidden_values` and `pair_fits` need the
   same exception, and it can't tell a default the request writes out (case 1 above) from a made-up one.
3. **Fix it at runtime:** dex would detect values that aren't in the request and swap in placeholders. That rewrites
   model output dex doesn't understand (rule 10's spirit) and adds request-path code, and the model keeps spending
   tokens on names it then loses.

## Risk

Placeholders are about as long as most defaults (`<topic>` vs `orders`) and much shorter than a made-up query.
Rows with several placeholders may make the model emit placeholders where a request did give a value. The held-out
SEMANTIC score and a paired `score --compare` against the current data decide; a value the request gives and the
model replaces with a placeholder already counts as a miss.

## Files that change after approval

`training/tools/*.yaml` (about 985 variables are candidates; the script changes the made-up ones), `training/nl2sh.py`
(`lint`, `DUMMY`), `training/TOOL_SPEC.md` (the rule and `keep_default`), `training/data/` (a full rebuild with
validators, on the maintainer's machine), the affected eval pins, and tests. The one-off script is not committed.
