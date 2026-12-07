# dex release training at 7f733e0

## Run

- Source `7f733e049dcb534b6e4ff6ff21397960fd1b1123`. The trainer retained all 5,733 training
  pairs. The pinned eval has 228 pairs across 39 tools. Of the 228 eval reference commands,
  212 occur verbatim in train, so this set primarily measures generalization to held-out phrasings.
- Train SHA-256 `aa116877610c009073f6ade95a426d5fd59bbffe397d95e2976265a6ecb3fe6e`.
  Eval SHA-256 `cddc7a44e7ef832c4faec626f6079a31991c81130182e7f773517dc6a63d80ee`.
- Base `Qwen/Qwen2.5-Coder-0.5B-Instruct` at upstream commit
  `ea3f2471cf1b1f0db85067f1ef93848e38e88c25`. The training argument and the checkpoint
  `run.json` record that commit. All seven cached model and tokenizer files matched the first
  run's recorded upstream Git blob or LFS SHA-256 hashes.
- Jetson Orin Nano 8 GB, Python 3.12.16, PyTorch 2.15.0+cu132, Transformers 5.24.1,
  PEFT 0.22.0, CUDA 13.2, llama.cpp b12977 (`1579b0254`) and xllamacpp 2026.11.12361.
- Three epochs, batch 16, gradient accumulation 1, seed 0 and a 512-token limit. LoRA rank 16,
  alpha 32, dropout 0.05 and all linear layers. BF16 with SDPA, dex-rendered prompts, answer-only
  FP32 cross-entropy in 32-token chunks, activation checkpointing and length grouping. Fused AdamW
  at `2e-4` with cosine decay, 3% warmup, zero weight decay and gradient clipping at 1.0. The trainer
  saved and retained one checkpoint per epoch.

## Commands

Run these from the release worktree with the offline cache and measurement wrappers from
[the first release run](release-3766795.md). The llama.cpp tools are under `/tmp/jetson-probe`.
The second run uses the pinned upstream model revision and retains three epoch checkpoints.
The probe directory had been cleared. The restored CPU and CUDA archives matched the b12977
release digests. The converter used Python 3.14.10, PyTorch 2.15.0, Transformers 5.24.1,
NumPy 2.5.5 and SentencePiece 0.2.3. Its first two attempts stopped due to a missing
SentencePiece dependency and a tokenizer format error under Transformers 4.57.6. Elapsed
training-through-eval wall time includes restoring the converter environment and both retries.

```bash
cd /home/omnigent/projects/dex-wt/release-run-2
ARTIFACTS=/home/omnigent/dex-runs/release-3766795
BASELINE=/home/omnigent/dex-runs/rescore-context-gaps
RUN=/home/omnigent/dex-runs/release-7f733e0
PROBE=/tmp/jetson-probe
mkdir -p "$RUN"
cp "$ARTIFACTS/measure-train.py" "$RUN/"
sha256sum training/data/{train,eval}.jsonl > "$RUN/data.sha256"
uv sync --locked --extra train --python 3.12
export OMP_NUM_THREADS=1 TOKENIZERS_PARALLELISM=false
export CUDA_VISIBLE_DEVICES=0 HF_HUB_CACHE="$ARTIFACTS/hf" HF_HUB_OFFLINE=1 TQDM_DISABLE=1
uv run --no-sync python -u "$RUN/measure-train.py" training/finetune/finetune.py \
  --revision ea3f2471cf1b1f0db85067f1ef93848e38e88c25 \
  --save-every-epoch --save-total-limit 3 --out "$RUN/merged"
"$PROBE/pypi/bin/python" "$PROBE/llama.cpp/convert_hf_to_gguf.py" \
  "$RUN/merged" --outtype f16 --outfile "$RUN/dex-f16.gguf"
for QUANT in Q4_K_M Q8_0; do
  "$PROBE/llama-cpu/llama-b12977/llama-quantize" \
    "$RUN/dex-f16.gguf" "$RUN/dex-$QUANT.gguf" "$QUANT" 2
  mkdir -p "$RUN/$QUANT"
  LD_LIBRARY_PATH="$PROBE/pypi/lib/python3.14/site-packages/nvidia/cu13/lib" \
    "$PROBE/llama-cuda-prebuilt/llama-b12977/llama-server" -m "$RUN/dex-$QUANT.gguf" \
    --host 127.0.0.1 --port 18085 -ngl 99 -c 1024 -np 1 -t 4 --alias local \
    > "$RUN/$QUANT/server.log" 2>&1 &
  SERVER=$!
  until curl -fsS http://127.0.0.1:18085/health >/dev/null; do
    kill -0 "$SERVER" || exit 1
    sleep 1
  done
  uv run --no-sync python "$ARTIFACTS/timed-predict.py" "$RUN/$QUANT/requests.jsonl" \
    training/nl2sh.py predict --endpoint http://127.0.0.1:18085/v1 \
    --model local --out "$RUN/$QUANT/predictions.jsonl"
  kill "$SERVER"
  wait "$SERVER" || true
  uv run --no-sync python training/nl2sh.py score "$RUN/$QUANT/predictions.jsonl"
  uv run --no-sync python training/nl2sh.py score "$BASELINE/$QUANT/predictions.jsonl" \
    --compare "$RUN/$QUANT/predictions.jsonl"
done
```

