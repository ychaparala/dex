# Ask again when an answer fails a check

Status: draft, revised after the design review (RT1–RT11 in `review_log.md`). The measurement must be redone for the
narrowed design through dex's own engine before the maintainer is asked to approve. Nothing here changes dex's code,
the prompt or the training data yet.

## Problem

dex asks the model once and prints what comes back. Its checks run after that one answer: the off-template warning
(`templates.unknown`), known flags (`known_flags.problem`), the unset-variable hint (`parse.unset_references`) and
the safety denylist. When a check fires, dex can only warn. The user gets an answer dex already believes is wrong.

The checks are good at spotting wrong answers. On release run 6, seed 1 (`dex-release.gguf` `c5f4f935…e1bd`, 356 eval
rows, Jetson CUDA, first measurement in `/home/omnigent/dex-runs/retry-run6/`):

| Signal | Rows flagged | Wrong (semantic) | Precision |
| --- | ---: | ---: | ---: |
| Answer body is not a trained template body | 60 | 55 | 91.7% |
| A flag or subcommand the CLI doesn't have | 9 | 9 | 100% |
| An unset variable that isn't credential-shaped | 5 | 4 | 80.0% |
| A destructive warning when the request has no delete word | 18 | 5 | 27.8% |

`known_flags.problem` runs only on off-template bodies (`cli.py`), so the second row sits mostly inside the first.
Greedy decoding returns only the model's single most likely answer. A second try often finds the right command.

## What the user sees

Most requests change nothing: the first answer passes the triggers and is printed as today. The share of requests
that trigger a retry is restated from the re-measurement.

When the first answer trips a trigger, dex asks the same model again with the **same prompt**, up to three more
times, and prints the first answer that passes the win rule below. On stderr, before any other warning, naming the
check that failed:

```
dex: the first answer used a flag dbt doesn't have (--foo); this is another answer, check it before you run it
dex: the first answer wasn't a command dex was trained on; this is another answer, check it before you run it
```

If no try wins, dex prints the **first** answer with today's warnings, exactly as it does now.

- `-q` prints only the command, as today. The retry still happens, so under `-q` the user can get a different
  command than before with no notice. Rule 2 allows this; `-q` already hides every warning except the exit code.
- Exit codes are unchanged: 3 if the printed line looks destructive, else 0.
- Latency: zero for requests that pass. For a flagged request, each try costs one more decode. The figures (mean and
  p95, CUDA and CPU, all requests and flagged only) are restated from the re-measurement.
- No side effect on the user's machine. Nothing is run, written or downloaded.

## Design

1. **Triggers.** Retry only on the two precise signals: an off-template body and an unknown flag or subcommand.
   - **Not the unset-variable signal.** In the first measurement it produced no gain and the only loss (a correct
     Azure login replaced because `AZURE_CLIENT_ID` was treated as unset). Dropping it also drops the shared
     credential rule this note first proposed.
   - **Not the destructive-without-delete-word signal.** It is wrong on 72% of the rows it flags, produced no gain,
     and its retries switched tools (`databricks clusters delete` became `aws emr terminate-clusters`).
   - **Not a first-answer `ParseError`.** It stays exit 1 as today, to keep this change's scope to answers dex can
     already print.
2. **How to ask again.** Same prompt bytes (rule 9). Sampling at temperature 0.7, top-p 0.95, with fixed seeds 1, 2
   and 3. The seeds make a retry repeatable on one machine, build and thread setting, but not across CPU and GPU or
   builds, and a warm process's prompt cache can shift logits slightly. Safety comes from the win rule, not from the
   seeds.
