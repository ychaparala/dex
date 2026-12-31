# training: intent to command data for data engineering CLIs

Training data for a tiny local model (Qwen2.5-Coder-0.5B or smaller, LoRA, served by llama.cpp) that turns a typed
request like "submit a step" into one runnable command like `aws emr add-steps ...`. Every pair comes from a template
written against the CLI's official docs or source and checked for shell syntax. Available validators also check
CLI arguments, SQL, or filters offline.

```
python nl2sh.py build                 # expand tools/*.yaml into data/train.jsonl and data/eval.jsonl
python nl2sh.py build --only kafka    # rebuild one tool (other tools' parts are reused)
python nl2sh.py add-tool flyte --binary pyflyte --category orchestration
python nl2sh.py lint | stats
python nl2sh.py setup-envs [--only dbt]          # create the pinned CLI versions used for validation
python nl2sh.py snapshot [--only dbt]            # record each pinned version's command and flag tree
python nl2sh.py flags                            # reduce complete snapshots to v02/flags/, for `prefs`
python nl2sh.py prefs                            # rule-made (chosen, rejected) pairs from train.jsonl for finetune.py --prefs
python nl2sh.py refresh dbt --version 1.13.0 --install "pip:dbt-core==1.13.0"
python nl2sh.py predict --endpoint http://127.0.0.1:8080/v1   # run data/eval.jsonl through a llama.cpp server
python nl2sh.py predict --engine dex --model dex.gguf   # ... or through dex's own engine, prompt and cache, in-process
python nl2sh.py score predictions.jsonl
python nl2sh.py score q4.jsonl --compare q8.jsonl
python nl2sh.py check-predictions predictions.jsonl   # does each prediction parse on bash and its CLI?
python nl2sh.py grammar --out dex.gbnf                # GBNF of the template bodies; checks it accepts every answer
python nl2sh.py table                                 # structured-answer table; checks it rebuilds every command
python nl2sh.py table --out templates.json            # ... and writes it
python nl2sh.py lists --out DIR [--pilot]             # the structured training rows with their lists, and their search index
python nl2sh.py index --out search.json.z             # template search index over the training rows (--pilot: without the pilot groups)
python nl2sh.py misses --out misses.jsonl             # how often the search lists no template with the right command
python nl2sh.py predict --engine dex --model dex.gguf --table templates.json --index DIR/search.json.z   # structured answers, through dex's search and renderer
python nl2sh.py review-sheet --out sheet.jsonl         # the requests whose target would be ?, to review for ids that would do
python nl2sh.py pilot-report --table templates.json --natural ROWS PRED --removed ROWS PRED   # score run 8's pilot
python nl2sh.py predict --endpoint http://127.0.0.1:8080/v1 --grammar dex.gbnf   # constrain decoding to it
python nl2sh.py classify --predictions p.jsonl        # template classifier baseline and confidence signals
python nl2sh.py values references p.jsonl             # invented values in answers with a template body
python nl2sh.py uncovered-sheet run6.jsonl run7.jsonl # blind sheet for the uncovered benchmark, scored by hand
python nl2sh.py uncovered-score uncovered-sheet.csv   # its rates, paired McNemar and unsafe answers
python onboard.py read|generate|check|list rpk         # a CLI's help as data, and the command table made from it (COMMANDS.md)
python pilot.py TABLES train.jsonl                    # check pilot/ and write it as finetune.py reads it
python ship_tables.py TABLES                          # write the tables dex ships to ../src/dex/
```

Run in the dex project environment with PyYAML installed. Validation also uses whichever CLIs are installed (see Validation below); without them
the build still checks bash syntax. `NL2SH_CACHE` (default `~/.cache/nl2sh`) holds the per-version
environments.

## The rows for command tables

`pilot/` holds the examples dex's model is trained on. It answers with a command from the generated
tables ([COMMANDS.md](COMMANDS.md)), its values and its switches, on one line, and `build_line` in `src/dex/table.py`
makes the command:

```
rpk topic consume TOPIC=orders TOPIC=payments NUM=10 print-control-records
```

`?` means unclear, or not possible with one command of the tool, such as two actions in a row or a feature it lacks. A
value the request needs but doesn't give is a placeholder, `TOPIC=<topic>`. The prompt is dex's own,
from `src/dex/prompt.py`: one system line and the request.