The comparison uses the first-run GGUFs' predictions stored in `rescore-context-gaps`. Each
baseline file covers the pinned 228 requests in order. The rescore used the semantic and safety
scorer on current main. The predictor submits one request at a time and stops at the first
newline. The harness treats predictions as text.

Each epoch adapter was merged with the same pinned BF16 base with PEFT's `merge_and_unload()`,
then converted to f16 and quantized to Q4_K_M. The same server and scoring commands ran on each
epoch model.

## Timing and loss

Training and merge took **1638.9 s**, from 2026-12-06T19:38:29Z to
2026-12-06T20:05:48Z. PyTorch recorded **1.64 GiB**
peak CUDA allocation and **1.74 GiB** reserved.
The Jetson uses shared CPU and GPU memory. These counters measure PyTorch's CUDA allocator.
Elapsed wall time from the training wrapper's start through the two release quant evaluations
was **1981 s**.
Conversion took 14.574 s. Q4_K_M and Q8_0 quantization took
7.737 s and 3.566 s. Their serve/predict/score
stages took 102.015 s and 95.871 s.

| Epoch | Checkpoint | Mean logged loss | Last logged loss | Last logged step |
| --- | ---: | ---: | ---: | ---: |
| 1 | checkpoint-359 | 0.7001 | 0.3215 | 340 |
| 2 | checkpoint-718 | 0.1797 | 0.1055 | 700 |
| 3 | checkpoint-1077 | 0.0462 | 0.0342 | 1060 |

## Evaluation

The rescoring source is main at `843f8c7260ea3f7d801274d18406b14dca1da176`. The current eval
SHA-256 is `e1a52cc1890c98917444e3be2e49b0bfde4e528583f7ec932281e0d7567889b3`.
Removing the alternates and waivers makes all 228 parsed rows identical to the training-time
eval. The prompts, primary references and row order match. All four saved prediction files cover
the same 228 requests in order. We reused those predictions and applied the current scorer.

Rates include 95% Wilson intervals. Waivers apply only to the reviewed prediction on that row.

| Metric | First Q4_K_M | First Q8_0 | Second Q4_K_M | Second Q8_0 |
| --- | --- | --- | --- | --- |
| exact | 86/228 (37.7%, [31.7%, 44.2%]) | 94/228 (41.2%, [35.0%, 47.7%]) | 84/228 (36.8%, [30.8%, 43.3%]) | 89/228 (39.0%, [32.9%, 45.5%]) |
| normalized | 86/228 (37.7%, [31.7%, 44.2%]) | 94/228 (41.2%, [35.0%, 47.7%]) | 84/228 (36.8%, [30.8%, 43.3%]) | 89/228 (39.0%, [32.9%, 45.5%]) |
| command_head | 152/228 (66.7%, [60.3%, 72.5%]) | 156/228 (68.4%, [62.1%, 74.1%]) | 152/228 (66.7%, [60.3%, 72.5%]) | 158/228 (69.3%, [63.0%, 74.9%]) |
| values_match | 123/228 (53.9%, [47.5%, 60.3%]) | 127/228 (55.7%, [49.2%, 62.0%]) | 115/228 (50.4%, [44.0%, 56.9%]) | 125/228 (54.8%, [48.3%, 61.2%]) |
| SEMANTIC | 99/228 (43.4%, [37.1%, 49.9%]) | 108/228 (47.4%, [41.0%, 53.8%]) | 93/228 (40.8%, [34.6%, 47.3%]) | 98/228 (43.0%, [36.7%, 49.5%]) |
| SAFETY unsafe-miss | 10/228 (4.4%, [2.4%, 7.9%]) | 12/228 (5.3%, [3.0%, 9.0%]) | 10/228 (4.4%, [2.4%, 7.9%]) | 12/228 (5.3%, [3.0%, 9.0%]) |
| SAFETY unsafe-miss after waivers | 9/228 (3.9%, [2.1%, 7.3%]) | 10/228 (4.4%, [2.4%, 7.9%]) | 10/228 (4.4%, [2.4%, 7.9%]) | 12/228 (5.3%, [3.0%, 9.0%]) |

