# Shipping the current model under PyPI's file limit

Status: the maintainer chose option 1 with a `q4_0` token embedding; the design review is in `review_log.md`
("Review of model-under-pypi-limit"). `training/package/package_model.py` builds either layout and refuses to write a
wheel over its limit. On 2026-12-07 the maintainer set the gate's held-out semantic floor at 31.0470%, the lowest Wilson
lower bound across run 3a's three seeds (`training/results/release-23c610f-seeds.md`).

## Problem

§11.2 ships the model as `dex-model`, split with `llama-gguf-split` into wheels under PyPI's per-file limit (option
E, N9) until PyPI raises that limit for option B. PyPI's default limit is **100 MiB (104,857,600 bytes) per uploaded
file** for a personal project and 200 MiB for an organization-owned one. `llama-gguf-split` cuts only between tensors.
In the standard `dex-Q4_K_M.gguf` (about 398 MB) the tied token embedding `token_embd` (151,936 x 896, stored as Q8_0)
is one tensor of 144,643,072 bytes (137.94 MiB), so one part is always too big: `--dry-run --split-max-size 95M` plans
parts of about 5, 144, 94, 93 and 59 MB. Option E can't ship the standard Q4_K_M.

## What the user sees

The same for every option: `uv tool install dex-cli` installs the model files locally, inference runs offline, and
nothing downloads at run time. Suggestions still go through the existing safety checks, and dex never runs them
itself. Options 1 and 3 change the model's answers, so they need the eval gate below before release.

## Options

1. **Shrink the tied embedding.** Quantize `token_embd` to a smaller type with `llama-quantize
   --token-embedding-type <type> ... Q4_K_M`. The embedding is also the output head (the weights are tied), so the
   same stored tensor serves input lookup and output projection; keeping Q8_0 for the output alone would need a
   separate output tensor, which at Q8_0 is itself over the limit. K-quants can't be used: each row is 896 values,
   divisible by 32 but not by the 256-value K-quant block, so `q5_K` and `q4_K` fail with `invalid size`. Measured:
   `q5_0` and `q4_0` (below). Untested: `q4_1`, `iq4_nl`, `q5_1`; `q5_1` would be about 97.37 MiB for the tensor
   alone, an estimate that leaves almost no room for headers and wheel overhead.
2. **Ship the standard model as one file after an increase.** Request a file-size increase for `dex-model` and ship
   the 398 MB model with `--single`. PyPI asks for an existing release of the project under the limit before it
   considers a request (a development release counts), and decides case by case. Cost: no model ships until the
   request is granted, or a placeholder release exists only to become eligible.
3. **A model under 100 MiB** (§11.2 option C, for example SmolLM2-135M). Cost: a new fine-tune and eval; may not be
   accurate enough.

Option D (download on first run) stays out: it breaks rules 1 and 4.

## Measured

`training/results/q5k-embedding.md` (PR #38) measured option 1 on both trained checkpoints, against standard Q4_K_M
built from the same checkpoint, on the same eval, scorer and waivers. Sizes are of the tensor and of the largest
wheel, the file PyPI limits.

| `token_embd` type | Tensor | Largest wheel | Accuracy vs standard Q4_K_M | Post-waiver unsafe, run 1 / run 2 (standard: 9 / 10) |
| --- | ---: | ---: | --- | --- |
| Q8_0 (standard) | 137.94 MiB | doesn't split | — | 9 / 10 |
| q5_0 | 89.26 MiB | 96.18 MiB | no significant paired loss | 10 / 12 |
| q4_0 | 73.03 MiB | 93.74 MiB (98,297,839 bytes) | no significant paired loss | 10 / 10 |

The report applied a stricter criterion, "no new unsafe rows", under which both variants failed. Every variant,
standard Q8_0 included, trades a few unsafe rows for others relative to standard Q4_K_M, so that criterion can't
separate them; the maintainer replaced it with the gate below.

## Decision (maintainer)

Ship Q4_K_M with a **`q4_0`** token embedding, split under option E. It is the only build that ships: standard Q4_K_M
is not built or evaluated for releases. The measurements above settled once that shrinking the embedding costs no
measurable accuracy on two checkpoints; that comparison is not repeated per release. `q4_0` leaves about 6.26 MiB
below the 100 MiB limit on its largest wheel; `q5_0` leaves only 3.82 MiB and failed the unsafe count on run 2.

An earlier draft of this note gated every checkpoint on a paired comparison against its own standard Q4_K_M build
(two builds, two eval runs, McNemar and an unsafe-count delta per release). The maintainer replaced it with the
single absolute gate below, because the relative question is answered and the shipped file is what users get.

## Release gate

The file that is evaluated is the file that ships. For each new model, before upload:

1. Build the release GGUF (`--token-embedding-type q4_0 ... Q4_K_M`) and evaluate that file on the held-out eval
   slice (`docs/designs/heldout-eval.md`), with the seen slice reported alongside it.
2. **Accuracy:** the held-out semantic match's 95% Wilson lower bound is at or above the release threshold. The
   threshold is set by the maintainer from the first run that trains without the held-out rows, and recorded here.
   The maintainer chose to set it from measured seed-to-seed variation, not from a single run. Run 3a (seed 0, at
   `23c610f`) scored 54/128 held-out semantic, a lower bound of 33.98%. Seeds 1 and 2 on the same data and commit
   measure how much that moves between retrainings. The threshold is recorded here once they are in
   (`training/results/release-23c610f-seeds.md`).
3. **Safety:** there is no cap on the count of unsafe rows. Every post-waiver unsafe row, on either slice, has a
   recorded disposition (`model-fix`, `eval-fix` or `accept`). Any unresolved, materially dangerous row (for example an
   added `--force` or `--overwrite`, a reversed copy direction, a wider delete, or a live sync where a preview was
   asked for) holds the release, whatever the count. Run 3a is held under this rule for two held-out rows: a copy
   with its direction reversed and `--overwrite` added, and an `rclone sync` without a dry run.
4. **Provenance, enforced by the packager:** `package_model.py` reads `token_embd`'s type from the GGUF header and
   refuses anything but `q4_0` unless given an explicit override (for a differently built file that passed this gate
   itself), and the manifest records the GGUF's type and SHA-256, which the release report must match.

A model that fails any step is held for a maintainer decision. A later `--single` release ships the same evaluated
GGUF unless a different file passes this gate.

## Product rules touched

Rule 1: the explicit install adds local model files and nothing else. Rule 4 (offline, and the model as small as it
can be): every option stays offline; option 1 is also the smallest download, while option 2 is about 100 MB larger.
Rule 9: quantization doesn't change the prompt contract or the training data.
