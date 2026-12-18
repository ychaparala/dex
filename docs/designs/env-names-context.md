# Tell the model which credential variables are set

Status: draft. Not yet reviewed. Needs a fresh-context review (`review_log.md`) and the maintainer's decision before
anything is built. The recommendation is **no-go for run 7**: names change the right answer on too few requests to
justify a contract change, and the requests they do change are better served by a data fix now and by value context
later (see "Recommendation"). Nothing here changes dex's code, the prompt or the training data.

## Problem

dex's context lines (`src/dex/context.py`) carry a few *values* that a request's keywords select: the AWS profile and
region, the Databricks profile, the Snowflake connection, the Kafka bootstrap server, the kube context and namespace,
the GCP project, the dbt target, Airflow DAG names and working-directory files. The model never learns which
environment variables are *set*.

The idea: credentials come from the user's environment, so if the model knew that `DATABRICKS_HOST` and
`DATABRICKS_TOKEN` are set, it could reference `"$DATABRICKS_TOKEN"` rather than invent a placeholder or a value. dex
would pass **names only, never values**.

What exists today:

- `cli.py:342` reads `set(os.environ)`, but only so the unset-variable hint doesn't name a variable the user has
  exported (`cli.py:342-345`, `parse.unset_references` at `parse.py:186`).
- `safety.check(..., os.environ)` flags an assigned name that is already set in the environment
  (`safety.py:1036-1039`).
- `ENV_NAMES` (`training/nl2sh.py:95-106`) lists the 24 names a body may expand without setting them first:
  `HOME`, `PWD` and 22 credentials. `unset_values` (`nl2sh.py:361`) also accepts credential-shaped prefixes
  (`AWS_`, `DATABRICKS_`, `SNOWFLAKE_` …) and suffixes (`_TOKEN`, `_SECRET`, `_PASSWORD` …).
- The closest notes are `background-context.md` (train with the context lines dex adds) and
  `installed-clis-context.md` (rejected a context line of installed CLIs because it needed a prompt change).

### What answer changes when a name is present

This is the crux. Measured on `training/data/` at `main` b48d419 by counting answers that expand an `ENV_NAMES` name
the head doesn't assign: **298 of 11,417 train rows, 5 of 228 seen and 3 of 128 held-out eval rows.** (The 285 in
the `ENV_NAMES` comment predates the current build; 11 of the 298 are `$PWD` in `docker.run.mount_cwd`.)

| Tool | Train rows | Names expanded |
| --- | ---: | --- |
| curl (REST calls to Airflow, Databricks, Snowflake, Confluent, schema registry, generic bearer) | 190 | `AIRFLOW_TOKEN`, `AIRFLOW_USER`/`_PASSWORD`, `DATABRICKS_HOST`/`_TOKEN`, `SNOWFLAKE_JWT`, `SNOWFLAKE_OAUTH_TOKEN`, `CONFLUENT_API_KEY`/`_SECRET`, `SR_API_KEY`/`_SECRET`, `API_TOKEN` |
| docker | 22 | `PGPASSWORD`, `PWD` |
| astro | 19 | `ASTRO_API_TOKEN`, `API_KEY` |
| airflow, kcat, kubectl | 11 each | `DB_PASSWORD`, `KAFKA_API_KEY`/`_SECRET`, `API_KEY` |
| airbyte, prefect, confluent, azure | 9, 9, 8, 8 | `NEW_AIRBYTE_PASSWORD`, `PREFECT_API_KEY`, `CONFLUENT_API_SECRET`, `AZURE_CLIENT_ID`/`_SECRET` |

They come from 31 templates, and in every one the body already expands the credential. So for all 298 rows the
right answer is **the same with the name set and with it unset**:

| Request (train or eval) | Answer today | With the name set | With it unset |
| --- | --- | --- | --- |
| "list databricks jobs with their ids using the api" | `curl -sS "$DATABRICKS_HOST/api/2.2/jobs/list?limit=100" -H "Authorization: Bearer $DATABRICKS_TOKEN" \| jq …` | same | same; dex already says "set $DATABRICKS_HOST and $DATABRICKS_TOKEN before you run it" (`cli.py:342-345`) |
| "connect the cli to prefect cloud" | `prefect cloud login --key "$PREFECT_API_KEY"` | same | same; a `KEY=<api-key>` placeholder would put the secret in the line and the shell history, which `ENV_NAMES` exists to avoid |
| "curl post dagRuns daily_sales_etl" | `AIRFLOW_URL=http://localhost:8080 DAG_ID=daily_sales_etl && curl -sS -X POST … -H "Authorization: Bearer $AIRFLOW_TOKEN" …` | same | same |
| "az login --service-principal" | `TENANT_ID=<tenant-id> && az login --service-principal --username "$AZURE_CLIENT_ID" --password "$AZURE_CLIENT_SECRET" --tenant "$TENANT_ID"` | same | same |
| "read with kcat from a cluster that requires username and password" | `… -X sasl.username="$KAFKA_API_KEY" -X sasl.password="$KAFKA_API_SECRET" …` | same | same |