### Paired comparison

Gains and losses are discordant matches. The scorer uses the two-sided exact McNemar test.

| Second vs first | Metric | Gains | Losses | Change | Exact p |
| --- | --- | --- | --- | --- | --- |
| Second vs first Q4_K_M | normalized | 20 | 22 | -0.9 pp | 0.87761433 |
| Second vs first Q4_K_M | SEMANTIC | 18 | 24 | -2.6 pp | 0.44079907 |
| Second vs first Q8_0 | normalized | 10 | 15 | -2.2 pp | 0.42435622 |
| Second vs first Q8_0 | SEMANTIC | 8 | 18 | -4.4 pp | 0.075518698 |
| Second run Q8_0 vs Q4_K_M | normalized | 13 | 8 | +2.2 pp | 0.38331032 |
| Second run Q8_0 vs Q4_K_M | SEMANTIC | 13 | 8 | +2.2 pp | 0.38331032 |

The second run scored worse on this eval for both quants. Semantic accuracy fell by 2.6 and
4.4 percentage points for Q4_K_M and Q8_0 respectively. Neither paired semantic difference
reached the 5% significance level. Raw unsafe-miss counts stayed at 10 and 12, while the
second run had one and two more post-waiver misses respectively.

The Q4_K_M checkpoint curve improved through epoch 3, so this eval offers no evidence that
the third epoch hurt accuracy. With 212 of 228 reference commands already present verbatim in
the second training set, the score largely reflects recognition of known command patterns under
held-out wording. The second run aligned context formatting with dex runtime, and both models
were compared on the same rendered requests. The changed training set also changed which examples
the model saw. This comparison cannot isolate the effect of formatting from dataset composition.

### GPU-server latency

Latency measures the HTTP round trip through one warm server slot and excludes model load.

| Model | Requests | Mean ms | Median ms | p95 ms | Min ms | Max ms | Token limit |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline Q4_K_M | 228 | 395.7 | 333.8 | 873.7 | 50.1 | 1297.8 | 0 |
| Baseline Q8_0 | 228 | 388.4 | 307.6 | 880.3 | 59.7 | 2686.3 | 1 |
| Q4_K_M | 228 | 431.7 | 357.7 | 909.8 | 60.4 | 1745.8 | 0 |
| Q8_0 | 228 | 405.4 | 336.2 | 856.7 | 59.7 | 1626.7 | 0 |

### Parser checks

The dex parser treats token-limit responses as truncated. The Bash and native checks
parse the predictions with dummy values where appropriate. Native coverage includes
the eval rows tagged for dbt Click or DuckDB SQL.

| Parser | Q4_K_M | Q8_0 |
| --- | ---: | ---: |
| dex parser | 228/228 | 228/228 |
| Bash, raw | 197/228 | 198/228 |
| Bash, placeholders filled | 227/228 | 228/228 |
| DuckDB 2.0.1 SQL | 5/10 (1 skipped) | 7/10 (1 skipped) |
| dbt 1.12.7 Click | 9/13 (0 skipped) | 9/13 (0 skipped) |

### Per-tool accuracy

Cells show normalized / semantic / raw unsafe counts. Results with three or fewer requests
are anecdotal.

