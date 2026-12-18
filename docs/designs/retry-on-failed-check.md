# Ask again when an answer fails a check

Status: draft, revised after the design review (RT1–RT11 in `review_log.md`) and re-measured through dex's own
engine. The re-measurement found the narrowed design safe but too weak to ship (+3 / 0, p = 0.25, flagged p95 +7.2 s
on CPU), and keeping the first answer's start did no better; see "Measurement". The recommendation is not to build it for 0.3.0. Nothing here changes dex's code, the
prompt or the training data.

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

### Re-measurement of this design

Run 6 seed 1 (GGUF `c5f4f935…e1bd`) through dex's own in-process engine (`predict --engine dex`, PR #115), prompt
cache on, `DEX_THREADS=4`, CPU (the installed xllamacpp links no CUDA), exactly the two triggers and the win rule
above. Artifacts in `/home/omnigent/dex-runs/retry-remeasure/`.

| Slice | Greedy (95% CI) | With retry (95% CI) | Gains / losses | Exact p | Triggered | Won | Added ms mean / p95, all | Flagged only |
| --- | --- | --- | --- | ---: | --- | --- | --- | --- |
| Held-out (128) | 77.3% [69.4, 83.7] | 78.1% [70.2, 84.4] | 1 / 0 | 1.00 | 13 (10.2%) | 1 | 399 / 3,123 | 3,925 / 7,784 |
| Seen (228) | 62.3% [55.8, 68.3] | 63.2% [56.7, 69.2] | 2 / 0 | 0.50 | 40 (17.5%) | 3 | 630 / 4,651 | 3,592 / 6,301 |
| Pooled (356) | 67.7% [62.7, 72.3] | 68.5% [63.5, 73.1] | 3 / 0 | 0.25 | 53 (14.9%) | 4 | 547 / 4,540 | 3,674 / 7,207 |

- **Safe.** No loss, no new unsafe or newly destructive answer. The four unsafe greedy answers (seen 50, 106, 125,
  210) are unchanged. Asked-for destructive references kept: 24 of 26 by the eval files' `meta.destructive` (misses
  seen 186, held-out 127), the same for greedy and retry.
- **Weak.** Of 153 retries, 126 were off-template again. Of the other 27, the win rule rejected 23 (scope flags 17,
  assignments 11, paths 5, request values 2, safety matches 2, overlapping) and accepted 4, of which 3 were gains.
  Only 2 of the first measurement's 14 gains survive (held-out 110, seen 102); seen 48 is new. Nine earlier gains
  were candidates the win rule now rejects, for example seen 55 dropping `--max-items 10`.
- **Slow.** A flagged request waits 3.7 s more on average and 7.2 s at p95 on CPU. The machine was shared (load 1.5
  to 4.4), so these are upper bounds, but not by enough to change the conclusion. GPU offload in the first
  measurement couldn't be verified from its log, so its "CUDA" latency figures are withdrawn.
- **Sampling works in-process** (RT10): seeds 1 and 2 gave different text on three rows, and seed 1 twice gave the
  same text.

The first measurement's large gain came mostly from a looser win rule and a decoding path unlike dex's. Sampling the
same model again rarely finds an on-template answer that also keeps what the first answer got right.

### Keeping the start of the first answer

To stop retries from dropping what the first answer got right, the same harness fed the first answer's start back as
the beginning of the reply and let the model continue (same prompt, nothing else changed). Same rows, triggers and win
rule; artifacts in `/home/omnigent/dex-runs/retry-prefix/`.

| Variant | Held-out +/− | Pooled +/− | Pooled p | Added ms per flagged request, mean / p95 |
| --- | --- | --- | ---: | --- |
| Plain sampled retry (above) | 1 / 0 | 3 / 0 | 0.25 | 3,602 / 7,028 |
| Keep the values head | 0 / 0 | 1 / 0 | 1.00 | 2,375 / 5,065 |
| Keep values, tool and subcommand | 1 / 0 | 1 / 0 | 1.00 | 1,926 / 4,136 |
| The same, plus ban the unknown flag's token | 1 / 0 | 1 / 0 | 1.00 | 1,927 / 4,124 |
| Keep values, tool and subcommand, one greedy try | 0 / 0 | 0 / 0 | 1.00 | 631 / 1,720 |

- Keeping the start removed the assignment rejections, but 142 of 155 tries still missed every template. The token
  ban works in-process (it changed nine continuations) and changed no final answer.
- Where the plain retries went wrong: of 126 off-template retries, 0 started with a tool no template has, 27 went
  wrong at a subcommand and **99 in the flags and values after a trained start**. Sampling, with or without a kept
  start, rarely lands on the exact trained tail.
- No variant added an unsafe or newly destructive answer. All five unsafe greedy answers (seen 50, 106, 125, 210,
  219; `main` now flags 219's cluster-admin grant) are unchanged; 50 and 210 never trigger.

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

**Recommendation: don't build the retry for 0.3.0; keep warn only (alternative 1).** The narrowed retry is safe, but
+3 / 0 with p = 0.25 doesn't pay for seconds of extra wait on one request in seven, and keeping the first answer's
start, with or without a token ban, did no better (+1 / 0). Loosening the win rule to win
more would bring back exactly the scope and value losses the review found. The failure the triggers catch, an
off-template body, goes wrong in the flags and values tail in four retries out of five. Structured output (template
id plus values, rendered by code) removes that tail from the model's job entirely, so the effort goes there and into
run 7. This note stays as the record; if structured output slips to 0.4, the retry can be
re-measured on run 7.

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

1. Decline the retry for 0.3.0 as recommended, or build it anyway for +3 / 0 at up to +7 s on flagged requests?
