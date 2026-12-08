# Decode without the prompt cache

Status: draft, waiting for the maintainer's approval. No code until then.

## Problem

With the same model, dex can print a different command for the same request than the eval scored, and than an
earlier run of dex printed. Two things cause it.

1. **The prompt cache.** `LlamaEngine.complete` sends `cache_prompt: true`. The warm process then reuses the KV
   cache for the prefix this prompt shares with the previous request and processes only the rest. llama.cpp's
   server documentation warns that this can change the logits, because a smaller batch takes a different path
   through the matrix kernels. `nl2sh.py predict` sends `cache_prompt: false`, so every eval row is decoded from a
   cold cache, and a row's answer doesn't depend on the row before it.
2. **The working directory.** A request with "files" in it gets a `Working directory contains:` line, so the prompt
   depends on where dex runs. For `delete all .tmp files under build` an empty directory gives the correct
   `find … -delete`, the repo root gives `DIR=build && rm -rf "$DIR/.tmp" "$DIR/uploads" "$DIR/output"`, and
   `/tmp` gives a `dlt build … --empty` command with no warning. The context line is by design (rule 5); the
   wrong answers it draws out are a training-data problem, handled in the data round, not here.

Measured with dex-cli 0.1.1, dex-model 0.1.0 (GGUF SHA-256 `94a14d35…2131`, the PyPI manifest), xllamacpp
2026.12.13007 on a 4-core x86 CPU, 4 threads. Rows are the first 120 of `eval.jsonl` (SHA-256 `11e47823…6463`),
sent in file order through one loaded model:

| Settings | Answers that differ from the eval settings |
| --- | ---: |
| eval settings again (cache off, top-k 1, seed 20261126) | 0 / 120 |
| cache off, dex's default top-k and seed | 0 / 120 |
| cache on, top-k 1 and seed 20261126 | 4 / 120 (3.3%, 95% Wilson 1.3% to 8.3%) |
| dex today (cache on, dex's stop strings) | 4 / 120 |

So the cache alone explains the drift; top-k and seed change nothing at temperature 0, where llama.cpp keeps only
the highest logit. Two of the four changed answers got worse (`airflow dags list-import-errors` became an invented
`--failures` flag, and `secretsmanager` became `secretmanager`); the other two were wrong both ways. None of the
eight answers matches a `dex.safety` rule, so none changed whether dex warns. The PyPI clean-install answer to the
`.tmp` request (`rm -rf "$DIR/.tmp" "$DIR/build"`) has the shape the working-directory cause produces here, so
that report is most likely cause 2, with the cache and the backend as possible contributors.

## What the user sees

The same request, in the same directory, on the same machine and thread count, gives the same command whether the
warm process is fresh or has answered other requests. It doesn't promise the command the eval scored: the eval
runs on CUDA llama-server, and different kernels or thread counts can change answers the same way the cache does.

Each request gets slower, because the whole prompt is processed every time:

| Prompt (x86, 4 threads, median of 40 or 20 requests) | Cache on | Cache off |
| --- | ---: | ---: |
| 50 tokens, no context lines | 0.55 s (prompt 80 ms) | 0.72 s (prompt 230 ms) |
| 172 tokens, six context lines | 0.77 s (prompt 95 ms) | 1.50 s (prompt 790 ms) |

That is 30% to 95% slower per request, growing with the context lines. The Jetson CPU is likely slower still and
must be measured before approval. No output format, file, side effect or dependency changes.

## Design

`LlamaEngine.complete` sends `cache_prompt: false`. A unit test with a fake `xllamacpp` module checks the request
dex sends. A real-model check goes into the release smoke step: replay each of the four rows above after the row
that preceded it, through one warm process, and require the cold answer every time (with the cache on, all four
fail this today).

## Product rules touched

- Rule 7 (fast startup): the 30 ms before the model call doesn't change, but the latency users feel goes up by the
  amounts above.
- Rule 9 (the prompt is a contract): the prompt bytes don't change, only how they are decoded.

## Alternatives

1. **Run the eval through dex's own engine instead.** `predict` would call `LlamaEngine` on the CPU build with
   dex's raw ChatML and stop strings. This touches only the eval tools, costs users nothing, and measures the
   CUDA-versus-CPU gap this note can't. It doesn't by itself make a user's answer repeatable, because the cache
   still depends on the previous request. It should be done either way (no design note needed), and its gap
   number is the best input for deciding this note.
2. **Keep the cache and document the gap.** No latency cost. Users get the scored answer about 97% of the time
   on the same backend (92% to 99%), and the same request can change between runs.
3. **Evaluate with the cache on, in a fixed order.** Keeps dex's speed, but a row's score would depend on the
   row before it, and a user's previous request isn't the eval's.
4. **Cache only a fixed prefix (the system prompt).** llama.cpp reuses the longest prefix shared with the
   previous request, so the reuse point still varies; a fixed one needs slot-save code around xllamacpp, and the
   suffix would still be batched differently from a cold run.

Recommendation: do alternative 1 first, then decide between this note and alternative 2 with the measured gap and
the Jetson latency. If repeatable answers matter more than up to about 0.7 s per request, approve this note.

## Not covered

Thread count and hardware also change kernels, so answers can still differ between machines.
