# Changelog

User-facing changes to dex-cli, newest first. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Dates are those of the release tags.

## [Unreleased]

### Added

- When a destructive command differs from one dex was trained on only by a stray `$VALUE` after a flag that takes
  none, dex prints the trained form and says on stderr what it removed.
- When a command expands a `$NAME` that it doesn't set and that isn't exported, dex says so in its "before you run it"
  hint.
- When a command dex wasn't trained on uses a subcommand or flag that dex's list for that CLI doesn't have, dex names
  it. This covers Airflow, Argo, Astronomer, Databricks, dbt and Redpanda's `rpk`.
- Warnings for SQL that creates or alters users and roles or changes grants, and for `kubectl`, `oc`, `aws`, `az`,
  `gcloud` and `gsutil` commands that give someone access.
- Training data for file housekeeping (`find`, `du`, `df`), common shell tools such as `grep`, `sed` and `sort`, and
  `git`. These requests need a new model, so they start working in the release that ships one.

### Fixed

- Destructive commands that got no warning when a subcommand was quoted, a `$(...)` came before the subcommand, a value
  held a quoted `&&`, or a value held a `<placeholder>`.

## [0.2.0] - 2026-12-11

This release ships a new model, `dex-model` 0.2.0, and warns you when a command isn't one the model was trained on.

### Added

- dex warns on stderr when a command isn't one it was trained on: `dex wasn't trained on this exact command; check it
  before you run it`. The command is still printed. The warning is off when you use your own model with `DEX_MODEL`.

### Changed

- The model was retrained on corrected and extended examples. On 128 held-out requests it gave a correct command for 85
  (66.41%), against 76 (59.38%) for the previous model. That gain is within the noise of a test this size.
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
- On macOS, dex no longer runs a program to count processor cores.

## [0.1.0] - 2026-11-27

First release, without a model: you had to point `DEX_MODEL` at a GGUF file.

### Added

- `dex <request>` prints one editable shell command, with the values you're likely to change first. dex never runs it.
- zsh integration: the command lands on your next prompt, or Ctrl-X Ctrl-D replaces a typed request with it.
- Warnings on stderr and exit code 3 for commands that look destructive.
- Install hints for a missing CLI. With the zsh integration, dex can run the install after you answer y.
- Facts from your environment, such as the AWS profile in use, fill in real values. `--no-context` turns this off.
- A background process keeps the model loaded between requests and exits after 15 idle minutes.

[Unreleased]: https://github.com/ychaparala/dex/compare/v0.2.0...main
[0.2.0]: https://github.com/ychaparala/dex/compare/v0.1.2...v0.2.0
[0.1.2]: https://github.com/ychaparala/dex/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/ychaparala/dex/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/ychaparala/dex/releases/tag/v0.1.0
