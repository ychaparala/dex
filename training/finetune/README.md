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

`predict` stops at any newline, while dex stops at a blank line or `</request>`, so eval can hide trailing text that
dex would show.

The GGUF ships as `dex.gguf` in the `dex-model` package (see `docs/designs/design_draft.md`, section 11).
