# dex

[![CI](https://github.com/ychaparala/dex/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ychaparala/dex/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/dex-cli?label=PyPI)](https://pypi.org/project/dex-cli/)
[![Python](https://img.shields.io/pypi/pyversions/dex-cli?label=Python)](https://pypi.org/project/dex-cli/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/ychaparala/dex/blob/main/LICENSE)

Type what you want in plain English and get back one ready-to-edit shell command for the data engineering CLIs you
use every day. A tiny fine-tuned model ships with dex and runs on your machine: no network, no API key, no server
to set up.

```console
$ dex show the first 20 rows of sales.parquet
FILE=sales.parquet LIMIT=20 && duckdb -c "select * from '$FILE' limit $LIMIT"
```

The values you're likely to change come first, so you edit them and press Enter. Values dex can't know stay as
`<placeholders>` for you to fill in. dex never runs the command itself.

## Install

```sh
uv tool install dex-cli   # or: pipx install dex-cli
```

The package is `dex-cli`. The one called `dex` on PyPI is an unrelated project.

**Requirements:** macOS 13 or later, or Linux with glibc (x86-64 or arm64 on both), and Python 3.11 or later. The
install downloads the model, about 330 MB. After that, dex downloads nothing when it runs.

## Set up zsh

Add this to `~/.zshrc`, then open a new terminal:

```sh
eval "$(dex --init zsh)"
```

Or, with oh-my-zsh, clone this repo and link its `shell/zsh` as a plugin instead. From the clone:

```sh
ln -s "$PWD/shell/zsh" "${ZSH_CUSTOM:-$HOME/.oh-my-zsh/custom}/plugins/dex"   # then add dex to plugins=(...)
```

Now make a first request:

```sh
dex show the first 20 rows of sales.parquet
```

The command lands on your next prompt. Change `FILE` or `LIMIT` and press Enter to run it, or press Ctrl-C to drop it.
The first request is slower than the next ones, because it loads the model.

Without the zsh integration, in bash for example, dex prints the command and you copy it.

## Accuracy and limits

dex gets about a third of its test requests wrong. The model in dex-cli 0.2.0 gave a correct command for **85 of 128
held-out requests (66.41%, 95% interval 57.85% to 74.00%)**, by the report's semantic score. Those requests use new
values with kinds of command the model was trained on. The test doesn't measure other kinds of command.

- A wrong command can look plausible: the wrong tool, a flag that doesn't exist, or a value you never gave. Read
  every command before you run it.
- Some answers were flagged unsafe: three held-out rows and five of the 228 in a second set, whose commands mostly also
  appear in training. The report proposed four of the eight as materially dangerous: a delete with the wrong tool, a
  task clear on an invented DAG, an offset reset when the request was to read, and a `pg_restore --clean` with no
  database set. The maintainer accepted those four for this release only.
- dex warns about commands that look destructive, but the warnings don't catch everything. No warning doesn't mean a
  command is safe.

The [release report](https://github.com/ychaparala/dex/blob/main/training/results/release-c8f7c42.md) has every score
and each unsafe row.

## Use

- `dex <request>` puts the command on your next prompt, ready to edit.
- Or type the request on the command line and press **Ctrl-X Ctrl-D**: it is replaced by the command, with the
  cursor on the first `<placeholder>`. Set `DEX_KEY` before loading the integration to change the key, or to `''` for
  none.
- Requests with `> | ; ' " #` need quotes on the command line, or the key binding. `*` and `?` are fine.
- If a command looks destructive (deletes, drops, terminates, overwrites, resets offsets), dex prints it anyway,
  warns on stderr and exits with code 3. Read it before you press Enter.
- If the command isn't one dex was trained on, dex prints it anyway and warns on stderr: check it before you run it.
- Coming in the next release: if a destructive command differs from one dex was trained on only by a stray `$VALUE`
  after a flag that takes none, and only that one fits, dex prints the trained form and says on stderr what it removed.
- Coming in the next release: if the command expands a `$NAME` that it doesn't set and that isn't exported, dex says
  so in its "before you run it" hint on stderr.

```
dex [OPTIONS] REQUEST...

  --no-context    send no facts about the local environment (profiles, files)
  --show-prompt   print the prompt instead of generating
  -q, --quiet     no warnings on stderr
  --stop          stop the background model process
  --init zsh      print the shell integration
  -h, --help, --version
```

| Variable | Default | Meaning |
| --- | --- | --- |
| `DEX_MODEL` | the model from the `dex-model` package | a GGUF file to use instead |
| `DEX_IDLE` | `15` | minutes the model stays loaded after the last request; `0` loads it on every call |
| `DEX_THREADS` | performance or physical cores | inference threads |
| `DEX_KEY` | `^X^D` | the zsh key binding |
| `DEX_ASK` | set to `1` by the zsh `dex` function | lets dex ask to install a missing CLI |

To use another GGUF model, point dex at it:

```sh
export DEX_MODEL=~/models/dex.gguf
```

### When a CLI is missing

If the command needs a CLI you don't have, dex says how to install it on your OS and leaves the command as is:

```console
$ dex show the first 20 rows of sales.parquet
FILE=sales.parquet LIMIT=20 && duckdb -c "select * from '$FILE' limit $LIMIT"
dex: duckdb not found, install with: brew install duckdb
```

With the zsh integration, when the install needs no sudo (uv, pipx or Homebrew), dex first asks whether to install
it. On y it runs that install, then the command lands on your prompt. Enter, n or Ctrl-C skips it:

```console
$ dex show the first 20 rows of sales.parquet
dex: duckdb isn't installed. Install it with: brew install duckdb (Homebrew may update other packages)? [y/N]
```

## What it covers

Airflow and Astronomer, Databricks, Snowflake (`snow` and SnowSQL), Confluent, Kafka and Redpanda, AWS (S3, EMR,
Glue, Athena and more), Spark, DuckDB, dbt, curl, and about 25 more everyday data tools: kubectl, helm, gcloud, jq,
yq, psql, Trino and others. The full list, with counts, is in
[training/README.md](https://github.com/ychaparala/dex/blob/main/training/README.md). That list follows the main
branch, so it can name tools the published model doesn't know yet.

Coming in the next release that ships a new model: everyday file housekeeping in the working directory (find, du,
df).

## How it works

```
dex (standard library only, about 30 ms)              warm process (keeps the model loaded)
  gather local context: AWS profile, Snowflake
  connection, kubectl context, files here ...
  build the prompt ─────────── Unix socket ─────────►  generate with llama.cpp (xllamacpp)
  check the answer, run the denylist ◄────────────────
  print one line
```

dex reads a few facts about your environment (only for the tools your request mentions, from env vars and config
files, never by running programs) so the model fills in real values. The model runs in a background process that
starts on the first request and exits after 15 idle minutes, so later requests skip loading it. Details are in
[docs/architecture.md](https://github.com/ychaparala/dex/blob/main/docs/architecture.md).

## Develop

```sh
uv sync                   # Python 3.11+, the dev tools and an editable dex
uv run pre-commit install
uv run pytest             # tests need no model
```

[CONTRIBUTING.md](https://github.com/ychaparala/dex/blob/main/CONTRIBUTING.md) has the checks and conventions,
[docs/architecture.md](https://github.com/ychaparala/dex/blob/main/docs/architecture.md) how dex is built,
[docs/adding-a-tool.md](https://github.com/ychaparala/dex/blob/main/docs/adding-a-tool.md) how to teach dex a new CLI, and
[docs/training.md](https://github.com/ychaparala/dex/blob/main/docs/training.md) how the model is built. Changes in each
release are in [CHANGELOG.md](https://github.com/ychaparala/dex/blob/main/CHANGELOG.md).

## License

MIT, see [LICENSE](https://github.com/ychaparala/dex/blob/main/LICENSE). The model's weights are Apache-2.0, modified from
Qwen2.5-Coder-0.5B-Instruct (see [NOTICE](https://github.com/ychaparala/dex/blob/main/training/package/NOTICE)). The training
templates follow each CLI's own docs or source; the licenses of those sources are listed in
[training/README.md](https://github.com/ychaparala/dex/blob/main/training/README.md).