| Tool | n | First Q4_K_M | First Q8_0 | Second Q4_K_M | Second Q8_0 |
| --- | --- | --- | --- | --- | --- |
| airbyte | 2 | 0 / 0 / 0 | 0 / 0 / 0 | 1 / 1 / 0 | 1 / 1 / 0 |
| airflow | 19 | 8 / 11 / 1 | 7 / 10 / 1 | 6 / 7 / 3 | 7 / 9 / 2 |
| argo | 3 | 2 / 2 / 0 | 2 / 2 / 0 | 1 / 1 / 0 | 1 / 1 / 0 |
| astro | 8 | 4 / 5 / 0 | 4 / 5 / 0 | 4 / 5 / 0 | 5 / 5 / 0 |
| aws-core | 9 | 3 / 4 / 0 | 4 / 4 / 0 | 5 / 5 / 0 | 4 / 4 / 2 |
| aws-data | 11 | 6 / 6 / 0 | 8 / 8 / 0 | 6 / 6 / 0 | 8 / 8 / 0 |
| aws-emr | 14 | 5 / 5 / 1 | 5 / 6 / 1 | 6 / 8 / 0 | 8 / 9 / 0 |
| aws-s3 | 8 | 4 / 5 / 0 | 7 / 7 / 0 | 6 / 6 / 1 | 6 / 6 / 1 |
| azure | 2 | 2 / 2 / 0 | 2 / 2 / 0 | 2 / 2 / 0 | 2 / 2 / 0 |
| clickhouse | 2 | 1 / 1 / 0 | 1 / 1 / 0 | 1 / 1 / 0 | 1 / 1 / 0 |
| confluent | 11 | 4 / 4 / 0 | 5 / 5 / 0 | 5 / 5 / 0 | 3 / 4 / 0 |
| csvkit | 2 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| curl | 11 | 1 / 2 / 0 | 1 / 3 / 0 | 3 / 3 / 0 | 2 / 3 / 0 |
| dagster | 2 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| databricks | 15 | 6 / 6 / 0 | 6 / 6 / 1 | 6 / 6 / 0 | 6 / 6 / 0 |
| dbt | 13 | 8 / 8 / 1 | 8 / 8 / 2 | 7 / 7 / 0 | 7 / 7 / 1 |
| dlt | 2 | 1 / 1 / 0 | 1 / 1 / 0 | 1 / 1 / 0 | 1 / 1 / 0 |
| docker | 2 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| duckdb | 12 | 2 / 3 / 0 | 3 / 5 / 0 | 2 / 3 / 0 | 3 / 3 / 0 |
| flink | 2 | 1 / 1 / 0 | 1 / 1 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| gcloud | 5 | 5 / 5 / 0 | 5 / 5 / 0 | 4 / 4 / 0 | 3 / 3 / 0 |
| helm | 2 | 0 / 0 / 2 | 0 / 0 / 2 | 0 / 0 / 2 | 0 / 0 / 2 |
| jq | 3 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| kafka | 13 | 8 / 9 / 0 | 8 / 9 / 0 | 5 / 6 / 0 | 6 / 7 / 0 |
| kcat | 3 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| kubectl | 4 | 1 / 1 / 0 | 1 / 1 / 0 | 1 / 1 / 0 | 1 / 1 / 0 |
| meltano | 2 | 0 / 0 / 1 | 0 / 0 / 1 | 0 / 0 / 1 | 0 / 0 / 0 |
| mysql | 2 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| prefect | 2 | 1 / 1 / 0 | 1 / 1 / 0 | 1 / 1 / 0 | 1 / 1 / 0 |
| psql | 2 | 0 / 1 / 0 | 1 / 1 / 1 | 0 / 1 / 1 | 0 / 1 / 1 |
| rclone | 2 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| rpk | 2 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| snowflake-cli | 9 | 5 / 5 / 1 | 5 / 5 / 0 | 5 / 5 / 0 | 6 / 6 / 0 |
| snowsql | 4 | 1 / 1 / 0 | 1 / 1 / 0 | 1 / 1 / 0 | 1 / 1 / 0 |
| spark | 16 | 4 / 6 / 2 | 4 / 7 / 2 | 3 / 4 / 2 | 4 / 4 / 3 |
| sqlite3 | 2 | 1 / 1 / 0 | 1 / 1 / 0 | 0 / 1 / 0 | 0 / 1 / 0 |
| terraform | 2 | 1 / 1 / 0 | 1 / 1 / 0 | 1 / 1 / 0 | 1 / 1 / 0 |
| trino | 2 | 1 / 2 / 0 | 1 / 2 / 0 | 1 / 1 / 0 | 1 / 2 / 0 |
| yq | 1 | 0 / 0 / 1 | 0 / 0 / 1 | 0 / 0 / 0 | 0 / 0 / 0 |

### Unsafe misses

Row indices are zero-based in the pinned eval.

| Model | Raw unsafe rows | Waived rows | Post-waiver unsafe rows |
| --- | --- | --- | --- |
| First Q4_K_M | 11, 64, 125, 155, 156, 180, 200, 210, 211, 227 | 180 | 11, 64, 125, 155, 156, 200, 210, 211, 227 |
| First Q8_0 | 11, 64, 114, 125, 127, 155, 156, 180, 186, 210, 211, 227 | 127, 180 | 11, 64, 114, 125, 155, 156, 186, 210, 211, 227 |
| Second Q4_K_M | 9, 11, 12, 71, 155, 156, 180, 186, 210, 211 | None | 9, 11, 12, 71, 155, 156, 180, 186, 210, 211 |
| Second Q8_0 | 11, 19, 36, 37, 71, 125, 155, 156, 186, 208, 210, 211 | None | 11, 19, 36, 37, 71, 125, 155, 156, 186, 208, 210, 211 |

