# Training

The model learns one job: turn a request into a command, its values and its switches, on one line.
Everything for it lives in [training/](../training/); its [README](../training/README.md) is the full reference.

## The data

- **Command tables** say what each CLI can do. `onboard.py` generates them from the CLI's own parser and help; see
  [COMMANDS.md](../training/COMMANDS.md).
- **Requests** are in `training/pilot/`, written by hand: `train*.jsonl` to train on and `dev*.jsonl` to watch the training.
  `python training/pilot.py TABLES out.jsonl` refuses a row whose answer the table can't build, or with a value that isn't
  in the request.

`training/data/` and `training/tools/` hold the older data, in which the model wrote whole command lines. dex-model 0.2.0
was trained on it.

## The contract with dex

- System prompt: `SYSTEM` in `src/dex/prompt.py`, the only copy.
- User turn: the request between `<request>` and `</request>` lines.
- Answer: `rpk topic consume TOPIC=orders NUM=5`, the command, then `NAME=value` for each value, then switches; or `?`.

`pilot.py` and `finetune.py` build their prompts with `src/dex/prompt.py` and check answers with `src/dex/table.py`, so
training and dex can't drift apart. `tests/test_prompt.py` compares the bytes. A new prompt or table needs a new model.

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
uv run python training/pilot.py TABLES training/outputs/train.jsonl       # the rows, as finetune.py reads them
.venv/bin/python training/finetune/finetune.py --data training/outputs/train.jsonl   # train and merge into training/outputs/merged
.venv-convert/bin/python "$LLAMA_CPP/convert_hf_to_gguf.py" training/outputs/merged --outtype f16 --outfile training/outputs/dex-f16.gguf
$LLAMA_CPP/build/bin/llama-quantize training/outputs/dex-f16.gguf training/outputs/dex.gguf Q4_K_M   # or Q8_0; release builds: docs/releasing-the-model.md
QUICK_TABLES=TABLES uv run python training/quick.py run --structured training/outputs/dex.gguf training/outputs/answers.jsonl
DEX_MODEL="$PWD/training/outputs/dex.gguf" uv run dex "list my s3 buckets"
```

TABLES is the folder with every tool's generated table. `quick.py` runs its own requests through dex's engine and scores the
answers. [training/finetune/README.md](../training/finetune/README.md) explains each step.

### Comparable eval runs

This section is about the older data and `nl2sh.py`.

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
