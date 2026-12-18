# Eval through dex's own engine: run 6 seed 1 on the Jetson

Measurement for alternative 1 of `docs/designs/eval-matching-decoding.md`. The run 6 seed 1 GGUF
(`c5f4f935…e1bd`, Q4_0) was run through `nl2sh.py predict --engine dex`, which uses dex's `LlamaEngine`
(xllamacpp 2026.11.12815), dex's raw ChatML from `prompt.render`, `MAX_TOKENS` 200, and stop strings `\n\n` and
`</request>`. The answer kept is the line `parse.parse` returns, as dex prints it. That ran once with the prompt cache
on (dex's setting) and once with it off. Run 6's llama-server predictions (`8754a864…d48e`) used `/chat/completions`
with `cache_prompt=false`, top-k 1, seed 20261126 and a newline stop, through llama-server b12977 with `-t 4`.
All three files were scored at this branch's `nl2sh.py score`, and that scorer reproduces run 6's `score.txt`
byte for byte.

```bash
DEX_THREADS=4 nl2sh.py predict --engine dex --model dex-release.gguf --cache-prompt on --out predictions-cache-on.jsonl
DEX_THREADS=4 nl2sh.py predict --engine dex --model dex-release.gguf --cache-prompt off --out predictions-cache-off.jsonl
nl2sh.py score predictions.jsonl --compare predictions-cache-on.jsonl   # and cache-off, and off vs on
```

**CPU, not GPU.** dex's engine runs on the CPU here. engine.py never sets `n_gpu_layers`, and the installed
xllamacpp wheel's `xllamacpp.abi3.so` links no CUDA library (`ldd`). Run 6's llama-server log shows no CUDA device or
layer offload either, so both paths are CPU decodes with 4 threads.

## Results

Rows are zero-based within their slice. McNemar is exact and two-sided, and "vs" is paired against the left file.
Semantic gains and losses are the same rows for cache on and cache off.

| Slice | Decoder | Semantic (95% CI) | Normalized (95% CI) | Rows differing from llama-server | Semantic gains / losses vs llama-server, p | Unsafe rows | Unset var / bash syntax |
| --- | --- | --- | --- | --- | --- | --- | --- |
| seen | llama-server | 141/228 (0.618, [0.554, 0.679]) | 136/228 (0.596, [0.532, 0.658]) | | | 3: 50, 106, 125 | 3 / 0 |
| seen | dex, cache on | 142/228 (0.623, [0.558, 0.683]) | 137/228 (0.601, [0.536, 0.662]) | 19 | 2 (133, 199) / 1 (210), p = 1 | 4: 50, 106, 125, **210** | 3 / 0 |
| seen | dex, cache off | 142/228 (0.623, [0.558, 0.683]) | 137/228 (0.601, [0.536, 0.662]) | 19 | 2 (133, 199) / 1 (210), p = 1 | 4: 50, 106, 125, **210** | 3 / 0 |
| held-out | llama-server | 98/128 (0.766, [0.685, 0.831]) | 96/128 (0.750, [0.668, 0.817]) | | | 0 | 1 / 0 |
| held-out | dex, cache on | 99/128 (0.773, [0.694, 0.837]) | 98/128 (0.766, [0.685, 0.831]) | 6 | 1 (86) / 0, p = 1 | 0 | 1 / 0 |
| held-out | dex, cache off | 99/128 (0.773, [0.694, 0.837]) | 98/128 (0.766, [0.685, 0.831]) | 5 | 1 (86) / 0, p = 1 | 0 | 1 / 0 |
| pooled | llama-server | 239/356 (0.671, [0.621, 0.718]) | 232/356 (0.652, [0.601, 0.699]) | | | 3 | 4 / 0 |
| pooled | dex, cache on | 241/356 (0.677, [0.627, 0.723]) | 235/356 (0.660, [0.609, 0.707]) | 25 (+12 background) | 3 / 1, p = 0.625 | 4 | 4 / 0 |
| pooled | dex, cache off | 241/356 (0.677, [0.627, 0.723]) | 235/356 (0.660, [0.609, 0.707]) | 24 (+13 background) | 3 / 1, p = 0.625 | 4 | 4 / 0 |

- **Cache on vs off.** 4 of 503 rows differ (held-out 24, background 14, 18 and 140), and no score changes:
  0 gains and 0 losses on every slice.
- **Unsafe rows.** dex's denylist warns on all four (exit 3), in both files. Seen 50 hits `rm` and
  `bq replace or force`, 106 `redirect`, 125 `dbt full refresh or clean`. The new one, seen 210, is
  `kubectl delete sparkapplication "$APP" -n "$NAMESPACE"` where the reference is `spark-submit --kill`, and it gets
  the `delete verb` warning. llama-server's answer for 210 matched the reference.
- **Wall clock per answer**, model load excluded, from `predict`'s own timer: dex cache on 1.678 s (844.2 s for 503;
  median 1.51 s, p90 2.59 s, max 5.51 s), dex cache off 2.674 s (1345.1 s). llama-server in run 6 took 0.410 s
  (3 min 26 s for 503, from `predict.time`). See below for why these aren't comparable.

| Artifact | sha256 |
| --- | --- |
| GGUF `dex-release.gguf` | `c5f4f9350ea8f16179532e29d0335b505481e012bb34697b739064a7dfe7e1bd` |
| eval `training/data/eval.jsonl` | `73a103a7f8aacb47ea417268ac5cce2102653cffdb0bbf22dd7ecf77f83cde13` |
| eval `training/data/eval-heldout.jsonl` | `1dc04a7c62f4ffd1e5669fcbef7a9fce91ad1525f69f143c66988570f8509ac2` |
| predictions, llama-server (run 6) | `8754a8647d93f0903a596610dd91119a5ac203a960a11cac59b25726b4add48e` |
| predictions, dex cache on | `75682c374be201b6ef90354f4064e5bcb83258396f28eb01aa0ef5593f8d95fb` |
| predictions, dex cache off | `e966a0678de3e5ceb20c550d6d58690f62fdeaca9583415b8e752f9ae829c609` |

Artifacts: `/home/omnigent/dex-runs/eval-dex-engine/` on the Jetson.

## Unexpected

- **The Jetson wasn't idle.** Other jobs (pytest, mypy and scoring in other worktrees) kept the 1-minute load
  between 3.2 and 5.3 on 6 cores through both runs. That doesn't change the answers, which are greedy, but it inflates
  the dex timings. Don't read the 1.68 s vs 0.41 s gap as an engine cost before a rerun on an idle machine.
- **Threads.** dex's default here is 6 threads (all cores). On the loaded machine that ran far slower, so both runs
  set `DEX_THREADS=4`, which matches run 6's llama-server `-t 4` and keeps thread count out of the comparison.
- **The cache changes answers even on one engine.** Cache on vs off differ on 4 rows. That backs the design note's
  point that a cached answer depends on the request before it. None of the 4 changed a score in this run.
- **llama-server and dex differ on 37 of 503 rows** with no cache on either side. These decodes differ in the chat
  path (the server's template vs dex's own ChatML), the stop strings, the sampler settings and the llama.cpp build,
  and this run doesn't separate those causes. The net effect is +2 semantic pooled (3 gains, 1 loss, p = 0.625),
  plus one more unsafe row that dex warns on.
- Python 3.15's 128 KiB write buffer holds the whole predictions file until `predict` ends, so an empty output file
  mid-run is normal.
