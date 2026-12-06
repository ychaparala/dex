# Held-out eval slice

Status: written with the code (PR on `polly/heldout-eval`); needs the maintainer's approval and a fresh-context
design review before merge.

## Problem

212 of the 228 eval reference commands appear verbatim in `training/data/train.jsonl` as the answer to another
phrasing. The eval mostly measures recall, so it can't gate a release on generalization.

## What the user sees

Nothing at runtime: dex's output, prompt, context lines, reads, side effects and dependencies are unchanged. The
shipped model is trained on 313 fewer rows (5,420 instead of 5,733; every template keeps train rows). Maintainers
get a second eval file and per-slice `score` output.

## Product rules touched

Rule 9 (the prompt is a contract): the training format is unchanged; only which rows go to train changes. No other
rule is touched.

## Design

A pins file `data/eval-heldout-pins.jsonl` lists part rows; `merge` emits them to `data/eval-heldout.jsonl`, drops
their intents, requests and template instances (template plus values) from train, and fails if a train answer
still equals a held-out reference after the scorer's normalization. `eval.jsonl` stays as the "seen" slice.
`predict` runs both; `score` reports each slice it finds in the predictions plus a combined line.

## Alternatives

1. **Drop train rows whose command matches a current eval reference.** Keeps one eval, but removes 212 commands
   and most rows of templates without variables, so whole templates leave train. Rejected: shrinks train far more
   and changes what earlier reports measured.
2. **Hold out whole templates.** The cleanest "unseen" test, but the model can't know a subcommand or flag it never
   saw, so it measures the base model's prior, and every held-out template is lost from train. Rejected.
3. **Hold out template instances (chosen).** The model has seen the command shape with other values and must
   apply it to new values the request names. Costs about 2.4 train rows per eval row and keeps the old eval
   comparable.
