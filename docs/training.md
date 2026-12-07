# Training

The model learns one job: turn a request (plus optional context lines) into one values-first command line.
Everything for it lives in [training/](../training/); its [README](../training/README.md) is the full reference.

## The data

`training/tools/*.yaml` holds 1,127 templates for 39 CLIs, written from each CLI's docs or source. `nl2sh.py build`
expands them into 5,437 training, 228 seen eval and 128 held-out eval pairs in `training/data/`, checking every
command with `bash -n` and, where the CLI can run offline, with the CLI's own parser on each pinned version.
`data/` is committed, so fine-tuning needs neither the validators nor the per-version CLI installs.

Eval has two slices. The seen slice (`data/eval.jsonl`) holds out request phrasings, but most of its reference
commands also appear in train, so it mostly measures recall. The held-out slice (`data/eval-heldout.jsonl`)
holds out template instances with values the request names, and the merge fails if any train answer equals or
would score as one of its references. It measures new values in known command shapes. Release gates use the
held-out slice; see [Eval slices](../training/README.md#eval-slices).

## The contract with dex

- System prompt: `Turn the request into one bash command. Put editable values first as VAR=value, then && and the command.`
- User turn: context lines, a blank line, then the request between `<request>` and `</request>` lines.
- Answer: one line, values first, joined with `&&`.

`src/dex/prompt.py` and `src/dex/context.py` produce exactly this. `tests/test_prompt.py` rebuilds every eval
user turn with dex's own code and fails on any byte of difference, and checks that each context line dex can write
also appears in the training data.

## Fine-tuning

LoRA on Qwen2.5-Coder-0.5B-Instruct, loss on the answer only, at a 512-token context.
`training/finetune/finetune.py` builds each prompt with `dex.prompt.render`, so training sees the bytes dex sends,
then merges the adapter. From the repo root, with `LLAMA_CPP` set to your own built llama.cpp checkout:

```sh
uv sync --extra train
uv run python training/finetune/finetune.py          # train and merge into training/outputs/merged
python $LLAMA_CPP/convert_hf_to_gguf.py training/outputs/merged --outtype f16 --outfile training/outputs/dex-f16.gguf
$LLAMA_CPP/build/bin/llama-quantize training/outputs/dex-f16.gguf training/outputs/dex.gguf Q4_K_M   # or Q8_0
$LLAMA_CPP/build/bin/llama-server -m training/outputs/dex.gguf --host 127.0.0.1 --port 8080 &
until curl -sf http://127.0.0.1:8080/health >/dev/null; do sleep 1; done
uv run python training/nl2sh.py predict --endpoint http://127.0.0.1:8080/v1 --out training/outputs/predictions.jsonl
uv run python training/nl2sh.py score training/outputs/predictions.jsonl
kill %1
uv run dex --stop                                    # so the warm process loads the new model
DEX_MODEL="$PWD/training/outputs/dex.gguf" uv run dex "list my s3 buckets"
```

`predict` stops at any newline, while dex stops at a blank line or `</request>`, so eval can hide trailing text that
dex would show. [training/finetune/README.md](../training/finetune/README.md) explains each step.

The loss is computed on the answer tokens only, in small chunks, with activation checkpointing, so batch 16 fits on
an 8 GB Jetson Orin Nano at about 10 pairs/s. From that throughput, measured over short benchmark loops, a
3-epoch run is estimated at about 32 min of training there, down from an estimated 89 min; no 3-epoch run was
timed, and its quality against the old recipe is untested. Recipes on the Jetson:

- **DEV**, measured at about 5 min end to end: `--subset 1500 --epochs 1 --lr 5e-4 --lr-schedule constant`. Its
  6.1% exact score shows the pipeline works, not how good the model is.
- **DEV on all data**: `--epochs 1`, an estimated 14-18 min to a score.
- **RELEASE**: the defaults (3 epochs), an estimated 35-42 min through export and score. Add `--save-steps 100` to
  keep resumable checkpoints, and `--resume` to carry on after a crash; it refuses checkpoints from a different
  base, data, subset, seed, max length or LoRA setting. Training runs in one process on one GPU.

Check `torch.cuda.is_available()` first; the locked PyPI torch works with the Jetson's CUDA 13.2. If memory runs
short, `--batch 8 --grad-accum 2` keeps the effective batch of 16. The finetune README has the measurements and
what a faster, sharded eval needs.

Before the size is final, the 0.5B model gets an accuracy gate (the pass rate on the held-out eval slice) and a
latency measurement on an Apple Silicon Mac, next to a smaller and a larger candidate.
