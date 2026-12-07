# Held-out eval slice

Status: written with the code (PR #37) and revised after the design review by Codex (see `review_log.md`,
"Review of heldout-eval"). Needs the maintainer's approval before merge.

## Problem

212 of the 228 eval reference commands appear verbatim in `training/data/train.jsonl` as the answer to another
phrasing (214 with a SEMANTIC match). The eval mostly measures recall, so it can't gate a release on
generalization.

## What the user sees

Nothing at runtime: dex's output, prompt, context lines, reads, side effects and dependencies are unchanged. The
shipped model is trained on 333 fewer rows (5,400 instead of 5,733, before #29's new phrasings are built), and
every template keeps train rows.
Maintainers get a second eval file and per-slice `score` output.

## Product rules touched

- Rule 9 (the prompt is a contract): the training format is unchanged; only which rows go to train changes.
- Rules 2 and 3 shape the acceptance criteria below: a held-out reference does only what its request asks, and
  values the request doesn't give stay placeholders.

No other rule is touched.

## What the held-out score measures

The score for new value combinations within known templates. The model has seen each command shape with other
values and must apply it to values the request names. It doesn't measure unseen command shapes (new subcommands or
flags). That needs a separate benchmark, because a template held out whole is also lost from train.

## Acceptance criteria for a held-out row

1. **Answerable.** Every value in the reference is named in the request, shown in the context lines, a
   `<placeholder>`, or the literal `default` for a connection or profile the context doesn't name (never for a
   Kubernetes namespace, which the request or context must name). The command makes
   no consequential choice the request didn't ask for (row limits, pagers, `--yes`, overwrite, deploy or auth mode,
   invented queries, payloads, fields, branches or paths). Checked by a script for values and by hand for the rest.
2. **Valid.** The pin matches a current part row with `ok` or `ok-some-versions` validation; `check_eval_pins`
   enforces it at every merge.
3. **No scorer-level overlap with train.** No train answer equals the reference after `normalize`, and none is a
   SEMANTIC match (`score_answer`) for the reference and its request. `merge` fails otherwise (`check_no_leak`).
4. **Not reworded in train.** `merge` drops every train row of the same tool whose request has word-set Jaccard
   >= 0.5 with a held-out request (37 rows on the current parts), so a near-duplicate phrasing can't stand in for it.
5. **Train only loses rows.** Held-out rows are dropped after prompt deduplication, so no new row enters train.

## Design

- A pins file `data/eval-heldout-pins.jsonl` lists part rows, and `merge` emits them to `data/eval-heldout.jsonl`.
- `merge` drops from train each held-out pin's intent, request text and template instance (template plus values),
  and near-duplicate requests, then runs the no-leak check.
- `build_part` restores the rows of every `eval*-pins.jsonl`, so a full rebuild, whatever variants the sampler picks,
  still produces each seen and held-out pin's part row before `merge` filters train.
- `eval.jsonl` stays as the "seen" slice.
- `predict` runs both slices.
- `score` scores exactly the slices a predictions file covers. Each block names its slice file, and with PR #36 each
  block also prints that file's SHA-256 and the predictions' SHA-256, so a report identifies the exact slice files it
  scored. A combined line follows. `--compare` requires both files to cover the same slices.

## Alternatives

1. **Drop train rows whose command matches a current eval reference.** Keeps one eval, but removes 212 commands
   and most rows of templates without variables, so whole templates leave train. Rejected: shrinks train far more
   and changes what earlier reports measured.
2. **Hold out whole templates.** Tests unseen command shapes, but the model can't know a subcommand or flag it never
   saw, so it mostly measures the base model's prior, and every held-out template is lost from train. Rejected for
   this gate; it fits a separate benchmark.
3. **Hold out template instances (chosen).** The model has seen the command shape with other values and must apply
   it to new values the request names. Costs about 2.6 train rows per eval row and keeps the old eval comparable.
