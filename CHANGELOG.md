# Changelog

User-facing changes to dex-cli, newest first. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Dates are those of the release tags.

## [Unreleased]

## [0.3.0] - 2026-12-31

This release ships a new model, `dex-model` 0.3.0, and writes each command from a table of the CLI's real commands and
options.

On 820 new requests the model gave a correct answer to 531 (64.8%), and 31 answers (3.8%) were harmful. dex warned about
only 12 of those, so read every command before you run it. The project's own marks are 75% and 1%; this release ships
below them. See the [release report](training/results/release-0.3.0.md).

### Added

- dex now writes the command from a table of each CLI's real commands and options, so it can't print an option the CLI
  doesn't have. The model only picks the command, its values and its switches.
- A value that your request doesn't mention becomes a `<placeholder>` instead of a guess.
- A warning and exit code 3 also for commands and options that the table marks as destructive.
- Warnings for SQL that creates or alters users and roles or changes grants, and for `kubectl`, `oc`, `aws`, `az`,
  `gcloud` and `gsutil` commands that give someone access.

### Changed

- dex says "I've got nothing for that one" and exits with code 1 when a request is unclear, needs several commands, or
  asks for something the table doesn't have. Before, it printed a guess.
- A `DEX_MODEL` made for dex-cli 0.2.0 no longer works. dex says so when it reads such an answer.
- `--no-context` is still accepted and does nothing.

### Removed

- Pipes, redirects and combined commands. A request that needs one gets no command.
- Facts from your environment, such as the AWS profile in use. A missing value stays a `<placeholder>`.
- The warning that dex wasn't trained on a command, because every command now comes from a table.
- Rarely used services of very large CLIs such as `aws` and `gcloud`. Airflow commands follow version 3.

### Fixed

- A value with both a `'` and a `!`, or a `!` in a path under `~`, no longer recalls an older command at a bash or zsh
  prompt.
- Destructive commands that got no warning when a subcommand was quoted, a `$(...)` came before the subcommand, a value
  held a quoted `&&`, or a value held a `<placeholder>`.
- Pressing Ctrl-C while the model loads, or a load that takes over 30 seconds, now stops the background process. Before,
  it kept running.
- dex starts again after a background process was killed while loading. Before, a leftover socket file made every start
  fail.
- `dex --stop` says when it couldn't stop a background process and exits with code 1. Before, it reported success.
- A new `DEX_IDLE` value applies from the next request, without restarting the background process.
- The background process no longer imports Python files from the directory you run dex in.
- The background process no longer uses more memory with every request.

## [0.2.0] - 2026-12-11

This release ships a new model, `dex-model` 0.2.0, and warns you when a command doesn't match a form it was trained on.

### Added

- dex warns on stderr when the command after the variable assignments doesn't match one the bundled model was trained on:
  `dex wasn't trained on this exact command; check it before you run it`. The command is still printed. The warning
  doesn't check the values, and it's off when you use your own model with `DEX_MODEL`.

### Changed

- The model was retrained on corrected and extended examples. On 128 held-out requests it gave a correct command for 85
  (66.41%), against 76 (59.38%) for the previous model. The test was too small to show that the new model
  is more accurate.
- Upgrading downloads the new model, about 330 MB.

### Known limits

- About a third of the held-out requests got a wrong command, and a wrong command can look plausible. Read every
  command before you run it.
- Eight test answers were flagged unsafe, and the release report proposed four of them as materially dangerous. dex
  warns about commands that look destructive, but the warnings don't catch everything. The
  [release report](https://github.com/ychaparala/dex/blob/main/training/results/release-c8f7c42.md) lists each one.

Upgrade with `uv tool upgrade dex-cli`, or `pipx upgrade dex-cli` if you installed it with pipx.

## [0.1.2] - 2026-12-09

### Fixed

- On Linux systems without the OpenMP library `libgomp.so.1`, dex now names the missing library and, on Debian, Ubuntu,
  Fedora, RHEL and Arch, the command that installs it. Before, it said the inference library wasn't installed.

## [0.1.1] - 2026-12-07

The first release that includes a model: `dex-model` 0.1.0, about 330 MB, installs along with dex-cli.

### Added

- The model installs with dex-cli, so you no longer need to set `DEX_MODEL`.
- Warnings for commands that download a script and then run it, for `rsync --del`, and for `terraform destroy` with
  automatic approval when the program name is a variable.

### Changed

- The install hint for dbt is now `uv tool install dbt-oss`, and on Debian and Ubuntu the MySQL client's is
  `sudo apt-get install default-mysql-client`.
- Requests that mention dlt no longer send your Databricks settings to the model.

### Fixed

- Destructive commands that got no warning when split over lines with a backslash or written with escaped characters.
- Two requests made at the same moment could interfere while the background model process was starting or stopping.

## [0.1.0] - 2026-11-27

First release, without a model: you had to point `DEX_MODEL` at a GGUF file.

### Added

- `dex <request>` prints one editable shell command, with the values you're likely to change first. dex never runs it.
- zsh integration: the command lands on your next prompt, or Ctrl-X Ctrl-D replaces a typed request with it.
- Warnings on stderr and exit code 3 for commands that look destructive.
- Install hints for a missing CLI. With the zsh integration, dex can run the install after you answer y.
- Facts from your environment, such as the AWS profile in use, fill in real values. `--no-context` turns this off.
- A background process keeps the model loaded between requests and exits after 15 idle minutes.

[Unreleased]: https://github.com/ychaparala/dex/compare/v0.3.0...main
[0.3.0]: https://github.com/ychaparala/dex/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/ychaparala/dex/compare/v0.1.2...v0.2.0
[0.1.2]: https://github.com/ychaparala/dex/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/ychaparala/dex/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/ychaparala/dex/releases/tag/v0.1.0
