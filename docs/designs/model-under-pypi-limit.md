# Shipping the current model under PyPI's file limit

Status: draft, waiting for the design review and the maintainer's choice. No code depends on the choice:
`training/package/package_model.py` builds either layout, and refuses to write wheels over the limit.

## Problem

§11.2 ships the model as `dex-model`, split with `llama-gguf-split` into parts under 100 MiB (option E, N9) until
PyPI raises the file limit for option B. `llama-gguf-split` cuts only between tensors. In the release candidate
`dex-Q4_K_M.gguf` (398 MB) the tied token embedding `token_embd` (151,936 x 896, Q8_0) is one 144 MB tensor, so one
part is always about 144 MB: `--dry-run --split-max-size 95M` plans parts of 5, 144, 94, 93 and 59 MB. Option E as
approved can't ship this model.

## What the user sees

The same for every option: `uv tool install dex-cli` installs the model, nothing downloads at run time. Options 1
and 3 change the model's answers, so they need the eval re-run before release.

## Options

1. **Quantize `token_embd` to Q5_K** (`llama-quantize --token-embedding-type q5_K ... Q4_K_M`): about 94 MB, so
   option E works as approved, five or six parts. Cost: the embedding is also the output head (tied), so accuracy
   may drop; needs a re-run of the eval and a new GGUF in the release. Q4_K (about 77 MB) is the fallback.
2. **Get the increase first, ship B directly.** Upload one small first `dex-model` release (a placeholder wheel with
   no model, never pinned by dex-cli), request the increase, then ship the 398 MB model with `--single`. Cost: depends
   on PyPI granting the request (the risk N9 was accepted to avoid); no model ships until then; one placeholder
   version on PyPI.
3. **A model under 100 MB** (§11.2 option C, for example SmolLM2-135M). Cost: a new fine-tune and eval; may not be
   accurate enough.

Option D (download on first run) stays out: it breaks rule 4.

## Recommendation

Option 1 if the eval holds within noise of the Q8_0 embedding, since it keeps the approved E path and needs nobody's
permission; otherwise option 2. Run the option 1 eval when the GPU is free, then decide.

## Product rules touched

Rule 4 (offline, the model stays as small as it can be): every option keeps it. Rule 9: the prompt doesn't change.
