# finetune

LoRA fine-tuning, adapter merge and GGUF export for the dex model: LoRA on Qwen2.5-Coder-0.5B-Instruct with
`../data/train.jsonl`, loss on the answer only, 512-token context. `finetune.py` builds every prompt with dex's own
`dex.prompt.render`, so training sees the bytes dex sends, and rejects a record whose system prompt isn't dex's.
The records' system prompt picks the answer format: `--data` takes the structured rows from `nl2sh.py table --train` as
they are ([docs/training.md](../../docs/training.md#train-and-convert)).

Run from the repo root. llama.cpp isn't vendored: `LLAMA_CPP` is your own checkout, built, with its convert
requirements installed (`pip install -r $LLAMA_CPP/requirements/requirements-convert_hf_to_gguf.txt`).

`--revision` selects a Hugging Face model revision. Use a Hugging Face commit SHA for a reproducible
run. A dex commit SHA identifies this repository and cannot be used as a Hugging Face model revision.
The default base, `Qwen/Qwen2.5-Coder-0.5B-Instruct`, is pinned to
`ea3f2471cf1b1f0db85067f1ef93848e38e88c25`. Other base models require an explicit `--revision`.

```sh
# 1. Train and merge. Writes the merged model and tokenizer to training/outputs/merged (git-ignored).
uv sync --extra train
uv run python training/finetune/finetune.py

# 2. Convert to GGUF and quantize (Q4_K_M, or Q8_0 for a larger, more exact model). The release build adds
#    --token-embedding-type q4_0; see docs/releasing-the-model.md.
python $LLAMA_CPP/convert_hf_to_gguf.py training/outputs/merged --outtype f16 --outfile training/outputs/dex-f16.gguf
$LLAMA_CPP/build/bin/llama-quantize training/outputs/dex-f16.gguf training/outputs/dex.gguf Q4_K_M

# 3. Serve it in the background and wait until it is ready.
$LLAMA_CPP/build/bin/llama-server -m training/outputs/dex.gguf --host 127.0.0.1 --port 8080 &
until curl -sf http://127.0.0.1:8080/health >/dev/null; do sleep 1; done

# 4. Score it on both eval slices (../data/eval.jsonl and ../data/eval-heldout.jsonl), then stop the server.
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
# RELEASE, step 1: pick the epoch on a check set ("Picking the epoch with a check set" below). About 35-42 min.
uv run python training/finetune/finetune.py --dev 300 --epochs 3 --save-total-limit 3
# RELEASE, step 2: all pairs, for the epoch count step 1 picked (E). Estimated 14-42 min through export and score.
uv run python training/finetune/finetune.py --epochs E --save-steps 100
```

The DEV subset run (measured: 4.7 min through merge, GGUF, quantize and eval) scored 6.1% exact on eval. It is a
smoke test of the pipeline, not a quality measure, and it under-trains the rarer templates. The subset is chosen
with `--seed`, so a rerun picks the same pairs.

`--save-steps N` writes a checkpoint every N optimizer steps and at the end. Use `--save-every-epoch`
to save at epoch boundaries instead. Both write the adapter, optimizer, scheduler, RNG state and
progress to `<out>-checkpoints/` (default `training/outputs/merged-checkpoints/`). The latest two
are kept by default. To retain all three checkpoints for a three-epoch comparison, pass
`--save-every-epoch --save-total-limit 3`. An out-of-memory error with epoch saving can lose up to
a full epoch (about 389 optimizer steps at the default settings). With neither schedule, periodic
saving is disabled.

The merge happens after training. Rerun the same command with `--resume` to carry on from the
latest checkpoint. The first saving run writes `run.json` with the base model and revision, hashes of
the data file and the subset, the seed, `--max-len` and the LoRA settings. On resume, use the same
revision string recorded in that file, including an explicit `--revision main` for old runs recorded
with that value. `--resume` stops and names each field that differs. A new saving run refuses a
checkpoint directory that already holds a run. Resume it or choose another `--out`.

### Picking the epoch with a check set

`--dev N` holds out N training pairs as a check set and scores it after each epoch. It then merges the epoch with
the lowest loss on it, not simply the last one. The check set takes at most one pair per template, spread over the
tools like `--subset`. Training pairs of the same template whose request shares half its words with a check request
are dropped as well, as `nl2sh.py merge` does for the held-out slice, so the check set measures new phrasings, not
recall. `--dev 300` holds out 300 pairs and drops another 251 from the current 8,332. `--dev` saves a checkpoint
at every epoch, so it can't be combined with `--save-steps`. The run prints each epoch's check set loss and writes
the check set to `<out>-checkpoints/dev.jsonl`.

Run 3a's training loss fell to 0.05 by epoch 3, which suggests the model memorizes the templates. To choose the
number of epochs for a release, train once with `--dev 300 --epochs 3 --save-total-limit 3` and read the check
set losses. Then either ship that run, which already merged the best epoch, or retrain on all pairs for that many
epochs:

```sh
uv run python training/finetune/finetune.py --dev 300 --epochs 3 --save-total-limit 3
```

### Preference stage (DPO)

After an SFT run, a second run can train on `../data/prefs.jsonl` (built by `nl2sh.py prefs`, see
`docs/designs/preference-pairs.md`): each record is a training request, its answer, and a rejected answer made by
rule. `--prefs` loads the merged SFT model as the base, scores both answers of every pair with it once, then trains
a new adapter with the DPO loss and merges it. It trains on every pair, so `--dev` and `--subset` don't apply; the
default is one epoch and `--beta 0.1`. Export and score the result as any other run.

```sh
uv run python training/finetune/finetune.py --prefs training/data/prefs.jsonl \
  --base training/outputs/merged --revision local --out training/outputs/merged-dpo
```

`prefs.jsonl` holds written-out commands under the old system prompt, so don't use it on a model trained on the
structured rows. That stage would need pairs in the structured format.

The DPO stage's memory and time on the Jetson aren't measured yet; the note's budget is under 6 GiB and 60 minutes.

Training runs in one process on one GPU. `finetune.py` stops under `torchrun`, `accelerate launch` or with several
GPUs visible (set `CUDA_VISIBLE_DEVICES=0`).

### Jetson Orin Nano

- The locked PyPI torch works with the Jetson's CUDA 13.2. Before a run, check that it sees the GPU:
  `uv run python -c "import torch; print(torch.cuda.is_available())"` must print `True`, or training falls back to
  the CPU in FP32.
- If memory runs short (other programs, or swap already in use), use `--batch 8 --grad-accum 2`: the same
  effective batch of 16, about 17% slower.

### Faster eval

`llama-server -np 4` serves four requests at once (give it `-c 4096`, 1,024 tokens per slot, and `-ngl 99`), and
`nl2sh.py predict --workers 4` keeps all four busy. The predictions file is the same set of rows, in eval order, as
with one worker. Four concurrent predict shards scored all 246 eval pairs in 75 s instead of 122 s. Use the extra
slots only for a quick look: concurrent requests are batched together, which can change greedy answers, so runs you
compare (and the release gate) should use `-np 1` and the default `--workers 1`.

`predict` stops at any newline, while dex stops at a blank line or `</request>`, so eval can hide trailing text that
dex would show.

The GGUF ships in the `dex-model` package, built by `training/package/package_model.py` (see
`docs/releasing-the-model.md` and `docs/designs/design_draft.md`, section 11).
