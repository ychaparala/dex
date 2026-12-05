# Install dbt as dbt-oss

Status: approved by the maintainer with alternative 2, the dbt-oss offer (finding D7). Design review done (see
`review_log.md`, "Review of dbt-install"). Closes H8.

## Problem

When `dbt` is missing, the hint reads:

```console
dex: dbt not found, install with: uv tool install dbt-core --with dbt-<adapter>
```

The `<adapter>` placeholder can't be pasted as is (the shell reads `<` and `>` as redirection), and dex never offers
to run it (`install.py` `_user_level` refuses any command with `<`, review I4), so dbt is the one core Python CLI
without an install offer. dbt's install page now installs dbt v2 by default
(https://docs.getdbt.com/docs/local/install-dbt), and points users who need an Apache-2.0 licence to dbt OSS, which
it installs with `uv tool install dbt-oss` (https://docs.getdbt.com/docs/local/install-dbt-v2).

## Proposal

Two changes that ship together:

1. **Install table.** Replace dbt's `install` entry in `training/tools/dbt.yaml` and regenerate
   `src/dex/installs.json`:

   ```yaml
   install:
   - any: ["uv tool install dbt-oss"]
     docs: "https://docs.getdbt.com/docs/local/install-dbt"
     source: ["https://docs.getdbt.com/docs/local/install-dbt-v2", "https://pypi.org/project/dbt-oss/"]
   ```

   uv only: dbt documents uv for dbt-oss, and pipx is unverified (D4). Without uv the hint reads `... uv tool install
   dbt-oss (needs uv)` plus uv's own hint, as for other uv-installed CLIs.

2. **Training data stays compatible with v2.** dbt's commands are currently trained against dbt Core 1.x
   (`dbt.yaml` `version_note`). The one template that breaks on v2, `dbt.run.profiles_env`
   (`env DBT_PROFILES_DIR="$PROFILES_DIR" dbt run`, unsupported in v2), becomes `dbt run --profiles-dir
   "$PROFILES_DIR"`, which both versions accept. The "install dbt 1.x with pip" template stays, because its intents
   ask for 1.x. `version_note` is updated to say which versions each check covered. No model has been trained or
   published yet, so changing the data now costs no retraining (rule 9: the data and the first model ship together).

## What the user sees

```console
dex: dbt not found, install with: uv tool install dbt-oss
```

Under the zsh integration (`DEX_ASK=1`, terminals, uv's tool folder on `PATH`) dex now asks to run that command, as
it does for duckdb. dex never asked about dbt before. If the install fails (see below), dex reports it and the
suggested command still lands on the prompt, as `install-offer.md` describes.

The hint does not mention Postgres (see "Who this is wrong for", D2): the install table has no field for a note, and
adding one is a code and format change this note doesn't make.

## Side effects on the user's machine

Only after the user types y (rules 1 and 4), through uv at user level, with no root:

- **Download source.** PyPI publishes `dbt-oss` only as a ~5 KB source package (no wheels). Its build backend
  downloads a prebuilt platform wheel from dbt Labs' GitHub releases (`github.com/dbt-labs/dbt/releases`) and checks
  its SHA-256 against a manifest in the package. The maintainer has accepted this source. Other downloads: the build
  requirement `packaging>=24` and the runtime dependency `mashumaro[msgpack]>=3.14`, from PyPI.
- **Writes:** uv's tool environment for dbt-oss, a `dbt` link in uv's tool bin folder, and uv's cache (the downloaded
  wheel, also after a failed install). If the user's uv is set to download Python and no 3.10+ is available, uv also
  installs a managed Python.
- **Size:** the native wheel is large (the comparable proprietary `dbt` wheel is ~125 MB).

## When it fails

The offer checks the command and uv's tool folder, not the platform or the network (`install.py` `_user_level`), so
dex asks even where the install will fail:

- **Alpine / musl:** there is no musl wheel; the backend stops with "no prebuilt ... wheel".
- **Unsupported glibc:** Linux wheels need glibc 2.28+ (`manylinux_2_28`).
- **Offline:** with nothing cached the install fails. The backend retries the GitHub download up to four times with
  60-second timeouts and backoff, so a failure on a dead network can take a few minutes.

In each case uv prints its error and dex leaves the command on the prompt. dex adds no platform or network checks:
the second would be a network probe, against rule 4.

## Product rules touched

- **Rule 1:** the install still comes only from dex's table, after y, with no root, and is shown in full. New: the
  build fetches a binary from GitHub, not only PyPI.
- **Rule 3:** fixes H8; the hint has no placeholder.
- **Rule 4:** unchanged; the network use is uv's, after the user said yes.
- **Rule 9:** the dbt training change ships with this one, before the first model is trained.

## Who this is wrong for

- **Postgres users.** dbt v2 lists no Postgres adapter (https://docs.getdbt.com/docs/supported-data-platforms?version=2).
  A Postgres user without dbt is offered an engine that can't run their project; they need dbt Core v1 with
  `dbt-postgres`. dbt's install page, which the hint's `docs` entry points to, covers this.
- **v1 projects in an inactive venv.** dex hints only when `dbt` isn't on `PATH`. A user whose v1 lives in a venv they
  haven't activated is offered a global v2, which parses projects more strictly.
- **Clash with another `dbt`.** `dbt-oss`, `dbt` and `dbt-core` all provide a `dbt` executable. dex only hints when no
  `dbt` is on `PATH`, so it never offers over an existing install.

## Alternatives

1. **Docs link only** (`docs:` with no command; D7). The hint becomes `dbt not found, see
   https://docs.getdbt.com/docs/local/install-dbt to install it`. No offer, no engine chosen for the user, no
   placeholder, smallest change, and it already works in `install.py`. Cost: one more step for every new dbt user,
   while every other core Python CLI gets an offer.
2. **dbt-oss offer (this note).** No placeholder, offerable, open-source licence, matches dbt's current docs. Costs:
   GitHub download, no Postgres, a training template change.
3. **Proprietary `dbt`.** Proprietary licence and a download from dbt Labs' CDN; worse on both counts.
4. **Keep dbt Core v1 with an adapter spelled out** (`--with dbt-postgres`). Offerable and PyPI-only, but it guesses
   the user's warehouse and is wrong for most Snowflake, BigQuery and Databricks users.
5. **Both, labelled v1/v2.** New install-table fields, new hint wording and a rule for which to offer. Not the
   smallest complete change.

The real choice is between 1 and 2. 2 gives new dbt users a one-keystroke install that works for Snowflake,
BigQuery, Databricks, Redshift, DuckDB, ClickHouse and Spark; 1 never installs the wrong engine.

## Verification

Done in the implementation (PR #14): `uv tool install dbt-oss` with throwaway `UV_TOOL_DIR`, `UV_TOOL_BIN_DIR` and
`UV_CACHE_DIR` on Linux aarch64 (glibc 2.41) installed dbt-oss 2.0.15 in 7.3 s; `dbt --version` and `dbt run --help`
(which lists `--profiles-dir`) work. Not run on macOS. The other dbt templates are parser-checked against dbt Core 1.x
only, not v2.

## Changes

- `training/tools/dbt.yaml`: the `install` entry, the `dbt.run.profiles_env` body, `version_note`.
- `training/data/`: regenerated by the generator (only dbt pairs change).
- `src/dex/installs.json`: regenerated with `python training/nl2sh.py installs`, never hand-edited.
- `tests/test_install.py`: the old dbt `_user_level` case becomes `uv tool install dbt-oss` (offerable when uv's
  tool folder is on `PATH`).
- `docs/designs/install-offer.md`: the dbt placeholder example becomes a generic `<placeholder>` example.
- `review_log.md`: H8 resolved by this note.
