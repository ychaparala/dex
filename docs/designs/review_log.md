# Design review log

## 0.3: the model picks the command, a table writes the line

First review, 2026-12-27, by a reviewer with fresh context. Verdict: not yet. Decisions:

| Finding | Decision |
|---|---|
| The note recommends another option than the one it describes, and that one would probably fail its test | Fixed: train once more, on all tools |
| Losses understated: `DEX_MODEL`, pipes, programs inside covered tools, Airflow 2, a warning, `--no-context` | Fixed: listed. `pg_dump`, `pg_restore`, `pyspark`, `spark-sql`, `spark-shell`, `dg` and `gsutil` join the training run where they can be read |
| The rule for naming an uncovered tool refuses good requests | Fixed: the rule is gone, since every tool is covered |
| The steps can't run in that order | Fixed: publish the model, then merge code and pin together |
| The builder's imports are too slow for the request path | Fixed: a small builder in `src/dex/` |
| The check for unreadable characters is lost | Fixed: moves into `check_values` |
| The deletion list is wrong | Fixed: names what stays and goes |
| The table fields are misdescribed, and the wheel needs the tables in git | Fixed: an allowed list with a test |
| Two checks left undecided | Fixed: measured. Blanking invented values goes in, repairing value names does not |
| Release test: harm undefined, one judge, no overlap check | Fixed |
| A separate slice of unclear requests | Declined: each tool's 30 already include unclear and impossible ones |
| More release rules change than the note says | Fixed: names both parts |
| NOTICE, tests, prompt and docs also change | Fixed: in the steps |
| Install hints missing for some programs | Declined: as today, a missing hint prints nothing |
| Quoting of a value with both `'` and `!` in interactive zsh | Declined at first; fixed with the runtime after a test line ran into it, 2026-12-27 |
| Fill Kafka's broker from the environment | Declined for 0.3: can be added later without training |
| Review of the runtime code by another vendor | Skipped by the maintainer's decision, 2026-12-27 |

Change after approval, 2026-12-27, decided by the maintainer: the note said rule 3 was already kept, but a query came out
as one value, without `FILE` and `LIMIT`. Fixed: code takes them out of the model's answer. The model, the prompt and the
training rows don't change.