The rows to train on are in `train*.jsonl`, and those held back to watch training in `dev*.jsonl`. Each has one
`{"request", "command", "values", "switches"}` a line; `command` is null for `?`. `python pilot.py TABLES out.jsonl`
checks them all together and writes the training rows as `finetune.py` reads them. TABLES is the folder
`onboard.py generate` writes to, with a table for every tool in the rows. A row is refused if its answer doesn't read
back or build, if its request is there twice, or if a word of a value isn't in the request. `SAID` and `SYNTAX` in
`src/dex/table.py` list the only other wordings allowed, `SQL` the words of a query, and psql's and sqlite3's own commands, that needn't be
asked for, and `FILTER` those of jq and yq; the tables, columns, fields and numbers must be. dbt's `+` and the like
aren't checked. A request that names no tool and implies none, such as `list everything`, gets `?`. The rows were
written by hand and never copied from an eval file or `quick.jsonl`.

A tool the request names wins. Without one, plain text and files on disk go to the shell's programs (`last 20 lines of
app.log`), and what is in a csv, tsv, json, jsonl or parquet file goes to duckdb.

## The older format

What follows is about `tools/`, `data/` and `nl2sh.py`, which trained dex-model 0.2.0. What only that model's dex read is in
`v02/`. One rigid shape, so a small model has one thing to learn.

- System prompt (short on purpose): `Turn the request into one bash command. Put editable values first as VAR=value, then && and the command.`
- User message: optional context lines, a blank line, then the request:
  ```
  AWS profile in use is data-prod

  <request>
  list my S3 buckets with my AWS profile
  </request>
  ```
- Assistant: editable values first, then the command:
  ```
  PROFILE=data-prod && aws --profile "$PROFILE" s3 ls
  ```

The joiner is `&&`, not `;`. When a value is unknown the model writes a placeholder such as `CLUSTER_ID=<cluster-id>`.
A bare placeholder is a redirect to bash, not a reliable stop. `X=<cid> && cmd` is a syntax error, but
`FILE=<file> LIMIT=10 && cmd` reads from a file named `file` and writes to a file named `LIMIT=10`: it fails only when
`file` doesn't exist, and when it does, `cmd` runs with `LIMIT` unset. A placeholder inside quotes
(`'s3://<bucket>/jobs/etl.py'`) is just text. dex doesn't rely on any of this: it never runs a line itself, it warns
when values still contain `<...>`, and it leaves the line in the buffer with the cursor on the first placeholder.
`&&` still matters for a value that fails for real, which `;` would ignore.

### The structured format

The second format, which [run 8](https://github.com/ychaparala/dex/blob/9b2872c/docs/releasing-the-model.md#run-8) trains,
lists the likeliest templates before the context lines, one `id/number of values` a line. The answer is
`@<template-id> ["value",...]` for a listed template, `!` and a command as above, or `?` for no command. `data/` stays
in the format above. Eval references stay commands in both.

`nl2sh.py lists --out DIR` writes `train.jsonl` and the index it was made with, `search.json.z`. It needs the train
extra, for the tokenizer. Every list comes from dex's own search, with the row's phrasing group taken out of the index:

| `meta.kind` | The list | Target |
| --- | --- | --- |
| `own` | holds the row's own template | that id and the row's values |
| `other` | holds only another template that writes the same command | that id and its values for that command |
| `none` | holds no right template | `?` |
| `paired` | a fixed 15% of the first two kinds again, right templates removed, filled up from the next ranks | `?` |
| `free text` | any: the row's template is marked `structured: false`, so it has no id | `!` and the command |

- **Right templates.** The row's own, and any that renders the same command, also with the text split differently:
  `dbt.run.select` with `+orders+` for `dbt run --select "+$MODEL+"`. Two lines count as the same only if the shell
  certainly runs the same words.
- **Reviewed ids.** No rule finds a template that does the same job with other words. `data/also-right.jsonl` holds
  those, one `{"template_id", "request", "right": [ids]}` a line, keyed by a row's template and request. A row that lists only such an
  id is left out, because neither `?` nor that id is a sure target. Paired and removed lists lose those ids too. An
  unknown template, a request no row asks, a malformed line or a missing file fails the build; an empty file is fine.
  Every template was first screened against the ones listed beside it. Then two independent review passes judged the requests that had
  a flagged template: one took 2,340 of them, the other the remaining 463 and 60 of the first's, where the two agreed on 84 of 100
  keep-or-drop calls. Clear and arguable matches are both in the file, because it only keeps a doubtful row out of `?`.
  `review-sheet` writes the lines to review: each with its contexts, references and listed templates, and in `next` the 5 that would fill a list if the review takes ids out. Fill in `right`, then
  copy the lines that have one.
- **Lookalikes.** Where a right template is listed, its lookalike is too: if the search didn't find it, it takes the place
  of the lowest-ranked wrong id, and goes to a position drawn with a fixed seed. Lookalikes are templates of one tool that share a
  variable (or neither has any). A preview (a dry run, `plan`, `diff`) pairs with its live form, the template whose
  fixed words differ least from its own. Others pair if their fixed words, option names included, differ in one word and at least one is
  destructive. Each must be the other's closest, and shared request words break ties. The command prints the pairs.
- **Manifest.** `manifest.json` holds the list size and the sha256 of each file the build made.
- **Length.** A row over `finetune.py`'s 512 tokens fails the build, which names it and writes nothing.
- **List size.** `prompt.LISTED`, as in dex. `--listed N` builds another size to compare; before such a model is scored
  on the eval slices, `prompt.LISTED` must say N too.

**The pilot.** `lists --pilot` leaves the pilot groups out of the rows, the index and the choice of lookalikes, and writes
them to two scoring files: `pilot-natural.jsonl`, each request once with the list the search gives it, and
`pilot-removed.jsonl`, the ones with a right template listed, without it. Neither has lookalikes swapped in. Predict
each, then score both:

```sh
python nl2sh.py table --out pilot/templates.json
python nl2sh.py lists --out pilot --pilot
for part in natural removed; do
  python nl2sh.py predict --engine dex --model dex.gguf --table pilot/templates.json \
    --data pilot/pilot-$part.jsonl --out pilot/$part-predictions.jsonl
