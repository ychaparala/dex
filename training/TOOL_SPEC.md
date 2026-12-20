# Tool config spec (tools/<name>.yaml)

One YAML file per CLI in `tools/`. The generator (`nl2sh.py build`) reads every file, expands templates into training
pairs, validates them, and writes train/eval JSONL. Add a CLI = add one file here (scaffold: `python nl2sh.py add-tool <name>`).

The target model is tiny (Qwen2.5-Coder-0.5B or smaller), so: favour common, everyday commands over rare flags; keep each
command short (ideally under ~150 characters before values, hard limit 300); one consistent style.

## File layout
```yaml
tool: duckdb                 # file name without .yaml
binaries: [duckdb]           # CLI binaries this file covers
category: databases          # orchestration|cloud|warehouses|databases|streaming|compute|ingestion|infra|files|http|setup
priority: core               # core (user's main stack, weighted up) or standard
target_pairs: 250            # rough number of training pairs wanted after expansion (core 200-400, standard 60-150)
version_note: "DuckDB 1.x CLI"   # which major version the syntax targets
versions:                    # optional: pinned versions to validate against, newest (current) first
  - {version: "1.4.1", install: "pip:duckdb==1.4.1"}           # pip:<pkgs> [python: "3.12", constraints: <url>]
  - {version: "1.1.3", install: "go:github.com/org/repo@v1.1.3 (subdir ./cmd/x CGO)"}   # or go:<repo>@<tag>
install:                     # optional: how dex installs a missing CLI (see "Install commands" below)
  - macos: [brew install duckdb]
    linux: [brew install duckdb]
    docs: https://duckdb.org/docs/2.0/installation.html    # optional: the install page, for an OS with no command
    source: [https://github.com/Homebrew/homebrew-core/blob/HEAD/Formula/d/duckdb.rb]
sources:                     # every doc page / repo file you checked syntax against
  - url: https://duckdb.org/docs/stable/clients/cli/arguments
    license: "MIT (duckdb/duckdb-web repo)"   # license of that doc as stated by the vendor/repo, or "vendor docs, all rights reserved; facts only"
destructive_patterns:        # Python regexes; any match marks a pair destructive (in addition to the per-template flag)
  - '(?i)\bdrop\s+(table|view|schema|database)\b'
templates:
  - id: duckdb.parquet.head            # unique across the repo, dotted, starts with the tool name
    group: files                        # short sub-area
    intents:                            # 4-6 requests a data engineer would type, all meaning the same command
      - show the first {LIMIT} rows of {FILE}
      - peek at a parquet file
      - quickly read a parquet file with duckdb
      - what's in this parquet, first few rows
      - preview parquet data in the terminal
    vars:                               # editable values, in the order they appear at the start of the line
      - {name: FILE, default: data.parquet, samples: [sales_2025.parquet, events.parquet], ctx: local_file}
      - {name: LIMIT, default: "20", samples: ["5", "50", "100"]}
    body: duckdb -c "select * from '$FILE' limit $LIMIT" | less -S
    destructive: false
    source: https://duckdb.org/docs/stable/clients/cli/arguments
    verified: docs                      # help | source | docs
    versions: ">=1.1"                   # optional: only valid on these pinned versions (e.g. "<3.0", ">=1.10,<2")
```

## Rules for templates
- intents: vary them — imperative, question, terse, with and without the tool name, casual. Lowercase is fine. An intent
  MAY mention a var as {VAR}; the generator fills a sample value and uses the same value in the command. At least one
  intent per template mentions no vars. Never mention a var that is not in `vars`.
