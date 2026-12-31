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

**Requirements:** macOS 13 or later, or Linux with glibc 2.17 or later (x86-64 or arm64 on both), and Python 3.11 or
later. The install downloads the model, about 330 MB; after that it runs locally and needs no further downloads. Some
Linux systems also need the OpenMP library, `libgomp.so.1`. If it's missing, dex tells you.

## Set up zsh

Add this to `~/.zshrc`, then open a new terminal:

```sh
eval "$(dex --init zsh)"
```

Or, with oh-my-zsh, clone this repo and link its `shell/zsh` as a plugin instead. From the clone:

```sh
ln -s "$PWD/shell/zsh" "${ZSH_CUSTOM:-$HOME/.oh-my-zsh/custom}/plugins/dex"   # then add dex to plugins=(...)
```

Now make a first request, with a Parquet file of your own in place of `sales.parquet`:

```sh
dex show the first 20 rows of sales.parquet
```

The command lands on your next prompt. Change `FILE` or `LIMIT` and press Enter to run it, or press Ctrl-C to drop it.
The first request is slower than the next ones, because it loads the model.

Without the zsh integration, in bash for example, dex prints the command and you copy it.

## Accuracy and limits

dex can only print commands and options that the CLI really has, but it can still pick the wrong one, and it says
"I've got nothing for that one" when a request is unclear or needs more than one command. So there are no pipes,
redirects or combined commands. **Read every command before you run it.** A wrong command can look convincing, and dex's
warnings can miss a dangerous one.

The model in dex-cli 0.3.0 gave a correct answer to **531 of 820 new test requests (64.8%, 95% confidence interval 61.4%
to 68.0%)**, so about one in three was wrong. Of the 289 wrong ones, 171 gave no command at all.

**31 answers (3.8%) were harmful:** run as printed, they would have changed or deleted something the request didn't ask
for. dex printed its warning with only 12 of them. This is above the project's own limit of 1%, and the maintainer
accepted it for this release.

Accuracy differs by tool. `duckdb`, `rpk` and Airbyte's `abctl` did best, with 19 of 20 right. `docker` and `kubectl` had
7, `az` and `bq` 8. The [release report](https://github.com/ychaparala/dex/blob/main/training/results/release-0.3.0.md)
has the score of every tool and each harmful answer.

## Use

- `dex <request>` puts the command on your next prompt, ready to edit.
- Or type the request on the command line and press **Ctrl-X Ctrl-D**: it is replaced by the command, with the
  cursor on the first `<placeholder>`. Set `DEX_KEY` before loading the integration to change the key, or to `''` for
  none.
- Requests with `> | ; ' " #` need quotes on the command line, or the key binding. `*` and `?` are fine.
- If a command looks destructive (deletes, drops, terminates, overwrites, resets offsets), dex prints it anyway,
  warns on stderr and exits with code 3. Read it before you press Enter.
- A value that your request doesn't mention becomes a `<placeholder>`, and dex tells you to fill it in.
- When dex can't help, it says so on stderr, prints no command and exits with code 1.

```
dex [OPTIONS] REQUEST...

  --no-context    does nothing; kept for older scripts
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

To use another GGUF model, point dex at it. It must be made for this version: a model for dex-cli 0.2.0 doesn't work.

```sh
export DEX_MODEL=~/models/dex.gguf
```

### When a CLI is missing

If the command needs a CLI you don't have, dex suggests an install command for your OS when it knows one, and leaves the
command as is:

```console
$ dex show the first 20 rows of sales.parquet
FILE=sales.parquet LIMIT=20 && duckdb -c "select * from '$FILE' limit $LIMIT"
dex: duckdb not found, install with: brew install duckdb
```

With the zsh integration, when the install needs no sudo (uv, pipx or Homebrew), dex may first ask whether to install
it. On y it runs that install, then the command lands on your prompt. Enter, n or Ctrl-C skips it:

```console
$ dex show the first 20 rows of sales.parquet
dex: duckdb isn't installed. Install it with: brew install duckdb (Homebrew may update other packages)? [y/N]
```

## What it covers

AWS (S3, EMR, Glue, Athena and more), Spark, Airflow, Snowflake (`snow`), Kafka and Redpanda, DuckDB, dbt, curl, kubectl,
helm, gcloud, psql, Trino and other everyday data tools. The exact list is the file names in
[src/dex/tables](https://github.com/ychaparala/dex/tree/main/src/dex/tables). Very large CLIs such as `aws` and `gcloud`
are covered for their most used services only, and Airflow commands follow version 3.

## How it works

```
dex (standard library only, about 30 ms)              warm process (keeps the model loaded)
  build the prompt ─────────── Unix socket ─────────►  generate with llama.cpp (xllamacpp)
  look up the answer in the       ◄──────────────────  name a command, its values and switches
  CLI's command table, write
  the line, run the denylist
  print one line
```

The model names a command, its values and its switches. dex looks each of them up in a table made from that CLI's own
help, refuses what isn't there, and writes the line. The model runs in a background process that starts on the first
request and exits after 15 idle minutes, so later requests skip loading it. Details are in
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
Qwen2.5-Coder-0.5B-Instruct (see [NOTICE](https://github.com/ychaparala/dex/blob/main/training/package/NOTICE)). The command
tables follow each CLI's own help or source; the licenses of those sources are listed in
[training/README.md](https://github.com/ychaparala/dex/blob/main/training/README.md).