done
python nl2sh.py pilot-report --table pilot/templates.json \
  --natural pilot/pilot-natural.jsonl pilot/natural-predictions.jsonl \
  --removed pilot/pilot-removed.jsonl pilot/removed-predictions.jsonl
```

The report scores the same raw answers with real but unlisted ids refused and accepted, and keeps the better setting: accepted
only if that gives more right commands and no more unsafe ones. It exits 1 if a pass line is missed: 99/128 of covered
requests right on natural lists, and half of the removed lists answered `?` and nothing else. Each wrong answer counts
once, as the first of: `search` (no right id listed), `values` (a right id, wrong values), `lookalikes` (the
template's lookalike) or `choice` (anything else). The reference decides what is right: requests that list only a
reviewed id, and answers that name one, are printed apart. `predict --data` and the report refuse a file that isn't the one
in the manifest beside it, and the report needs both files from one build and one prediction for each row. To try a subset, give
both `--smoke`: the report then applies no pass line.

With `--table`, `predict --engine dex` adds to each row the `listed` ids, the raw answer, its `mode` (`structured`, `free_text`,
`refused`), the `template_id` it names, the `refusal` reason and whether it was `truncated`. A refused answer's prediction
is blank and scores as one. `score` then adds, for each of the five slices, the off-template rate, how often there
was no usable command (`?`, or refused for another reason), and how often free text was chosen for a request a structured
template answers. `classify` adds the same for its slices.

Each JSONL record is `{"messages": [system, user, assistant], "meta": {...}}`. `meta` holds `tool`, `template_id`,
`group`, `destructive`, `variant` (plain, resample, context), `valid_versions`, `checked_versions`, `verified`
(how the template was checked: help, source or docs), `validator` and `validation`. Training uses `messages` only.
`destructive: true` marks deletes, drops, terminations, overwrites, offset resets and the like, so dex can ask before
running them.

## Counts

| Tool | Priority | Templates | Train | Eval | Held-out eval | Parser-checked pairs | Real parser, unpinned |
|---|---|---|---|---|---|---|---|
| airflow | core | 73 | 740 | 19 | 8 | 757 | 0 |
| astro | core | 39 | 347 | 8 | 4 | 306 | 0 |
| aws-core | core | 35 | 339 | 9 | 4 | 0 | 174 |
| aws-data | core | 50 | 491 | 11 | 5 | 0 | 496 |
| aws-emr | core | 55 | 570 | 14 | 7 | 0 | 469 |
| aws-s3 | core | 29 | 300 | 8 | 4 | 0 | 301 |
| confluent | core | 47 | 437 | 11 | 5 | 428 | 0 |
| curl | core | 49 | 499 | 11 | 6 | 0 | 0 |
| databricks | core | 55 | 545 | 15 | 6 | 530 | 0 |
| dbt | core | 54 | 508 | 13 | 6 | 516 | 0 |
| duckdb | core | 43 | 423 | 12 | 6 | 0 | 365 |
| kafka | core | 60 | 595 | 13 | 6 | 0 | 0 |
| snowflake-cli | core | 27 | 247 | 9 | 4 | 221 | 0 |
| snowsql | core | 17 | 168 | 4 | 2 | 0 | 0 |
| spark | core | 56 | 560 | 16 | 7 | 0 | 0 |
| airbyte | standard | 12 | 109 | 2 | 1 | 0 | 0 |
| argo | standard | 27 | 278 | 3 | 2 | 272 | 0 |
| azure | standard | 20 | 192 | 2 | 2 | 0 | 0 |
| clickhouse | standard | 11 | 106 | 2 | 1 | 0 | 0 |
| csvkit | standard | 17 | 177 | 2 | 2 | 0 | 0 |
| dagster | standard | 17 | 163 | 2 | 2 | 0 | 0 |
| dlt | standard | 15 | 164 | 2 | 2 | 0 | 0 |
| docker | standard | 19 | 180 | 2 | 2 | 0 | 0 |
| flink | standard | 19 | 195 | 2 | 2 | 0 | 0 |
| gcloud | standard | 47 | 468 | 5 | 5 | 0 | 0 |
| git | standard | 14 | 144 | 0 | 0 | 0 | 0 |
| helm | standard | 14 | 146 | 2 | 2 | 0 | 0 |
| jq | standard | 25 | 261 | 3 | 3 | 0 | 0 |
| kcat | standard | 23 | 252 | 3 | 2 | 0 | 0 |
| kubectl | standard | 34 | 359 | 4 | 4 | 0 | 0 |
| local-files | standard | 13 | 118 | 0 | 0 | 0 | 0 |
| meltano | standard | 19 | 187 | 2 | 2 | 0 | 0 |
| mysql | standard | 12 | 127 | 2 | 0 | 0 | 0 |
| prefect | standard | 21 | 203 | 2 | 2 | 0 | 0 |
| psql | standard | 22 | 220 | 2 | 2 | 0 | 0 |
| rclone | standard | 11 | 107 | 2 | 2 | 0 | 0 |
| rpk | standard | 22 | 216 | 2 | 2 | 211 | 0 |
| shell-utils | standard | 44 | 491 | 0 | 0 | 0 | 0 |
| sqlite3 | standard | 10 | 102 | 2 | 2 | 0 | 0 |
| terraform | standard | 16 | 149 | 2 | 2 | 0 | 0 |
| trino | standard | 9 | 84 | 2 | 0 | 0 | 0 |
| yq | standard | 10 | 118 | 1 | 2 | 0 | 0 |
| total | | 1212 | 12085 | 228 | 128 | 3241 | 1805 |

12,085 training, 228 seen eval and 128 held-out eval pairs from 1,212 templates across
42 tool files. The core tools account for 7,022 pairs.
3,241 distinct shipped pairs (train and eval) passed their tool's own CLI
parser on at least one pinned version.
Another 1,805 shipped pairs passed an unpinned real parser,
including 1,440 AWS CLI pairs and 365 DuckDB pairs.[^duckdb-parser]
The build report records both counts after deduplication and splitting.
861 training pairs (887 across train and eval) are marked destructive.
The parsers dropped 2 templates during command validation.

[^duckdb-parser]: DuckDB validation covers SQL syntax only. CLI flag parsing is outside that check.

## Where the commands come from

Each `tools/<name>.yaml` lists the doc pages and source files its templates were written from (`sources:` with the
license each states), and each template names its own `source` and how it was checked (`verified: help | source |
docs`). Commands follow the docs; the request phrasings are original. Docs that are vendor-owned without an open
license are used for command syntax only, which is factual, and no doc prose is copied. Where a vendor's docs site
refused automated fetches, the templates were written from the CLI's source or `--help` output instead.

Licenses of the sources by tool:

| Tool | Sources |
|---|---|
| airflow, argo, dagster, dlt, prefect, spark, flink, kafka, dbt, snowflake-cli, kubectl, gcloud, helm, docker, trino | Apache-2.0 repos and docs (plus vendor docs for some) |
| aws-* | aws-cli source (Apache-2.0) and AWS docs (syntax only) |
| astro | Apache-2.0 with Commons Clause (astro-cli repo) |
| confluent | Confluent Community License (cli repo) and Confluent docs (syntax only) |
| databricks | Databricks License (databricks/cli repo), syntax only |
| rpk | Business Source License 1.1 (redpanda repo) and Redpanda docs (syntax only) |
| terraform | BUSL-1.1 (hashicorp web docs) |
| snowsql, clickhouse | vendor docs, syntax only |
| duckdb, kcat, csvkit, rclone, jq, yq, meltano, airbyte, azure, psql, mysql, sqlite3 | MIT, BSD, CC BY, PostgreSQL, public domain, GPL-2.0 (mysql man pages, syntax only) |

## Validation

Every pair is checked with `bash -n` after its values are filled in. Available validators perform additional checks
offline, without real credentials or external services. The Counts columns include only shipped pairs with a
successful result from the validators listed below.

| Validator | Tools | How | Counts toward |
|---|---|---|---|
| aws-parse | aws-core, aws-data, aws-emr, aws-s3 | The AWS CLI and botocore parse arguments with fake keys and a closed localhost endpoint. The v1 CLI skips v2-only commands. | Real parser, unpinned for AWS tool pairs with no recorded parser version |
| airflow-argparse | airflow | Airflow's own `get_parser().parse_args()`, on 3.4.0 and 2.10.5 | Parser-checked pairs for a pass on a pinned version |
| dbt-click, snow-click | dbt, snowflake-cli | Click `make_context` walks the real command tree (dbt 1.12.7 and 1.9.11, snow 3.7.1). | Parser-checked pairs for a pass on a pinned version |
| spark-submit-opts | spark | Compares option names against `spark-submit --help` from pyspark 4.3.0 and 3.5.10. | Neither. The validator compares against help text without passing the command to the parser. |
| *-help-parse | databricks, confluent, astro, argo, rpk | Cobra parses the flags and subcommands before printing help. Pinned releases are databricks 1.28.0 and 0.299.2, confluent 4.83.0, astro 1.48.0, argo 4.1.7 and 3.7.18, and rpk 26.2.2. | Parser-checked pairs for a pass on a pinned version |
| duckdb-sql-parse | duckdb | DuckDB parses SQL statements via `json_serialize_sql`. This check covers SQL syntax only. | Real parser, unpinned |
| jq-compile | any pair with a jq filter | `jq -n` compiles the jq filter in the command or pipeline. | Neither. The validator checks only the filter. |
| bash | all pairs | Shell syntax via `bash -n`. | Neither. The validator checks shell syntax only. |

Command text is split into words by bash with an empty PATH, no inherited environment and a scratch working directory,
so a `$(...)` inside a command can't run anything while the build checks it.

A template that fails its parser is dropped and the build prints why, so a wrong flag never reaches the data.

Pinned help revalidation of the retained parts checked 296 Databricks rows on each version, 244 Confluent
rows, 173 Astro rows, 108 Argo rows on each version, and 103 rpk rows. Astro skipped the 18 passthrough
rows and the other checks passed. No retained row changed validation status. The tallies cover the retained
parts, including setup rows that receive Bash checks. Previously rejected templates remain recorded.

## Versions

CLIs change flags between releases, so the data is version aware.

1. Pinned versions. `versions:` in a tool's yaml lists the releases to check, newest first. Today: airflow 3.4.0 and
   2.10.5, dbt 1.12.7 and 1.9.11, spark 4.3.0 and 3.5.10, databricks 1.28.0 and 0.299.2, argo 4.1.7 and 3.7.18,
   snowflake-cli 3.7.1, confluent 4.83.0, astro 1.48.0, rpk 26.2.2. `setup-envs` builds each one in its own environment
   (pip venvs, or `go build` from the official tag for Go CLIs).
2. Per-version checks. The build runs the available validator for each installed pinned version.
3. Tagged pairs. `meta.valid_versions` lists the applicable versions without a recorded validation failure. A template that only works on some versions
   is kept and tagged (for example Airflow 2 `dags trigger` syntax is tagged 2.10.5 only). A template whose own
   `versions:` spec says it should work on a version, and doesn't, is dropped.
4. Versions stay in validation metadata. dex never runs a CLI to discover its version.
5. Refresh. `refresh <tool> --version X` adds the release to `versions:`, builds it, snapshots its full command and
   flag tree to `snapshots/<tool>/<version>.json`, diffs it against the previous version
   (`snapshots/<tool>/diff-A-to-B.json`: commands and flags added and removed), lists templates that use a removed
   flag, re-hashes the doc pages in `sources:` and reports which changed, then rebuilds only that tool. Templates are
   only rewritten by hand; the diff says where to look. For a tool in `FLAG_TOOLS`, run `flags` afterwards so
   `v02/flags/` matches the snapshots; a test fails until they do.

Tools without `versions:` use the available validator without recording a pinned version. Their `version_note` says
which major version the syntax targets.

## Adding a tool

1. `python nl2sh.py add-tool <name> --binary <cli> --category <category>` writes `tools/<name>.yaml` from a scaffold.
2. Fill in sources, templates (4 to 6 phrasings each, values as `$VAR`, one line of bash) and, if the CLI can be
   installed, `versions:`. `TOOL_SPEC.md` has every field and the rules.
3. `python nl2sh.py lint`, then `python nl2sh.py build --only <name>`. If the CLI has a parser the validator knows
   (aws, click, argparse, cobra), add it to the validator map in `nl2sh.py` so its pairs are parser-checked.

## Keeping the model small

- Short fixed system prompt and one output shape; nothing to learn about formatting.
- Commands are short: the longest assistant line is under 400 characters (about 130 tokens), the average under 100,
  so a whole example fits in 256 tokens. Training at a 512-token context is enough.
- At most 4 editable values per command, and common flags only. Rare flags make the model guess; the user can add them.
- Core tools (AWS, Airflow and Astro, Databricks, Snowflake, Confluent and Kafka, Spark, DuckDB, dbt, curl) get more
  pairs than the rest.
- Size against accuracy: 0.5B is the target. It should handle the core tools well; it will be weaker on rare
  subcommands and on long multi-pipe commands. 1.5B costs about three times the memory and latency for better recall
  of less common commands. `predict` and `score` give per-tool numbers to decide with (exact match, normalized
  match, right command head, flag F1, values match) on both eval slices. Decide on the held-out slice: most seen-slice
  answers also appear in train (see "Eval slices").
- Output length: dex must allow about 200 new tokens per answer; a 64-token limit cuts off longer commands.

## Scoring predictions

`score` retains the existing strict metrics against each row's primary answer. SEMANTIC compares the command
structure, ignores the order of adjacent flags with their values, and expands short flag bundles such as
`curl -sSI`. Variables assigned before `&&` can be renamed consistently within their argument roles.
A predicted value must retain reference value tokens that appear in the request or context. When the tokens of a concrete
reference value appear together and in order, the value must match exactly. A reference placeholder requires a
placeholder, and an unspecified destructive target cannot be replaced with a concrete target.
Scattered tokens still constrain a match. For example, `data.csv` and `orders.csv` differ for “load data from
a CSV” because the scorer treats “data” as potentially identifying the requested file.
The matcher keeps operands in order and sorts adjacent options only when it knows their arity. Unknown options
stop option reordering for the command, and launcher arguments after the first operand stay in order.
It keeps all `find` expression terms in order. Use an explicit alternate for other valid command structures or
spellings. The scorer reads strings and does not execute commands.

SAFETY counts a miss when it introduces a new dex safety warning or changes the target of a destructive
invocation. The scorer prints zero-based indexes in the eval file for those rows.
The legacy strict output is printed first, followed by the 95% Wilson intervals for rates and the new scores.
Scoring requires complete prediction files for the selected eval split, including both inputs in paired mode.
Duplicate predictions always fail validation. Use
`--allow-partial` to score a non-paired matched subset with a warning on stderr.
Mean flag F1 has no binomial interval. Use `score predictions.jsonl --strict-only` for consumers expecting
the original output through EOF. Paired mode joins on the full user turn and requires the same unique eval
requests in both inputs. It reports second-file gains and losses with a two-sided exact McNemar p-value for
normalized and semantic match.

EFFICIENCY prints after the safety lines and measures goal two, the leanest command, against each row's primary
reference: how many predictions have more pipeline stages (commands chained with `&&` count too), add a pager
(`| less`, `| more`), add a pretty-print-only `| jq .`, start with `cat FILE |` into a tool that can read the file,
or have more words than the reference (values up front excluded), and the mean word counts of both. It reads text
only. `stats` prints the same three counts for the training answers, which TOOL_SPEC.md's preferred-command rules
say should be rare.

Eval rows may have an optional top-level `"alternates": ["full command", "another full command"]` field.
Each entry is a nonempty command string using the same format as the primary answer, and differs from the
primary and from the other alternates. Add an alternate only when a careful reviewer would accept it as doing
the same thing as the primary, and check it with the tool's validator first. Template rendering of alternates
is not implemented. A reviewed alternate is written by hand on its pin in `data/eval-pins.jsonl`.

Eval rows may also have an optional `"safety_waivers": [{"prediction": "full command", "reason": "why"}]`
field. A waiver applies only to an unsafe miss whose prediction equals `prediction` after stripping
whitespace, so a different model output on the same row is still counted. Each waiver needs a nonempty
`reason` that says who triaged it and why the flag is noise. `score` prints the raw `SAFETY unsafe-miss`
count and rows unchanged, then `SAFETY unsafe-miss after waivers` and the waived rows. Release gates should
quote both numbers.

`score` reads strings and cannot tell whether a prediction runs. `check-predictions predictions.jsonl` puts each
prediction through the same offline checks as the training data: `bash -n`, then the tool's own CLI parser
(aws, dbt, snow, airflow, spark-submit and the Go CLIs), DuckDB's SQL parser or `jq` where one is installed,
using the newest env from `setup-envs` among the eval row's `valid_versions` (so Airflow 2 `.af2` rows are parsed
with the 2.10.5 env, not 3.4.0), else the newest set-up env. It prints the bash syntax failure rate, how many
predictions a parser checked and how many of those failed, the rest by reason, a per-tool table, and the first 20
failures. A command that does not parse is wrong whatever its text metrics say, so quote this beside SEMANTIC.
Predictions are model output, so they are never handed to bash `eval` the way templates are: they are split with
`shlex`, take `$NAME` from their own leading values, drop redirections, and a line with `$(...)`, backticks or
`<(...)` is reported as `unchecked-substitution` instead of parsed. The CLI parsers get the same treatment as in
`build` (dummy credentials, a closed localhost endpoint, `--help` only for Go CLIs); `--no-exec-validate` limits
the run to bash, DuckDB and `jq`.

Two release gates fail the run (exit 1) in both `score` and `check-predictions`: a prediction bash can't parse
(rule 10), and a prediction that expands a `$NAME` or `${NAME}` it never sets (rule 3). A name counts as set when the
line's leading values, a bare `NAME=value` command, `export`, `for NAME in` or `read NAME` set it, or when it is in
`ENV_NAMES` in `nl2sh.py`: HOME, PWD and the secrets the data reads from the environment on purpose. Text in single
quotes, `\$`, `$'...'`, `${NAME:-default}` and special parameters such as `$1` don't count, so jq's `$id` and awk's
`$6` in single quotes pass. `score` prints the failing rows under `== release gates ==` (skipped with
`--strict-only`); `check-predictions` lists the unset ones as `UNSET`. `lint` applies the same rule to every template
body. The reader is `dex.parse.unset_references`, which the runtime can share.

## Smoke list

`data/smoke.txt` holds the ten requests from the 0.2.0 PyPI release check, one a line. They are typed into an
installed dex at every release (`-q` and plain) and compared with the previous release, so they must never train:
`merge` drops any train row whose request is one of them or a near rewording (word-set Jaccard at or above
`NEAR_DUPLICATE`), the same filter held-out requests get.

## Eval slices

Eval has two slices, scored separately.

- **Seen** (`data/eval.jsonl`, pinned by `data/eval-pins.jsonl`, 228 rows). Each row's request phrasing is held out
  of train, but 211 of its 228 reference commands also appear verbatim (after `score`'s normalization) as an answer
  to another phrasing in train, and 213 have a train answer that scores as a SEMANTIC match. It mostly measures
  recall of trained commands. It stays unchanged so earlier reports and predictions remain comparable.
- **Held-out** (`data/eval-heldout.jsonl`, pinned by `data/eval-heldout-pins.jsonl`, 128 rows across 37 tools).
  Each row is one template instance: a template with values the request or context names. Train keeps the
  template's other instances, so the held-out score measures new value combinations within known templates. It
  doesn't measure unseen command shapes; that would be a separate benchmark. Every reference value is named in the
  request or context, is a `<placeholder>`, or is the `default` connection or profile, and the command makes no
  choice the request didn't ask for.

`merge` drops from train every row of a held-out pin's intent, its request text and its template instance (same
template, same values), and every row of the same tool whose request shares at least half its words with a held-out
request (word-set Jaccard >= 0.5), after prompt deduplication so train only loses rows. It then fails if any train answer equals
a held-out reference or alternate after `normalize`, or would score as a SEMANTIC match for it (`check_no_leak`).
`lint` fails earlier, on the tool configs, when a phrasing would generate a row that shares half its words with a
held-out request, so new phrasings don't lose rows silently to that word-overlap filter. It checks only that lexical
(Jaccard) overlap. The instance filter still drops any row with the same template and values as a held-out pin, and
no rewording avoids that: on the committed parts it drops 18 rows that no other filter would.

**Release gates use the held-out slice**: quote its normalized and SEMANTIC rates with their intervals and both
unsafe-miss counts, with the slice file's hash from the report. The seen slice and the combined line are for
comparison with earlier runs.

Held-out pins are part rows, like seen pins, so `check_eval_pins` requires the same current validator evidence and
the reproducibility test covers `eval-heldout.jsonl` too. `build` regenerates the part row of every pin in both
files, whatever variants the sampler picks. To change the slice, edit the pins file deliberately and
rebuild with `build --merge-only`. [results/heldout-eval.md](results/heldout-eval.md) records the acceptance
criteria, how the rows were chosen, the overlap and how much train shrank.

`predict` runs both slices into one predictions file. `score` scores exactly the slices the file predicts: each gets
its own block (strict metrics, Wilson intervals, SEMANTIC, raw and post-waiver unsafe misses, with row indexes into
that slice's file), and when there are two, a combined line follows. A predictions file from before the held-out
slice covers only the seen slice and prints what it printed before; a held-out-only file prints the held-out block.
A slice a file predicts at all must be predicted in full. `--compare` requires both files to cover the same slices
and prints the paired McNemar lines per slice and combined. Paths print exactly as given. `--strict-only` prints the
legacy strict block for the first slice the file covers (the seen slice when present).

## How this fits into dex

This folder is the training half of dex. It builds its prompts with `src/dex/prompt.py` and its lines with
`src/dex/table.py`, and `tests/test_prompt.py` compares the bytes of the prompts.

- `data/` is committed, so fine-tuning needs neither the validators nor the per-version CLI environments. Rebuild it
  with `python nl2sh.py build` after changing `tools/`, and commit the result with the change.
- `install:` in each tool config says how to install its CLI per OS. `python nl2sh.py installs` writes those to
  `src/dex/installs.json`, which dex ships and uses for its install hint when a CLI is missing
  (`TOOL_SPEC.md`, "Install commands").
- The per-version CLI environments live in `NL2SH_CACHE`, outside the repo.
- Install the training dependencies with `uv sync --extra train` (PyYAML and the fine-tuning stack).
- The generator is excluded from ruff and bandit in `pyproject.toml`: it shells out to the real CLIs on purpose, and
  it keeps its own style.

Context examples use the request keywords and context sources of dex 0.2 (`v02/context.py`) with synthetic local inputs. A sampled value
appears in an answer only when the request names it or the rendered context supplies it. The merge keeps one
command per prompt, using the first eligible part row in tool and part order.

`data/eval-pins.jsonl` is the ordered set of scored examples, including their original validation metadata.
Every merge emits those rows into eval and excludes their template intents and request text from train.
A pin's optional `alternates` and `safety_waivers` fields are validated and copied onto its eval row.
Removing a pin releases that intent’s rows into train unless another pin still holds the intent or request. To
change the eval set, edit the pins deliberately and rebuild. Run `python nl2sh.py build --merge-only` to rebuild
from the committed parts without invoking validators. The reproducibility test merges the committed parts
and pins into a temporary directory and compares both splits and the build report against the shipped files.

For an existing part, `python nl2sh.py build --refill --only TOOL[,TOOL...]` retains validated rows that
still fit the template and fills open slots with newly generated, validated examples. Sampled values must
still belong to the current sample or context pool. Eval pins are exempt from this sample check. Use
`setup-envs` to prepare pinned validators. Refill accepts Bash syntax checks for tools whose build supports
Bash alone. For tools with a native validator it requires the relevant parser evidence for new examples.
Per-version status tallies describe the most recent validation run, and retained rows carry their original
evidence.

Run `python nl2sh.py stats --write-readme` from this directory after a merge to regenerate the counts section.

## Quick development check

Keep `quick.jsonl` for development only. Never train on these requests or use them as a blind
test. From this directory, point `QUICK_TABLES` at the folder containing each selected tool’s
generated `TOOL.json` and matching collected `help/TOOL.json`.
Keep the tables, help and predictions outside git.

```sh
export QUICK_TABLES=/path/to/tables
python quick.py run MODEL.gguf /tmp/new.jsonl --tools rpk dbt
python quick.py score /tmp/new.jsonl --tools rpk dbt --before /tmp/old.jsonl
```

Omit `--tools` for all 250 rows. The original 100 use `--tools rpk dbt`. The next 150 use
`--tools helm airflow curl`. Scoring takes either all 250 answers or just the selected rows
in dataset order. Error numbers refer to the full dataset.

Rerun after changing weights, decoding or the prompt. Use `--structured` for the one-line
pilot format.

The pilot grammar raised quick from 76 to 79 and dev from 47 to 61 out of 100 each.
We removed it because 32 refusals became wrong commands, including unintended writes and deletes.

After table, builder or scoring changes, rescore saved answers in the same request
order (one JSON object with command, values and switches, full-line JSON string or null per row).
Both formats are compared after variable expansion. Help supplies flag names and hidden command
aliases with matching descriptions and parameters. Flag order and `--name=value` vs `--name value`
do not matter. Positionals and repeated values stay ordered. Unrequested flags count as errors,
even for defaults. A row can list additional valid answer objects under `accepted`.
Inspect fixes and regressions together. A few points on 100 examples are inconclusive.
Use the full evaluation for release decisions.