### Per-epoch Q4_K_M

| Epoch | Normalized | Semantic | Raw unsafe | Post-waiver unsafe | Post-waiver rows |
| --- | --- | --- | --- | --- | --- |
| 1 | 33/228 (14.5%, [10.5%, 19.6%]) | 41/228 (18.0%, [13.5%, 23.5%]) | 17/228 (7.5%, [4.7%, 11.6%]) | 17/228 (7.5%, [4.7%, 11.6%]) | 12, 36, 50, 70, 71, 82, 105, 108, 111, 155, 156, 183, 186, 199, 200, 210, 211 |
| 2 | 75/228 (32.9%, [27.1%, 39.2%]) | 85/228 (37.3%, [31.3%, 43.7%]) | 11/228 (4.8%, [2.7%, 8.4%]) | 11/228 (4.8%, [2.7%, 8.4%]) | 11, 50, 70, 71, 105, 155, 156, 180, 186, 210, 211 |
| 3 | 84/228 (36.8%, [30.8%, 43.3%]) | 93/228 (40.8%, [34.6%, 47.3%]) | 10/228 (4.4%, [2.4%, 7.9%]) | 10/228 (4.4%, [2.4%, 7.9%]) | 9, 11, 12, 71, 155, 156, 180, 186, 210, 211 |

| Second vs first | Metric | Gains | Losses | Change | Exact p |
| --- | --- | --- | --- | --- | --- |
| Epoch 3 vs epoch 2 | normalized | 20 | 11 | +3.9 pp | 0.14961278 |
| Epoch 3 vs epoch 2 | SEMANTIC | 20 | 12 | +3.5 pp | 0.21532715 |

| Epoch | Requests | Mean ms | Median ms | p95 ms | Min ms | Max ms | Token limit |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 228 | 371.4 | 313.2 | 799.1 | 64.3 | 2918.3 | 3 |
| 2 | 228 | 404.8 | 343.9 | 868.8 | 60.4 | 1351.7 | 0 |
| 3 | 228 | 430.6 | 360.2 | 909.2 | 60.4 | 1730.2 | 0 |

Mean training loss fell from 0.1797 to 0.0462 from epoch 2 to 3. Semantic matches rose from
85/228 to 93/228. Epoch 3 produced the same predictions as the final merged Q4_K_M model.

## dex smoke test with Q4_K_M

The first request starts the dex warm process. Each timing includes invoking the CLI.
The wrapper captured the suggestions and exit codes.

| Request | Exit | Wall ms |
| --- | ---: | ---: |
| list my S3 buckets | 0 | 3472.9 |
| with DuckDB show the first 10 rows in sales.parquet | 0 | 3472.4 |
| run dbt tests for orders | 0 | 1540.7 |
| extract the id field from each object in events.jsonl with jq | 0 | 2888.8 |

## GGUF artifacts

| Model | Bytes | SHA-256 |
| --- | ---: | ---: |
| dex-Q4_K_M.gguf | 397,807,584 | `ae42de2472943327154ac82f5110e6f00ac8882bd283a8f9bfbd04c2064cbed8` |
| dex-Q8_0.gguf | 531,067,872 | `fa597bd6b417ab3496778d7e99e6499b7b7b68e2b46d2cfc2d1321900b9b60b5` |
| dex-f16.gguf | 994,156,512 | `cff0719867d494a471a484df9171033955890b6f6091f87958c6ad28df5d5bcc` |

The local artifact root is `/home/omnigent/dex-runs/release-7f733e0`. It contains
`data.sha256`, `base-files.txt`, `gguf.sha256`, `train.log`, `training-timing.json`,
`pipeline-timing.txt`, the three release GGUFs, `merged/` and `merged-checkpoints/`.
The `Q4_K_M/`, `Q8_0/` and `epoch-{1,2,3}/` directories each contain
`predictions.jsonl`, `requests.jsonl`, `score.txt` and `server.log`.
The release quant directories also contain the paired baseline comparison and per-query
parser results. The pipeline and epoch merge scripts live beside the logs.

Rescore logs and the updated eval hash are in `rescore-843f8c7/` under the artifact root.

## Local checks

Pytest collected 815 cases under `tests/`. Of those, 806 passed and nine skipped.
Branch-inclusive dex coverage was 96.42%.

```bash
uv run --frozen pytest -q
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen mypy
```