The answers that **do** change fall in three small groups, none of them about credentials:

1. **Choosing an auth variant.** "submit a sql statement to snowflake over rest" has a JWT template and an OAuth
   template. With only `SNOWFLAKE_OAUTH_TOKEN` set, the OAuth body is the accurate one; today the model picks JWT.
   14 of the 31 Snowflake REST train rows name no auth kind. No other template family has this shape.
2. **Connection settings a CLI reads itself.** "what does public.users look like" gives
   `PG_URI='postgresql://<user>@<host>:5432/<db>' TABLE=public.users && psql "$PG_URI" -c "\d+ $TABLE"`. With libpq's
   `PGHOST`, `PGUSER` and `PGDATABASE` set, the accurate answer is `TABLE=public.users && psql -c "\d+ $TABLE"`.
   Similar: `databricks auth login --host "$DATABRICKS_HOST"` in place of `WORKSPACE_HOST='https://<workspace>…'`.
   Rows whose head sets such a value: psql 185 and duckdb 18 (`PG_URI` 154, `PG_HOST` 42, `PG_USER` 31, `PG_DB`
   39 between them), databricks `WORKSPACE_HOST` 32; 4 seen and 2 held-out eval rows. These are *values*, not secrets.
3. **A head that overwrites the user's own variable.** All 9 mysql templates (118 train rows, 2 seen eval rows)
   assign `MYSQL_HOST=localhost`, a name the mysql client reads. For a user who has `MYSQL_HOST` exported, today's
   answer silently points the command at localhost, and dex prints "warning: this looks destructive (overwrites
   $MYSQL_HOST)" with exit 3. Checked at b48d419:

   ```text
   safety.check("MYSQL_HOST=localhost … && mysql -h \"$MYSQL_HOST\" …", ["MYSQL_HOST", …], {})                        -> []
   safety.check(same line, same names, {"MYSQL_HOST": "db.internal"})                                                    -> ['overwrites $MYSQL_HOST']
   ```

   This is a real bug, but it is fixed by renaming the head variable in the data (it keeps the format), not by a
   names line.

**Run 6 seed 1's unset-variable rows** (seen 92, 219, 227, held-out 126, `training/results/eval-dex-engine-seed1.md`)
were not checked against predictions: run 6's prediction files live on the maintainer's machine and are not in this
session or `/mnt/project-files`. Their references (zero-based rows) are `curl -sSL -C - -O "$URL"` (seen 92),
`spark-submit --master "$K8S_API" …` (seen 219), `yq eval-all '. as $item ireduce …'` (seen 227) and
`yq "del($YAML_PATH)" …` (held-out 126). None expands a credential or any environment name, so whatever name the
model left unset there, the right answer sets it in the head; a names line can't make a correct answer expand it. If
anything, a names line risks teaching the model that an unassigned expansion is fine.