- vars: every value a user would edit goes here and is referenced in body as "$VAR" (double-quote where splitting
  matters; inside a double-quoted SQL string use '$VAR' or $VAR as the SQL needs). `default` is what a request that
  doesn't name the value gets, so it is an angle-bracket placeholder named after the var (<cluster-id>, <bucket>,
  <job-id>, lowercase-kebab, also inside a URI: s3://<bucket>/<script>) unless it is a conventional value: a number or
  version, default/DEFAULT, localhost or 127.0.0.1 with or without a port, or a loopback URL. A Kubernetes namespace is
  always <namespace>. Set `keep_default: true` only for a value the CLI documents as its standard one (the postgres
  user, Athena's primary workgroup) or an enum the template is about (STATE=FAILED in "list failed steps"); lint
  rejects any other default. `samples`: 2-4 realistic fake values. `ctx` only when the value can come from the user's environment
  at runtime, one of: aws_profile, aws_region, local_file, databricks_profile,
  snowflake_connection, kafka_bootstrap, k8s_namespace, k8s_context, gcp_project, dbt_target,
  airflow_dag. Tag every var that a source's fact fills: an untagged PROFILE, REGION, CONN, BOOTSTRAP, NAMESPACE,
  CONTEXT, PROJECT, TARGET or DAG_ID still keeps that source's background lines off the template. Use at most 4
  vars per template. `kind` overrides how the body uses the value, which decides what a structured answer may put there:
  shell (a whole argument), query (a whole SQL argument), name (part of a longer word), path (an s3:// key or a glob),
  segment (one part of a URL, or a bucket), run_id (a segment with `:` and `+`), jq (a path from its dot), field (the
  rest of one), file (a whole `'$VAR'` SQL string), string (a whole `\"$VAR\"`) or number. `nl2sh.py table` derives it,
  so set it only where that is wrong.
- body: one line of valid bash; no assignments (the generator writes `VAR1=... VAR2=... && body`). Fixed values stay
  inline. Pipes welcome where natural (| jq, | head, | less -S, | column -t, | sort | uniq -c, xargs) — about a quarter
  of templates. No sudo except package installs that need it.
- destructive: true for delete, drop, truncate, terminate, kill, overwrite, purge, destroy, uninstall, reset offsets,
  force operations that lose data or resources.
- structured: optional, and when set it must be `false` (lint). A `structured: false` template is a free-text
  template: a command for a request the structured vocabulary leaves out (ordinary shell utilities, git), or one whose
  value is a fragment of other code that no `kind` can hold to its blank. It trains in free-text form only and is never
  given a template id in the structured table (docs/designs/structured-output.md).
  Everything else about it follows these rules. Its requests must stay clear of `data/eval-uncovered.jsonl`; lint and
  the merge's leak check enforce that.
- Setup belongs in each tool's own file: installing the CLI (official method), configuring auth / profiles /
  connections, env vars, checking version, first login.
- Secrets only via env vars ("$DATABRICKS_TOKEN") or placeholders. No real account ids, keys, emails or hostnames —
  use example.com / placeholders.
- Write intents in your own words. Don't copy doc prose; command syntax is fact and fine to reproduce.

## Phrasings
- About 9 intents per template, so no template is trained far more than its neighbours. Each template's row budget
  is its even share of `target_pairs`, but never less than one row per intent plus `EXTRA_ROWS`: `EXTRA_ROWS` is a
  floor, not an exact count of extra rows. The generator fills the budget with one row per intent, then context and
  resampled-value rows. Eval pins are generated on top and don't count against it.
- Background context: dex adds a source's lines whenever a request's words select it, used or not. So a share of
  plain and resampled rows (`BACKGROUND_SHARE`: half for files, a third for most sources, a tenth for kafka and
  dbt, which need an env var) get the lines of a source their request selects, with the answer unchanged. A source
  whose fact an unrequested var would take is left off (context rows teach copying it), and an eval pin's own
  prompt stays bare. `eval-background.jsonl` and `eval-heldout-background.jsonl` repeat each eval row that selects
  such a source with its lines added, facts that copy into nothing; `score` pairs them with their slice by eval row.
- Mix the styles in each template: a terse or flag-style form, a question, an "i need ..." form, a contrast with the
  look-alike command ("X, not Y") and a situational one ("the job is stuck, cancel it").
- Name the CLI where tools compete (kafka scripts, kcat, rpk and confluent; snowsql and snow; the REST API through
  curl and the tool's own CLI), at least in the terse and contrast forms. A short contrast that names no tool
  ("list, don't describe") reads the same for every CLI, so keep those rare.
- Append new intents at the end of the list. Eval pins point at intent positions.
- Keep new intents well away from eval requests: none should share half its words with one. `lint` fails when a row
  an intent generates shares half its words (word-set Jaccard >= 0.5) with a held-out request of the same tool, since
  `merge` would drop that row from train. The held-out pin's own intent is exempt: it is held out whole. Older intents
  whose rows are already in the committed parts are listed in `NEAR_DUPLICATE_GRANDFATHERED`, each with the held-out
  request it collided with, until the next full rebuild rewords them. The check covers word overlap only: a row with a
  held-out pin's template and values is still dropped at merge however it is worded.

## The preferred command
When several commands answer a request, the body is the preferred one. Its correct alternatives belong in the eval
row's `alternates`, so they still score as right. In order:
1. One process beats a pipeline: use the CLI's own filter, sort or limit flag over `| head`, `| grep` or `| jq`.
2. Ask the tool for the shape you need (`--output json`, `--query`, `--format csv`) instead of parsing a table; no
   `cat file |` into a tool that reads files, and no trailing `| jq .` just to pretty-print.
3. Read-only unless asked: list, describe and dry-run forms come before anything that changes state.
4. No cap or pager the request didn't ask for. When a cap is the point, it goes up front as a var (`LIMIT=`).
5. One spelling per flag across a tool's templates (`head -n N`, not `head -N`).
6. Fewest moving parts: no flag that repeats the CLI's default unless the request names it.
7. Quote every `$VAR`; pass values into SQL and jq through variables or `--arg`, not by splicing.

## Versions
- `versions:` lists the CLI versions the build checks every template against. Each one gets its own environment under
  `$NL2SH_CACHE/envs/<tool>-<version>/bin` (`python nl2sh.py setup-envs --only <tool>` makes it: pip installs into a
  venv, `go:` clones the official tag and runs `go build`). Without `versions:` the build uses whatever is on PATH.
- A template without a `versions:` spec is kept if it parses on at least one pinned version, and its pairs are tagged
  with the versions it parsed on (`meta.valid_versions`). With a spec, it must parse on every pinned version the spec
  covers, or it is dropped and the build prints why.
- Version applicability stays in validation metadata. The prompt follows the runtime context sources.
- New release: `python nl2sh.py refresh <tool> --version X [--install SPEC]` adds it at the top of `versions:`, builds
  its environment, snapshots its command and flag tree, diffs that against the previous snapshot, re-hashes the doc pages
  in `sources:`, and rebuilds only that tool.

- For a cobra CLI whose license allows reusing its help text (`EXAMPLE_LICENSES` in `nl2sh.py`, argo for now),
  `snapshot` also saves each command's `Examples:` section to `snapshots/<tool>/<version>.examples.json`, with that
  license. Turn an example into a template like any other source: keep the command syntax, write your own phrasings,
  and list the source and its license under `sources:`.

## Install commands
- `install:` tells dex how to put a missing CLI on PATH. When a command dex suggests uses a binary that isn't
  installed, dex prints the command unchanged and a hint on stderr (`duckdb not found, install with: brew install
  duckdb`). dex runs nothing.
- Each entry has commands under `macos`, `linux` and `any` (any OS, for Python packages: `uv tool install`, then
  `pipx install`), each a list in order of preference, and the `source` pages they come from (the vendor's install
  docs, or the Homebrew formula). The hint gives the first command for the OS, then for any OS, whose own programs
  (`brew`, `uv`, `curl`, `sudo` ...) are installed; with none, the first command and what it needs.
- `binaries` limits an entry to some of the file's binaries; without it, the entry covers them all. One file owns a
  binary's install commands (aws: `aws-core.yaml`); `lint` fails if two files install a binary differently.
- Package managers only: `brew`, `apt-get`, `snap`, `uv tool`, `pipx`. No downloaded script or installer
  (`curl ... | sh`), and no `-y`, so the user still confirms. Where the vendor's script is the only way for an OS, leave
  that OS out and set `docs:` to the install page: the hint then says `see <docs> to install it`. apt hints say
  "on Debian/Ubuntu".
- `installers.yaml` holds the same kind of entries for the installers themselves (uv, pipx, brew). When the
  chosen command needs one that is missing, dex prints its hint on the next line.
- Only commands that leave the CLI on PATH in the same shell, so dex's command works right after. A tarball unpacked in
  the working directory, or an installer that asks you to edit PATH, doesn't count: leave that OS out.
- After a change, run `python nl2sh.py installs`. It writes `../src/dex/installs.json`, which dex ships, and
  `tests/test_training.py` fails until it matches the configs.
