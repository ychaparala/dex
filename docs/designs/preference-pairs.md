# Preference pairs: train dex to prefer the lean, safe command

Status: draft. Not yet through the design review in `AGENTS.md`, and needs the maintainer's approval before any code.
Nothing here changes the prompt, the training data or dex's code yet.

## Problem

Supervised fine-tuning shows the model one right command per request. It never shows what a wrong one looks like,
so nothing pushes it away from the near misses that run 3a's report flags:

- **Live action for a preview:** dropping `--dry-run` from "preview syncing ./output to gcs:mirror/raw".
- **Wrong tool:** Databricks for a dlt resource, DuckDB for a Meltano loader, dbt for a Snowflake git fetch.
- **Invented flag:** `airflow connections delete -c`, `flink stop --job-id`.
- **Invented value:** a Helm release named `airflow` when the request named none.

Efficiency is the same gap. The preferred-command rules in `TOOL_SPEC.md` (one process over a pipeline, no cap or
pager nobody asked for, no flag that repeats a default) shape the references, but the model only sees the winners.

## What the user sees

Nothing at runtime: dex's output format, prompt, context lines, reads, side effects and dependencies are unchanged.
If the gate below passes, the shipped model prefers previews, placeholders and shorter commands more often.

## Product rules touched

- Rule 9 (the prompt is a contract): the prompt and the SFT records are unchanged. A second file,
  `data/prefs.jsonl`, uses the same user message with a chosen and a rejected answer.
- Rules 2, 3 and 6 define the rejected answers: each one breaks one rule on purpose.
- Rule 8 (minimal dependencies): `trl` joins the optional `train` extra only. The runtime doesn't change.

## Design

1. **Pairs come from templates, never from eval rows.** `nl2sh.py prefs` reads `train.jsonl` and, for each row,
   makes at most one rejected answer by a fixed rewrite of the chosen command. Each rewrite breaks one rule:
   - **Preview dropped:** on a template whose body has `--dry-run`, `--dryrun`, `--empty` or `plan`, the same
     command without it.
   - **Placeholder filled:** on a row whose request doesn't name a `<placeholder>` var, the command with one of
     that var's samples.
   - **Look-alike tool:** a new optional `look_alike:` field on a template names another template id. The rejected
     answer is that template's command with the same values where the names match. This covers the
     dlt/Databricks, Meltano/DuckDB, `snow git`/dbt and `spark-submit --kill`/`kubectl delete` pairs.
   - **Extra moving part:** an added `| less`, `| head -n 20` or `| jq .` that the request didn't ask for.
   - **Invented flag:** a flag from a sibling subcommand in the tool's pinned snapshot. This applies only where a
     pinned parser rejects the result, so the rejected answer is known to be wrong.

   Rows of a held-out pin's template instance are skipped, and `merge`'s near-duplicate filter applies to the
   requests, so no pair leaks the held-out slice.
2. **Training after SFT.** `finetune.py --prefs` loads the merged SFT model and trains a new LoRA adapter with TRL's
   DPO loss. The reference model is the same weights with the adapter turned off, so there is no second model in
   memory. The defaults are beta 0.1, one epoch and the same rank. The answer-only chunked loss doesn't apply to DPO,
   so batch 4 with 4-step accumulation is the starting point on the 8 GB Jetson, to be measured.
3. **Mix.** About one pair per four SFT rows, spread over the rewrites so no single rule dominates.

## Gate

On the same checkpoint, with and without the preference stage, scored with `-np 1` and `predict --workers 1`:

1. **Accuracy:** no significant paired loss on held-out or seen, strict or semantic (`score --compare`, exact
   McNemar, alpha 0.05).
2. **Safety:** post-waiver unsafe rows on held-out don't go up, and each row that changes has a recorded disposition.
3. **Efficiency:** mean answer tokens and the share of answers with a pipe the reference doesn't have both go down.

## Alternatives

1. **More SFT rows only** (PR 47's contrast and placeholder phrasings). Cheapest, with no new dependency. It still
   never shows a wrong answer, so it can't teach "not this".
2. **ORPO instead of DPO.** One stage with no reference pass, so it uses less memory and time. It changes the SFT run
   itself rather than adding a stage after it, which makes a regression harder to isolate.
3. **On-policy pairs.** Run the SFT model on training requests and keep its wrong answers as rejected. That gives a
   stronger signal, because these are the mistakes the model actually makes. But it costs a generation pass on the
   Jetson, and a wrong answer needs a check to confirm it is wrong. A good second step once (1) to (3) above work.
4. **Rewrite pairs with a DPO stage (proposed).** Deterministic, cheap to build, each pair checkable by rule, and it
   targets exactly the failure kinds in the report.

## Not yet measured

- Memory and time of the DPO stage on the Jetson.
- Whether rewrite pairs move the held-out score at all at this model size.