**Go or no-go.** Names would change the right answer on group 1 (14 train rows) and, if the line also carried
connection names, group 2 (235 train rows). Group 3 needs a data fix either way. No credential answer changes. That
is not enough to justify a rule 9 contract change in run 7, the same run as structured output (#119). **No-go for
run 7; drop it or revisit in 0.4 as value context.** The rest of this note says how it would be built if the
maintainer wants it anyway, so the review can judge the design and not just the recommendation.

## What the user sees

If built: nothing new on stdout or stderr. On requests whose keywords select a source, the prompt gains one line such
as `Environment has: DATABRICKS_HOST DATABRICKS_TOKEN`, and `--show-prompt` prints it. Variable values are never read
into the prompt. No side effect on the user's machine: dex reads `os.environ`, which it already does, and runs
nothing.

## Design (if built)

### Which names

| Option | Names it can send | Problem |
| --- | --- | --- |
| Every set name | Everything in `env` | Long (often 50–150 names), almost all irrelevant, and a name can reveal something private (`ACME_CLIENT_SFTP_PASSWORD` names a client). It also invites the worst failure: a generic "call this URL with my token" picking `GITHUB_TOKEN` and sending it to some other host. |
| Credential-shaped names (the scorer's rule, `nl2sh.py:361-366`) | Any `AWS_`/`DATABRICKS_`/… prefix or `_TOKEN`/`_KEY`/… suffix | Same privacy and wrong-host risk, smaller list. The rule was written to *excuse* unset references in scoring, not to choose what to send. |
| **Allowlist per source (recommended if built)** | Only names from a fixed table, sent when the source's keywords select it, the same way `context.wanted()` selects sources | A user's own names (`MY_DBX_TOKEN`) are invisible. That is the point: the model only sees names training taught it to use. |

The allowlist is `ENV_NAMES` (minus `HOME` and `PWD`, which are always set) plus the names `context.py` already reads,
grouped by source: `databricks` → `DATABRICKS_HOST`, `DATABRICKS_TOKEN`; `snowflake` → `SNOWFLAKE_JWT`,
`SNOWFLAKE_OAUTH_TOKEN`; `kafka` → `KAFKA_API_KEY`, `KAFKA_API_SECRET`, `CONFLUENT_API_KEY`, `CONFLUENT_API_SECRET`,
`SR_API_KEY`, `SR_API_SECRET`; `airflow` → `AIRFLOW_TOKEN`, `AIRFLOW_USER`, `AIRFLOW_PASSWORD`, `ASTRO_API_TOKEN`;
and so on. Connection names (`PGHOST`, `PGUSER`, `PGDATABASE`, `MYSQL_HOST`) would need a new `postgres` and `mysql`
source, since no source covers them today.

At most 6 names per line, each matching `[A-Z][A-Z0-9_]{0,63}`, sorted, so the line is at most about 400 characters
and in practice 2–4 names, an estimated 10–30 tokens (not measured; no tokenizer is available offline here). That
sits well inside the 512-token training length (`finetune.py:103`, p99 prompt plus answer 149 today) and
`CONTEXT_TOKENS` 1024 (`engine.py:19`).

### The line

`Environment has: DATABRICKS_HOST DATABRICKS_TOKEN`, one line, after all value lines and before the blank line that
precedes `<request>` (`prompt.user`, `prompt.py:25-37`). Last, because `gather` emits lines in source order
(`context.py:338-344`) and a single names line across sources keeps the count bounded. Names pass a name rule rather
than `_ok`: `_SAFE` (`context.py:28`) already admits `A-Z0-9_`, and the 64-character cap applies per name. An empty
allowlist hit writes no line.

### Privacy and rules 4 and 5

- dex reads `os.environ` keys only, never runs anything, and never touches the network (rules 4 and 5 unchanged).
- Values are never read into the prompt. The allowlist means only names dex ships in its own table can appear, so a
  private project or client name in a variable can't reach the prompt.
- `--show-prompt` prints the names line, so the user can see exactly which names were sent.
- **The warm process is not a problem.** Context is gathered in the short-lived `dex` process started from the
  current shell (`cli.py:303-308`), rendered into the prompt text there (`cli.py:309`), and sent as a finished string;
  the warm server only runs `engine.complete` on `request["prompt"]` (`server.py:53-57`). The names would come from
  the current shell's `os.environ` the same way, so a server started from an older shell never sees, caches or
  reuses them. No protocol change is needed.

### Training data (rule 9)

- **Paired rows.** Each template that expands an allowlisted name gets rows with and without the names line. Where a
  name doesn't change the answer (all 31 credential templates), both rows have today's answer, so the model doesn't
  learn that the line *causes* a variable. Where it does (Snowflake auth variants; psql and databricks host if
  connection names are in), the line selects the variant and the plain row keeps today's placeholder answer.
- **Shares.** About 30% of a template's rows carry the line, matching `BACKGROUND_SHARE` for the sources involved
  (`nl2sh.py:136`); background rows (a names line the answer doesn't use) for any template whose request selects a
  source with allowlisted names, at the same share, so the model learns to ignore the line. That is roughly 300
  credential rows plus a background share of the ~1,400 rows that select those sources; no new budget, since
  `background-context.md` showed the facts can ride on existing rows.
- **Generation.** A new `CTX` kind (`env_names`, `nl2sh.py:108`) whose facts are name lists, rendered by
  `render_context` through the real `context.py` code as the other sources are, and drawn in `expand_template`
  (`nl2sh.py:556`).
- **Lint.** A body may expand an allowlisted name only if the row's names line lists it *or* the template is one of
  today's credential templates (whose answer is the same either way); a body that drops a head value in favour of an
  environment name must have that name in the row's line. Checked in `lint` and in the row-level checks next to
  `hidden_values` (`nl2sh.py:529`).

### Structured output (#119)

Under #119, values are JSON strings that dex quotes as literals, so a value of `$DATABRICKS_TOKEN` would render as the
literal `'$DATABRICKS_TOKEN'`, not an expansion. That is fine, because environment references already live in
template bodies: all 31 credential templates expand the name in the body, and #119 keeps bodies byte for byte. A
names line could then only steer the *template pick* (Snowflake OAuth vs JWT; a new "psql using PG* variables"
variant beside the URI one). A separate "env reference" slot kind isn't needed and would reopen the quoting surface
#119 closes.

Both changes in one run would make a regression hard to attribute. An ablation (one run 7 candidate without names
lines) costs one more training run per seed; the release-23c610f seeds took about 71 minutes from launch through the
Jetson smoke (`training/results/release-23c610f-seeds.md:283`), so it is affordable, but it doubles the candidates
to score blind on the uncovered benchmark. With so few answers that change, the ablation would most likely show
nothing either way.

## Measurement and acceptance (if built)

- **A paired held-out slice:** every eval row whose template expands an allowlisted name, plus the Snowflake and psql
  rows, each with and without the names line, held out from training with its paraphrases (`heldout_near_duplicates`,
  `check_no_leak`). Today that is 8 credential rows plus 6 connection rows, too few to detect anything: the
  slice would need new held-out rows first.
- **Metrics:** semantic score on the paired slice and on held-out and the uncovered benchmark; unset-variable counts;
  invented-credential counts (a credential-shaped name in a head, or a literal token); the unsafe rows with their
  dispositions.
- **Ships only if** held-out semantic, the uncovered benchmark (Work A) and safety are not lower than the candidate
  without the line, under the paired exact McNemar the release gates already use.

## Product rules touched

- **5 (context is read, never run):** unchanged; reading `os.environ` keys runs nothing.
- **9 (the prompt is a contract):** a new context line, so a full data rebuild in the same change.
- **2 and 3:** unchanged for credentials. Dropping a head value in favour of a set connection variable would move a
  value the user might change out of the head; that is why connection settings are better sent as values.
- **7 (fast startup):** `os.environ` is already imported; no new import.

## Alternatives

1. **No change (recommended).** Credential answers already reference the conventional variable, and the
   unset-variable hint on stderr tells the user what to export. Costs nothing and adds no contract change to run 7.
2. **Fix group 3 now as a data fix.** Rename the mysql head variable (for example `DB_HOST`) so a template never
   assigns a name the mysql client reads, and add a lint check that a head variable isn't a name the tool itself
   reads (`MYSQL_HOST`, `PGHOST` …). It keeps the format, so AGENTS.md's data-fix exception applies; worth doing
   whatever is decided here.
3. **Value context for connection settings, in 0.4.** A `postgres` source that reads `PGHOST`, `PGUSER` and
   `PGDATABASE` *values* (as `kafka()` reads `KAFKA_BOOTSTRAP_SERVERS`), so the model fills `PG_HOST=db.internal`
   instead of a placeholder. Covers group 2 without dropping values from the head, and fits #119's JSON value slots
   with no new template variants. Hostnames are not secrets, and `_ok` already bounds them.
4. **Names for an allowlist only** (this note's design if built). Bounded and private, but changes only group 1 and,
   with connection names, group 2.
5. **All set names.** Rejected: prompt length, privacy, and the wrong-host credential risk above.
6. **Teach the model to always reference the conventional variable, no context line.** It already does: every
   credential template expands its name in the body. Nothing to add.
7. **Defer to 0.4.** Same as 1 for run 7, keeping the option open once #119 has shipped and can be measured alone.

Alternative 1, with 2 as a separate data fix and 3 as the 0.4 follow-up, wins: it fixes the one real bug, keeps run
7 to one contract change, and puts connection settings in the form (values) that the current prompt and #119 both
already handle.

## Known limits

- The counts are from b48d419's build. A rebuild with Work A's free-text templates adds rows but no credential
  templates.
- Run 6's unset-variable predictions were not read (see "What answer changes").
- Which variables a CLI reads (libpq's `PG*`, the mysql client's `MYSQL_HOST`, the Databricks CLI's
  `DATABRICKS_HOST`) is from each tool's documentation, not re-checked against a binary here.
- Token counts for the names line are estimates.

## Code it touches (if built; proposal only)

- `src/dex/context.py`: the allowlist per source and the names line in `gather`; new `postgres`/`mysql` sources if
  connection names are in.
- `src/dex/prompt.py`: no format change (the line is a context line), but its docstring and `tests/test_prompt.py`.
- `src/dex/cli.py`: none; the warm path already gets the finished prompt.
- `training/nl2sh.py`: the `env_names` `CTX` kind, `render_context`, `expand_template`, the paired eval slice and
  its loader in `predict`/`score`, the lint rule.
- Tests: `tests/test_context.py` (allowlist, cap, name rule, no values), `tests/test_prompt.py`, the request-path
  import test (no new import), and the generator's lint test.

## Open questions for the maintainer

1. Do you agree with no-go for run 7? If yes, should this note be closed as declined, or kept as a 0.4 draft?
2. Should the `MYSQL_HOST` collision (alternative 2) go in as a data fix before run 7 trains, so run 7's data has it?
3. Is a `postgres` value source (alternative 3) wanted for 0.4, as its own note?
