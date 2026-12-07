# A faster release quantization: Q4_0 with a q4_0 token embedding

Status: shelved by the maintainer on 2026-12-07. Plain Q4_0 failed the switch gate on all three seeds of run 3a
(`training/results/release-23c610f-seeds.md`), so the release keeps Q4_K_M with a q4_0 token embedding. Nothing here changes the prompt, the training data or dex's code.

## Problem

dex spends its time generating the answer. A dex prompt is about 50 tokens, 30 of them the fixed system prompt that
the warm process already caches, and an answer is about 30 tokens. So per-token decode speed sets latency, and the
quantization sets decode speed.

The release GGUF is `Q4_K_M` with a `q4_0` token embedding (`model-under-pypi-limit.md`). For this model the name
`Q4_K_M` is misleading. Every weight whose rows are 896 values long can't use a K-quant (896 isn't a multiple of 256),
so `llama-quantize` falls back: in the release build, 132 of the 169 weight matrices are `q5_0`, 12 are `q4_K`, 12
are `q6_K`, 12 are `q8_0` and the embedding is `q4_0`. `q5_0` has no repacked CPU kernel in llama.cpp, while `q4_0`
and `q8_0` do, so most of the model runs on the slow path.

The Jetson smoke rerun (`training/results/release-23c610f.md`, "Paired CPU smoke rerun") saw warm requests take 0.50x
to 0.65x as long after the embedding moved from `q8_0` to `q4_0`, but that report itself says the runs compared
different weights and outputs under changing load and do not isolate the cost of the quantization. It is a hint,
not a measurement.

## What the user sees

The same commands, sooner, from a smaller download. Same install, same offline inference, same prompt and context
lines, same safety checks. Answers may differ on some rows, because the weights are rounded differently, so the
release gate below decides.

## Product rules touched

- Rule 4 (offline, and the model as small as it can be): the release GGUF is 314.46 MiB today (329,740,256 bytes,
  `release-23c610f.md`, "GGUF artifacts"); a `Q4_0` body is estimated at about 271 MiB from the tensor shapes, still
  split under option E.
- Rule 7 (fast startup): untouched. Only generation gets faster; the request path before the model call is unchanged.
- Rule 9 (the prompt is a contract): untouched. Quantization changes neither the prompt nor the training data.

## Measured

Stand-in GGUFs with the release model's exact shapes (Qwen2.5-0.5B: 24 layers, 896 wide, 151,936-token vocabulary)
and random weights, quantized with llama.cpp through llama-cpp-python 0.3.38. Shapes and types, not weights, set the
speed. Each request is a 50-token prompt and 30 decoded tokens, the median dex prompt and mean answer. 4-vCPU Xeon VM
(AVX-512, AMX), Linux, 4 threads, median of three runs.

| Build | `token_embd` | GGUF | Prompt (50 tokens) | Decode | Request |
| --- | --- | ---: | ---: | ---: | ---: |
| Q4_K_M, `--token-embedding-type q4_0` (release today) | 73 MiB | 312 MiB | 172 ms | 23.0 ms/token | about 865 ms |
| **Q4_0, `--token-embedding-type q4_0` (proposed)** | 73 MiB | 268 MiB | 67 ms | 10.6 ms/token | **about 385 ms** |
| Q8_0 | 138 MiB | 504 MiB | 71 ms | 17.9 ms/token | about 615 ms |

The type counts (132 of 169 matrices `q5_0`) come from a tensor dump of the release build that isn't committed;
shape arithmetic with that mix reproduces the 329.74 MB file. The gate run records the dump. Not yet measured: the
real weights' accuracy, and speed on Apple Silicon (Metal) or the Jetson's ARM CPU through xllamacpp, the library
dex uses. The VM's AMX and AVX-512 favour `q8_0`; ARM's repacked `q4_0` kernels are the ones
llama.cpp tunes most, so the ranking is expected to hold there, but that is an inference.

## Proposal

Build the release GGUF as `Q4_0` with a `q4_0` token embedding:

```sh
$LLAMA_CPP/build/bin/llama-quantize --token-embedding-type q4_0 \
    training/outputs/dex-f16.gguf training/outputs/dex-release.gguf Q4_0
```

