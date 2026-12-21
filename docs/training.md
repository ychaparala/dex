# Training

The model learns one job: turn a request (plus optional context lines) into one values-first command line.
Everything for it lives in [training/](../training/); its [README](../training/README.md) is the full reference.

## The data

`training/tools/*.yaml` holds 1,127 templates for 39 CLIs, written from each CLI's docs or source. `nl2sh.py build`
expands them into 8,332 training, 228 seen eval and 128 held-out eval pairs in `training/data/`, checking every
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

That is the shipped model's format. The structured format run 7 trains is the other entry in `prompt.SYSTEMS`, off
until `prompt.STRUCTURED` is set; see [The structured format](../training/README.md#the-structured-format).

## Fine-tuning

LoRA on Qwen2.5-Coder-0.5B-Instruct, loss on the answer only, at a 512-token context.
`training/finetune/finetune.py` builds each prompt with `dex.prompt.render`, so training sees the bytes dex sends,
then merges the adapter.

### Offline Jetson setup

From the repo root, use the populated Jetson uv cache (`uv cache dir`) and the two installed Python versions
from release run 6. Set `LLAMA_CPP` to the built llama.cpp b12977 checkout
(`1579b02545274244eb159d204218d8dfab37baf0`). The converter uses that checkout's gguf-py and a separate
environment because the cache has SentencePiece 0.2.3 for Python 3.14 but lacks its Python 3.12 wheel.
The converter requirements freeze run 6's Linux aarch64 packages, including the CUDA 13.2 build of torch 2.15.0.

```sh
UV_PYTHON=3.12.16 uv sync --locked --offline --extra train
.venv/bin/python -c 'import torch, transformers, peft, trl'
uv venv --offline --python 3.14.10 .venv-convert
uv pip sync --offline --python .venv-convert/bin/python training/finetune/requirements-convert.txt
.venv-convert/bin/python "$LLAMA_CPP/convert_hf_to_gguf.py" --help
```

Keep Transformers at 5.24.1 until a clean offline sync and import check pass with the proposed update.
For offline training, cache the pinned base model snapshot first and set `HF_HUB_OFFLINE=1`.

### Train and convert

```sh
.venv/bin/python training/finetune/finetune.py          # train and merge into training/outputs/merged
.venv-convert/bin/python "$LLAMA_CPP/convert_hf_to_gguf.py" training/outputs/merged --outtype f16 --outfile training/outputs/dex-f16.gguf
$LLAMA_CPP/build/bin/llama-quantize training/outputs/dex-f16.gguf training/outputs/dex.gguf Q4_K_M   # or Q8_0; release builds: docs/releasing-the-model.md
$LLAMA_CPP/build/bin/llama-server -m training/outputs/dex.gguf --host 127.0.0.1 --port 8080 &
until curl -sf http://127.0.0.1:8080/health >/dev/null; do sleep 1; done
uv run python training/nl2sh.py predict --endpoint http://127.0.0.1:8080/v1 --out training/outputs/predictions.jsonl
uv run python training/nl2sh.py score training/outputs/predictions.jsonl
kill %1
uv run dex --stop                                    # so the warm process loads the new model
DEX_MODEL="$PWD/training/outputs/dex.gguf" uv run dex "list my s3 buckets"
```

To train the structured format, write its table, rows and index first, train on those rows, and give `predict` that table
and index:

```sh
uv run python training/nl2sh.py table --out training/outputs/templates.json
.venv/bin/python training/nl2sh.py lists --out training/outputs   # needs the train extra, for the tokenizer
.venv/bin/python training/finetune/finetune.py --data training/outputs/train.jsonl
uv run python training/nl2sh.py predict --engine dex --model training/outputs/dex.gguf \
    --table training/outputs/templates.json --index training/outputs/search.json.z --out training/outputs/predictions.jsonl
```

`predict` stops at any newline, while dex stops at a blank line or `</request>`, so eval can hide trailing text that
dex would show. [training/finetune/README.md](../training/finetune/README.md) explains each step.

### Comparable eval runs

`score` is deterministic: the same predictions give identical reports whatever the row order or `PYTHONHASHSEED`,
apart from the predictions file's path and SHA-256, which change with its bytes. Run-to-run differences come from the
predictions and from the eval's size.

- **Predictions.** `predict` asks for greedy decoding (`temperature 0`, `top_k 1`) and turns off prompt caching, so a
  row's answer doesn't depend on the rows before it. Serve with one slot (`-np 1`): with more slots, llama.cpp
  batches concurrent requests together and a different batch can change a greedy answer. Keep the backend, the
  llama.cpp build and the thread count fixed between runs you compare. CUDA and CPU builds round differently.
- **Pin what you compare.** Every score report prints the SHA-256 of `eval.jsonl` and of the predictions file.
  Record the GGUF's SHA-256 and the llama.cpp build beside them, and compare only runs on the same eval hash.
- **Noise.** With 228 rows, one model's normalized match has a 95% interval about 6 points either side. Compare two
  models on the same rows with `score first.jsonl --compare second.jsonl`, which counts the rows each one gains and
  loses and gives an exact McNemar p. Treat a change as real when that p is below 0.05, not when the headline moves.
- **Training.** `finetune.py --seed` fixes the data order and initialisation, but CUDA kernels are not
  deterministic, so two trainings with the same seed can still differ by a few rows. To tell a data change from that
  noise, train each side with two or three seeds and compare the paired results.

The loss is computed on the answer tokens only, in small chunks, with activation checkpointing, so batch 16 fits on
an 8 GB Jetson Orin Nano at about 10 pairs/s. From that throughput, measured over short benchmark loops, a
3-epoch run is estimated at about 32 min of training there, down from an estimated 89 min; no 3-epoch run was
timed, and its quality against the old recipe is untested. Recipes on the Jetson:

- **DEV**, measured at about 5 min end to end: `--subset 1500 --epochs 1 --lr 5e-4 --lr-schedule constant`. Its
  6.1% exact score shows the pipeline works, not how good the model is.
- **DEV on all data**: `--epochs 1`, an estimated 14-18 min to a score.
- **RELEASE**, in two runs. First `--dev 300 --epochs 3 --save-total-limit 3`, which holds out a check set, scores
  it after each epoch and merges the epoch with the lowest check-set loss; note which epoch that was. Then train on
  all pairs for that many epochs: `--epochs E --save-steps 100`, an estimated 14-42 min through export and score
  for one to three epochs. Run 3a's training loss reached 0.05 by epoch 3, so the default three epochs may overfit;
  the first run decides instead of a guess. `--save-steps 100` keeps resumable checkpoints, and `--resume` carries on
  after a crash; it refuses checkpoints from a different base, data, subset, seed, max length or LoRA setting.
  Training runs in one process on one GPU.

Check `torch.cuda.is_available()` first; the locked PyPI torch works with the Jetson's CUDA 13.2. If memory runs
short, `--batch 8 --grad-accum 2` keeps the effective batch of 16. The finetune README has the measurements and
how `predict --workers` speeds up a quick eval.

Before the size is final, the 0.5B model gets an accuracy gate (the pass rate on the held-out eval slice) and a
latency measurement on an Apple Silicon Mac, next to a smaller and a larger candidate.
