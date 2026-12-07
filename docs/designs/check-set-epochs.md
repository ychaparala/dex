# Choosing the epoch with a check set

Status: approved by the maintainer on 2026-12-07. The next release run picks its epoch count this way.

## Problem

Release run 3a trained for three epochs, and its training loss reached 0.05 by the third. That low a loss suggests
memorization, and the release run merges the last epoch whatever the loss. Nothing in the trainer shows whether an
earlier epoch would generalize better, and the eval slices can't be used to choose, because choosing on them would
leak them into training decisions.

## What the user sees

Nothing at runtime: dex's output, prompt, context lines, reads, side effects and dependencies are unchanged.
Maintainers get a `--dev N` option in `training/finetune/finetune.py`. It is off by default, so the default
recipe trains exactly as before.

## Product rules touched

- Rule 9 (the prompt is a contract): the training format is unchanged. With `--dev`, only which rows train changes.

No other rule is touched.

## Design

- `--dev N` picks N pairs from `train.jsonl`, at most one per template, spread over the tools the way `--subset`
  spreads a subset, chosen with `--seed`.
- It drops training pairs of the same template whose request has word-set Jaccard >= 0.5 with a check request,
  the threshold `nl2sh.py merge` uses for the held-out slice.
- Trainer scores the answer-only loss on the check set after each epoch. `load_best_model_at_end` merges the epoch
  with the lowest check set loss. `--dev` implies epoch checkpoints and refuses `--save-steps`.
- The check set's hash joins `run.json`, so `--resume` refuses a different check set. A run saved before this
  change has no such field, which reads as no check set.
- The check set is written to `<out>-checkpoints/dev.jsonl`, so the saved epochs can be scored later.

## Alternatives

1. **Choose the epoch on the eval slices.** No new code, but the held-out score stops measuring generalization
   once it has picked the model.
2. **Hold out whole templates.** That's a stricter test of unseen command shapes. But each held-out template is
   lost from training, and the held-out slice already decided against that (see `heldout-eval.md`).
3. **Score command accuracy per epoch instead of loss.** That's closer to what matters. But each epoch would need a
   merge, GGUF export and a server, or an in-process generate loop, which is about 10 minutes per epoch on the
   Jetson. Loss costs seconds. `dev.jsonl` keeps the accuracy route open for later.

The chosen design is the smallest one that answers "which epoch" without touching the eval slices.

## Cost

`--dev 300` takes 300 pairs and drops another 202 near-duplicates from the current 5,400 (9%). A release can
train with `--dev` to choose the number of epochs, then retrain on all pairs for that many.

## Not yet measured

Whether check set loss tracks held-out accuracy across epochs. The first `--dev` run on the Jetson should score
all three saved epochs on the held-out slice to check that.