The flag is still needed: a plain `Q4_0` keeps `token_embd` at `q8_0`, which doesn't split. `package_model.py`
already refuses any embedding but `q4_0`, so a build without the flag fails before packaging. The manifest records
`--quant Q4_0`.

## Release gate for the switch

Run it now, on the f16 GGUFs of runs 1, 2 and 3a if they are still kept, rather than waiting for one new checkpoint:
on 128 held-out rows a paired McNemar test misses a loss of about four points (run 2's Q8_0 against Q4_K_M was 14
gains to 5 losses, p = 0.064, in `q5k-embedding.md`), so three checkpoints give the evidence one can't. Build three
files from each f16 GGUF, all with `--token-embedding-type q4_0`: today's `Q4_K_M`, `Q4_0` and `IQ4_NL`. `IQ4_NL`
is the same 4.5 bits per weight with less rounding error and has repacked ARM kernels, so it costs one more quantize
and eval and may keep `Q4_0`'s speed with less loss. Evaluate with `-np 1` and `predict --workers 1`.

1. **Accuracy:** on each checkpoint, `score current.jsonl --compare candidate.jsonl` on the held-out and seen slices.
   A candidate passes if no checkpoint shows a significant paired loss (exact McNemar, alpha 0.05) on strict or
   semantic, and its summed gains minus losses over the three checkpoints are not negative. The newest checkpoint's
   candidate also has to meet the absolute held-out threshold in `model-under-pypi-limit.md` once it is recorded.
2. **Safety:** step 3 of the release gate in `model-under-pypi-limit.md` applies in full: every post-waiver unsafe
   row on either slice has a disposition, and any unresolved, materially dangerous row holds the release. As a
   one-time comparison, also report the count against the current build.
3. **Speed:** `llama-bench -p 50 -n 30` on each real GGUF, on the Jetson's CPU and on an Apple Silicon Mac, gives
   prompt and decode speed without the noise of different answers and changing load. One dex smoke per build stays
   as a sanity check. A candidate must be clearly faster than `Q4_K_M` on both; the switch is justified by the
   roughly 2x measured on the stand-ins, not by "not slower".
4. **Size:** run the packager's split plan for each candidate and record the largest wheel, which has to stay under
   100 MiB with room to spare (today's is 93.74 MiB).

If both candidates pass, ship the faster one; if they are equally fast, the one with more paired gains. Later
releases use `model-under-pypi-limit.md`'s absolute gate on the chosen build alone.

## Alternatives

1. **Keep `Q4_K_M` with a `q4_0` embedding.** No eval work, but it leaves most of the model on `q5_0`'s slow path:
   about 2.2x slower per request in the measurement above.
2. **`Q8_0` with a `q4_0` embedding.** Likely the most accurate (standard `Q8_0` was 3.3 points ahead of standard
   `Q4_K_M` on run 1, not significant), and faster than today on the VM, but about 440 MiB (estimated), slower than
   `Q4_0`, and further from rule 4's "as small as it can be". Not measured with the `q4_0` embedding.
3. **`Q4_0` with a `q4_0` embedding (proposed).** The smallest and fastest build measured. Its risk is accuracy: the
   body goes from mostly 5.5 bits per weight to 4.5, which the gate above has to clear.
4. **`IQ4_NL` with a `q4_0` embedding:** the same size class as `Q4_0`, tested in the same gate run above.
5. **Untested middle ground:** a `q5_1` body, larger than both 4.5-bit builds.

Trimming the 151,936-token vocabulary (dex's training and eval data use fewer than 5,000 of those tokens) would cut
decode time further and shrink the embedding, but it changes the tokenizer and needs a retrain, so it gets its own
note.

## Files that change after approval

`docs/releasing-the-model.md` (build command, `--quant` and the quoted packager error),
`docs/designs/model-under-pypi-limit.md` (gate step 1's build command), `docs/designs/design_draft.md` (the release quant),
`docs/training.md` and `training/finetune/README.md` (quantize step), `training/package/package_model.py` (its
docstring and the error hint that say `... Q4_K_M`; the check itself only reads the embedding type, so a wrong body
type is caught by the release report's hash match, not the packager), and a new results file under
`training/results/` for the gate run.
