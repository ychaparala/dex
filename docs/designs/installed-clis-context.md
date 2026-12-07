# Answer with a CLI the user has

Status: draft, revised after the design review (`review_log.md`, "Review of installed-clis"). Needs the maintainer's
approval before any code changes.

## Problem

Some requests can be answered by more than one CLI, and the model picks one from training habit. "Consume ten
messages from orders" has templates for the Kafka scripts, `kcat` and `rpk`; "query this csv with sql" for `duckdb`
and `csvsql`. When the pick isn't installed, dex prints the command and a hint to install it
(`missing-cli-hint.md`), or offers to install it (`install-offer.md`). The user installs something they didn't need,
or retypes the request naming a tool they have.

The model already follows a named tool: most training intents for the alternative CLIs name it (kcat 79%, csvkit
66%, rpk 54%). So the request "... with kcat" gets a kcat command today.

## What the user sees

When the first answer's CLI is missing and exactly one same-job alternative is installed, dex prints the
alternative's command instead, and stderr says why: `dex: kafka-console-consumer.sh not found, using kcat`. When
the first pick is installed, nothing changes. When none or several alternatives are installed, the first answer and
its install hint stay as they are today. No side effect on the user's machine: dex stats `PATH` entries, as the hint
already does, and runs nothing.

## Product rules touched

- Rule 5 (context is read, never run): checking `PATH` runs nothing.
- Rule 7 (fast startup): unchanged before the model call. A confirmed miss costs one more model call, about a second
  on the Jetson's CPU (not measured).
- Rule 9 (the prompt is a contract): unchanged. The second call uses the same prompt format, with the request
  extended by " with <cli>", wording the training data already has.
- Rule 10 (model output is untrusted): the second answer goes through the same parse and safety checks.

## Proposal

1. **A small table of same-job alternatives** in `src/dex/install.py`, checked by a test against the tool files:
   kafka consume and produce (`kafka-console-consumer.sh` and `kafka-console-consumer` without `.sh`, which is how
   Homebrew and Confluent Platform install it, `kcat`, `rpk`) and SQL over a csv (`duckdb`, `csvsql`). Pairs that do
   different jobs stay out: `confluent kafka topic consume` reaches Confluent Cloud, `gsutil` only reaches GCS,
   `rclone` needs configured remotes, and `sqlite3` has no query-a-csv template.
2. **Retry once on a confirmed miss.** After the first answer, if its CLI is in the table and missing, the request
   names no CLI, and exactly one alternative is installed, dex asks the model again with " with <alternative>"
   added to the request. dex prints the second answer if its CLI is the alternative and it passes the checks;
   otherwise it prints the first answer with today's hint.
3. **Kafka hints.** The Kafka scripts aren't in `installs.json`, so today a missing script gets no hint at all. Add
   them, with both spellings, in the same change.

## Alternatives

1. **A context line listing the installed CLIs of the request's group.** It needs a prompt change and a full data
   rebuild (rule 9), duplicates `SOURCES` keywords, gets the Kafka scripts wrong when only the `.sh`-less names are
   installed, and leaves the choice undefined when several are installed. It also sends a line on many requests where
   the model's first pick was fine.
2. **Do nothing; rely on the hint and install offer.** No cost, but users install CLIs they didn't need.
3. **Retry on a confirmed miss (proposed).** Zero cost when the first pick is installed, no prompt or data change, and
   it acts only on a real miss.

## Risk

Aliases, shell functions and docker wrappers (for example `kcat` as `docker run edenhill/kcat`) aren't on `PATH`, so
dex can't see them and may switch away from a tool that works for the user. The stderr line says what dex did, and
naming the tool in the request turns the retry off. The second call doubles latency on a miss.

## Files that change after approval

`src/dex/install.py` (the table and the retry decision), `src/dex/cli.py` (the second call), `src/dex/installs.json`
(Kafka scripts), `docs/designs/missing-cli-hint.md` (the new stderr line), and tests.
