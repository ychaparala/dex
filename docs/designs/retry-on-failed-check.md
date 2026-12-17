# Ask again when an answer fails a check

Status: draft. Not yet through the design review in `AGENTS.md`, and needs the maintainer's approval before any code.
Nothing here changes dex's code, the prompt or the training data yet.

## Problem

dex asks the model once and prints what comes back. Its checks run after that one answer: the off-template warning
(`templates.unknown`), known flags (`known_flags.problem`), the unset-variable hint (`parse.unset_references`) and
the safety denylist. When a check fires, dex can only warn. The user gets an answer dex already believes is wrong.

The checks are good at spotting wrong answers. On release run 6, seed 1 (`dex-release.gguf` `c5f4f935…e1bd`, 356 eval
rows, Jetson CUDA, measured in `/home/omnigent/dex-runs/retry-run6/`):

| Trigger | Rows flagged | Wrong (semantic) | Precision |
| --- | ---: | ---: | ---: |
| Answer body is not a trained template body | 60 | 55 | 91.7% |
| A flag or subcommand the CLI doesn't have | 9 | 9 | 100% |
| An unset variable that isn't credential-shaped | 5 | 4 | 80.0% |
| A destructive warning when the request has no delete word | 18 | 5 | 27.8% |
| Any of the first three | 77 | 59 | 76.6% |

Greedy decoding returns only the model's single most likely answer. A second try often finds the right command.

## What the user sees

For about four requests in five, nothing changes: the first answer passes every check and is printed as today.

When the first answer fails a check, dex asks the same model again with the **same prompt**, up to three more times,
and prints the first answer that passes. On stderr, before any other warning:

```
dex: the first answer used a flag flink doesn't have (--job-id); this is try 2
```

If no try passes, dex prints the **first** answer with today's warnings, exactly as it does now.

- `-q` prints only the command, as today. The retry still happens.
- Exit codes are unchanged: 3 if the printed line looks destructive, else 0.
- Latency: zero for requests that pass. For a flagged request, each try costs one more decode. Measured on the
  Jetson (CUDA): mean +240 ms per request across all requests, p95 +1.65 s. On CPU (held-out only): mean +515 ms,
  p95 +3.5 s.
- No side effect on the user's machine. Nothing is run, written or downloaded.

## Design

1. **Triggers.** Retry only on the three precise signals: off-template body, unknown flag or subcommand, and an unset
   variable whose name is not credential-shaped. The destructive-without-delete-word signal is **not** a trigger: it
   is wrong on 72% of the rows it flags, and retrying there trades right answers for different ones.
2. **Credential-shaped names** use one rule shared by the scorer and dex (suffixes such as `_TOKEN`, `_KEY`,
   `_SECRET`, `_PASSWORD`; prefixes such as `AWS_`, `AZURE_`), plus anything set in `os.environ`. In the measurement,
   a name-pattern list that missed `AZURE_CLIENT_ID` caused the one regression: a correct Azure login replaced by
   `terraform workspace select`.
3. **How to ask again.** Same prompt bytes (rule 9). Sampling at temperature 0.7, top-p 0.95, with fixed seeds 1, 2
   and 3, so the same request on the same machine gives the same answer every time.
4. **Which answer wins.** The first retry that passes every trigger **and**:
   - keeps every preview flag (`--dry-run`, `--dryrun`, and similar) the first answer had;
   - adds no safety warning the first answer didn't have.

   Otherwise keep the first answer. This blocks the one unsafe case seen on CPU: a "preview the sync" answer that lost
   its `--dry-run`.
5. **Order in `cli.py`.** Generate, parse, then run the checks above. On a failure, retry before the deletes rewrite,
   the install offer and printing, so every later step sees the final answer only.

## Measurement on run 6, seed 1

Unflagged rows keep the greedy answer by construction. Paired exact McNemar against greedy:

| Slice | Greedy semantic | With retry (sampling) | Gains / losses | p |
| --- | --- | --- | --- | --- |
| Seen (228) | 61.8% | 65.8% | 9 / 0 | 0.0039 |
| Held-out (128) | 76.6% | 79.7% | 5 / 1 | 0.22 |
| Pooled (356) | 67.1% | 70.8% | 14 / 1 | 0.00098 |

- Banning the offending token (`logit_bias`) before sampling added one more fix (15 / 1 pooled). Few rows have a
  token to ban, and in-process `logit_bias` pass-through in xllamacpp is unverified, so it is left out.
- No new unsafe answer on CUDA. Every destructive answer the user asked for stayed destructive (23 of 23). No read
  became a write.
- The retry gave up on 49 of 77 flagged rows. It fixes wrong details (a flag, quoting, a missing value). It rarely
  fixes a wrong choice of tool: seed 1's `bq rm` for "recrawl the table" survived every try.
- CPU and CUDA gave different final answers on 3 held-out rows with the same seeds.

Before this ships, the measurement is repeated through dex's own in-process engine on CPU (the `predict --engine dex`
tooling), with dex's runtime prompt cache on. The numbers above come from llama-server with the cache off.

## Product rules touched

- **1 and 10.** Nothing is executed. Every try is parsed and checked as untrusted output.
- **2.** Still one line. The retry message goes to stderr.
- **6.** The printed line gets the usual warning and exit code. The win rule never drops a preview the first answer
  had and never accepts a newly destructive answer.
- **7.** No startup cost. The extra time falls only on requests that already failed a check.
- **8.** No new dependency. Sampling parameters are part of xllamacpp's completion call (to verify in-process).
- **9.** The prompt is unchanged, so no retrain.

## Alternatives

1. **Warn only (today).** No latency, but the user gets an answer dex already believes is wrong in 59 of the 77
   flagged cases.
2. **Grammar-constrained fallback.** Measured on 0.2.0 (`template-grammar-0.2.0.md`): +5 / −1 on held-out, but three
   new materially dangerous answers, and the correct `df -h /` became `sudo apt-get install -y postgresql-client`,
   because a grammar has no "none of these" exit.
3. **Tell the model what was wrong.** Append the check's message to the prompt and ask again. This is the most
   natural loop, but a 0.5B model trained on one prompt shape won't follow free-text feedback reliably, and it
   breaks rule 9 without retraining on repair examples. It needs a training-format change and a retrain; the
   preference-pair tooling's bad and good pairs are the starting data.
4. **Always decode three answers and pick the best.** Same accuracy ceiling, but every request pays about three
   decodes. The triggered retry pays nothing on four requests in five.

The triggered sampling retry wins because it is the only option measured to gain accuracy without new unsafe answers
on CUDA, it needs no retrain, and its cost falls only on answers dex already distrusts.

## Known limits

- It can't fix a wrong tool choice the model is confident about. That needs data or the structured-output work.
- A retry can replace one wrong answer with another wrong one that happens to pass the checks. The measurement saw
  one such loss in 356 rows.
- CPU and GPU can disagree on which retry passes.

## Code it touches

- `src/dex/engine.py`: `complete()` takes optional `temperature`, `top_p` and `seed`. Greedy stays the default.
- `src/dex/cli.py`: the retry loop between generation and the deletes rewrite, and the stderr message.
- `src/dex/parse.py`: the shared credential-shape rule, imported by `training/nl2sh.py`'s gate.
- `tests/test_cli.py`: a stub engine that fails the checks on try 1 and passes on try 2, the preview-loss rejection,
  the give-up path, `-q`, and the request-path import test.

## Open questions for the maintainer

1. Is +1.65 s at p95 on GPU and +3.5 s on CPU acceptable for flagged requests, or should the cap be two retries?
2. Should the stderr line name the failed check, as above, or just say "dex retried"?
