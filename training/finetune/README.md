# finetune

LoRA fine-tuning, adapter merge and GGUF export for the dex model: LoRA on Qwen2.5-Coder-0.5B-Instruct with
`../data/train.jsonl`, loss on the answer only, 512-token context. `finetune.py` builds every prompt with dex's own
`dex.prompt.render`, so training sees the bytes dex sends, and rejects a record whose system prompt isn't dex's.

Run from the repo root. llama.cpp isn't vendored: `LLAMA_CPP` is your own checkout, built, with its convert
requirements installed (`pip install -r $LLAMA_CPP/requirements/requirements-convert_hf_to_gguf.txt`).

```sh
# 1. Train and merge. Writes the merged model and tokenizer to training/outputs/merged (git-ignored).
#    Pin the base with --revision <commit>; see --help for the other options.
uv sync --extra train
uv run python training/finetune/finetune.py

# 2. Convert to GGUF and quantize (Q4_K_M, or Q8_0 for a larger, more exact model).
python $LLAMA_CPP/convert_hf_to_gguf.py training/outputs/merged --outtype f16 --outfile training/outputs/dex-f16.gguf
$LLAMA_CPP/build/bin/llama-quantize training/outputs/dex-f16.gguf training/outputs/dex.gguf Q4_K_M

# 3. Serve it in the background and wait until it is ready.
$LLAMA_CPP/build/bin/llama-server -m training/outputs/dex.gguf --host 127.0.0.1 --port 8080 &
until curl -sf http://127.0.0.1:8080/health >/dev/null; do sleep 1; done

# 4. Score it on ../data/eval.jsonl, then stop the server.
uv run python training/nl2sh.py predict --endpoint http://127.0.0.1:8080/v1 --out training/outputs/predictions.jsonl
uv run python training/nl2sh.py score training/outputs/predictions.jsonl
kill %1

# 5. Try it in dex (stop a running warm process first so the new model loads).
uv run dex --stop
DEX_MODEL="$PWD/training/outputs/dex.gguf" uv run dex "list my s3 buckets"
```

## Training speed and recipes

The loss runs the LM head and an FP32 cross-entropy only on the positions that predict an answer token, 32 tokens
at a time (`--loss-chunk`), recomputing each chunk in backward, so a batch's full-vocabulary logits are never held
at once. It is normalized by the answer tokens of the whole optimizer step, so with `--grad-accum` it is still the
mean cross-entropy per answer token. Activation checkpointing (`--no-checkpointing` to turn off) and length-grouped
batches (`--no-group-by-length`) are on by default. Together they fit batch 16 on an 8 GB Jetson Orin Nano. Attention
is PyTorch SDPA.

On a Jetson Orin Nano 8 GB (bf16, rank 16, effective batch 16), pairs/s and memory were measured over 25-step
manual-loop benchmarks of this loss, not with Trainer. The 3-epoch times are estimated from that throughput; no
3-epoch run was done:

| Setup | pairs/s | Peak allocated GiB | 3 epochs, training only (estimated) |
|---|---:|---:|---:|
| Before: full logits, batch 2 x 8 accumulated | 1.8-3.5 | 2.40 | 89-176 min |
| Answer-only chunked loss + activation checkpointing, batch 16 | 9.86 | 1.54 | 32 min |
| Same, batch 8 x 2 accumulated (fallback) | 8.18 | 1.26 | 38 min |

Liger's fused cross-entropy was slower (3.4 pairs/s) and `torch.compile` pushed the Jetson into swap, so neither is
used. Answer-only loss tracks the full-logit loss closely (first step 2.19766 vs 2.19769). Only the DEV pipeline
below was timed end to end; whether RELEASE matches the old recipe's quality is untested.

```sh
# DEV, about 5 min end to end on the Jetson: 1,500 pairs spread evenly over all 39 tools, one epoch.
uv run python training/finetune/finetune.py --subset 1500 --epochs 1 --lr 5e-4 --lr-schedule constant
# DEV on all data, one epoch: an estimated 14-18 min to a score (not measured).
uv run python training/finetune/finetune.py --epochs 1
# RELEASE: the defaults, 3 epochs on all data. Estimated 35-42 min through export and score on the Jetson.
uv run python training/finetune/finetune.py --save-steps 100
```

The DEV subset run (measured: 4.7 min through merge, GGUF, quantize and eval) scored 6.1% exact on eval. It is a
smoke test of the pipeline, not a quality measure, and it under-trains the rarer templates. The subset is chosen
with `--seed`, so a rerun picks the same pairs.

`--save-steps N` writes a checkpoint every N optimizer steps (and at the end) to `<out>-checkpoints/`, by default
`training/outputs/merged-checkpoints/`: the adapter, optimizer, scheduler, RNG state and progress, the last two kept.
The merge only happens after training, so an out-of-memory error loses at most N steps. Rerun the same command
with `--resume` to carry on from the latest checkpoint. The first run writes `run.json` there with the base model and
revision, hashes of the data file and the subset, the seed, `--max-len` and the LoRA settings; `--resume` stops and
names each field that differs. A new run with `--save-steps` refuses a checkpoint directory that already holds a run:
resume it, or delete it or choose another `--out`.

Training runs in one process on one GPU. `finetune.py` stops under `torchrun`, `accelerate launch` or with several
GPUs visible (set `CUDA_VISIBLE_DEVICES=0`).

### Jetson Orin Nano

- The locked PyPI torch works with the Jetson's CUDA 13.2. Before a run, check that it sees the GPU:
  `uv run python -c "import torch; print(torch.cuda.is_available())"` must print `True`, or training falls back to
  the CPU in FP32.
- If memory runs short (other programs, or swap already in use), use `--batch 8 --grad-accum 2`: the same
  effective batch of 16, about 17% slower.

### Faster eval

`llama-server -np 4` serves four requests at once (give it `-c 4096`, 1,024 tokens per slot, and `-ngl 99`). Four
concurrent predict shards scored all 246 eval pairs in 75 s instead of 122 s. `nl2sh.py predict` sends one request
at a time and has no option to shard, so it doesn't use the extra slots yet. That needs a `--workers N` option in
`predict` (or `--shard i/N`) that splits `data/eval.jsonl`, runs the shards concurrently and writes one predictions
file with each eval pair exactly once. That change belongs in `nl2sh.py`, not here.

`predict` stops at any newline, while dex stops at a blank line or `</request>`, so eval can hide trailing text that
dex would show.

The GGUF ships as `dex.gguf` in the `dex-model` package (see `docs/designs/design_draft.md`, section 11).