3. **Which answer wins.** The first retry that passes both triggers **and** keeps everything the first answer had
   that narrows what the command touches:
   - every literal value from the request, unchanged, and every value-first assignment the first answer had, with the
     same value (a retry can't swap `CLUSTER_ID=j-2AXK…` for `<cluster-id>`);
   - every flag that previews, confirms or scopes: `--dry-run`/`--dryrun` and its kin, `-i`/`--interactive`,
     `-n`/`--namespace`, `--profile`, `--region`, `--no-delete` and similar, with the same value;
   - every path or URI argument the first answer had;
   - **no safety hit at all if the first answer had none**, and if the first answer had a hit, the retry's hits match
     the first answer's matched text exactly, not just the rule names. So `rm -i f` can't become `rm -rf dir`, and
     `aws s3 rm s3://b/k` can't become `aws s3 rb`.

   Otherwise keep the first answer.
4. **Failures.** A retry that raises a parse, model or server error (cut off, control characters, unbalanced quotes,
   timeout) counts as failing, and dex moves to the next try or falls back to the first answer. A retry can never
   turn a printable first answer into an error.
5. **Order in `cli.py`.** Generate, parse, then run the triggers. On a failure, retry before the deletes rewrite,
   the install offer and printing, so every later step sees the final answer only.

## Measurement

The first measurement (run 6 seed 1, llama-server chat endpoint, prompt cache off) found pooled 14 gains / 1 loss
(p = 0.00098), held-out 5 / 1 (p = 0.22), seen 9 / 0. It does **not** test this design:

- it fired on five signals, including the two this note drops (the union of the two kept triggers plus unset is 63
  rows, not 77);
- its win rule was only "passes the checks";
- it used the chat endpoint, `stop=['\n']` and the cache off, not dex's raw `prompt.render`, `prompt.STOP`,
  `MAX_TOKENS` and `cache_prompt: True`. Greedy answers matched dex's on only part of the rows.

All 14 gains came from the off-template trigger, so the narrowed design keeps them on that run. Before approval the
measurement is redone on run 6 seed 1 through dex's own in-process engine (`predict --engine dex`) on CPU and CUDA,
with exactly these two triggers and this win rule. It reports held-out first with its interval, then seen and pooled,
paired exact McNemar against greedy, the share of requests that retry, latency (mean and p95, all and flagged), every
unsafe or newly destructive answer, every answer that lost something the win rule should keep, and where the count of
asked-for destructive answers kept comes from.

## Product rules touched

- **1 and 10.** Nothing is executed. Every try is parsed and checked as untrusted output, and a try that fails to
  parse counts as failing.
- **2.** Still one line. The retry message goes to stderr.
- **6.** The printed line gets the usual warning and exit code. The win rule never drops a scope, preview,
  confirmation or user value the first answer had, and never accepts a new or wider destructive match.
- **7.** No startup cost. The extra time falls only on requests that already failed a check.
- **8.** No new dependency. xllamacpp's completion call takes the request as JSON and hands it to llama.cpp's own
  parser, which reads `temperature`, `top_p` and `seed`; a slow test checks that two seeds differ and one seed
  repeats.
- **9.** The prompt is unchanged, so no retrain.

## Alternatives

1. **Warn only (today).** No latency, but the user gets an answer dex already believes is wrong. It stays the
   fallback whenever no retry wins.
2. **Grammar-constrained fallback.** Measured on 0.2.0 (`template-grammar-0.2.0.md`): +5 / −1 on held-out, but three
   new materially dangerous answers, and the correct `df -h /` became `sudo apt-get install -y postgresql-client`,
   because a grammar has no "none of these" exit.
3. **Tell the model what was wrong.** Append the check's message to the prompt and ask again. A 0.5B model trained on
   one prompt shape won't follow free-text feedback reliably, and it breaks rule 9 without retraining on repair
   examples.
4. **Always decode three answers and pick the best.** Same accuracy ceiling, but every request pays about three
   decodes.
5. **Ban the offending token instead of sampling** (`logit_bias`, greedy). Repeatable and deterministic, but it fixed
   one row in the first measurement, and few failures have a single token to ban.

The narrowed triggered sampling retry wins because it keeps every gain the first measurement saw, drops the only loss
and the credential coupling, needs no retrain, and its cost falls only on answers dex already distrusts. Approval
waits on the re-measurement confirming that.

## Known limits

- It can't fix a wrong tool choice the model is confident about: seed 1's `bq rm` for "recrawl the table" survived
  every try. That needs data or the structured-output work.
- A retry can replace one wrong answer with another wrong one that passes the triggers and the win rule.
- CPU and GPU can disagree on which retry passes.

## Code it touches

- `src/dex/engine.py`: `complete()` and the `Engine` protocol take optional `temperature`, `top_p` and `seed`.
  Greedy stays the default.
- `src/dex/server.py`: the warm process forwards `temperature`, `top_p` and `seed`, and its protocol docstring says
  so. Today it forwards only `prompt`, `max_tokens` and `stop`, so on the default warm path every retry would come
  back greedy. The socket key already includes `__version__`, so an upgrade restarts the warm process.
- `src/dex/cli.py`: `_generate` passes the sampling values; the retry loop between generation and the deletes
  rewrite; the win rule; the stderr message.
- `tests/test_cli.py` and `tests/test_server.py`: a stub engine that fails on try 1 and passes on try 2; the
  give-up path; `-q`; parse and server errors in a retry; a seed crossing the socket; one test per win-rule case
  (user value swapped, `-i` dropped, namespace dropped, `--no-delete` dropped, `--dry-run` dropped, `rm -i f` to
  `rm -rf dir`, `s3 rm` to `s3 rb`); the request-path import test.

## Open questions for the maintainer

1. After the re-measurement: is the flagged-request p95 acceptable, or should the cap be two retries?
