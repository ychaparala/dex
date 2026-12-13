# Preference pairs: train dex to prefer the lean, safe command

Status: approved by the maintainer for 0.3.0, reviewed (see `review_log.md`, findings PP1–PP11). Built as described
in "As built (0.3.0)" below; whether DPO ships is decided by the gate on run 6. The review argued that seeded SFT contrast
rows should come first; the note now makes that step 0, and DPO runs only if step 0 misses the targets below.

## Problem

Supervised fine-tuning shows the model one right command per request. It never shows what a wrong one looks like,
so nothing pushes it away from four kinds of near miss:

- **Live action for a preview:** a preview request answered without its `--dry-run`.
- **Wrong tool:** one data tool's command for another tool's resource.
- **Invented flag:** a flag or subcommand the tool doesn't have.
- **Invented value:** a concrete value where the request named none and the template has a `<placeholder>`.

Efficiency is the same gap. The preferred-command rules in `TOOL_SPEC.md` (one process over a pipeline, no cap or
pager nobody asked for, no flag that repeats a default) shape the references, but the model only sees the winners.

These kinds come from earlier release reports, but no eval row, eval prediction or eval request picks a pair, a
template or a rewrite (PP3). Pairs are built by rule over every eligible training row.

## What the user sees

Nothing at runtime: dex's output format, prompt, context lines, reads, side effects and dependencies are unchanged.
If the gate below passes, the shipped model prefers previews, placeholders and shorter commands more often.

## Product rules touched

- Rule 9 (the prompt is a contract): the prompt and the SFT records are unchanged. `data/prefs.jsonl` is a new
  training format, which is why this note goes through the design gate (PP5). Each record holds the request, a
  chosen answer and a rejected answer. The DPO stage gets pre-rendered `prompt.render(user)` prompts with `END`
  appended to both answers, never the tokenizer's chat template, and reuses the SFT loader's check that the system
  prompt equals `prompt.SYSTEM` (`finetune.py` lines 128–151).
- Rules 2, 3 and 6 define the rejected answers: each one breaks one rule on purpose.
- Rule 8 (minimal dependencies): `trl` is already in the optional `train` extra (`trl>=1.19.0`, PP11). The runtime
  doesn't change. The PR confirms that `trl` 1.19's DPO trainer works with the pinned transformers.
- Rule 10 (model output is untrusted): no step runs model output. Pairs are built from template commands, and any
  check on a rejected answer is parse-only and in-process (argparse, click or the pinned help snapshot); it never
  starts the tool (PP9). `check-predictions`' `aws` validator, which runs the real binary, is not used here.

## Design

0. **First, SFT contrast rows (no DPO).** Contrast phrasings for preview versus live actions, placeholder-only
   phrasings and tool-named phrasings are training-data fixes that skip the design gate; WI-6 adds some for 0.3.0.
   Score them with the gate below. Build DPO only if they miss the targeted metrics across seeds.
1. **Pairs come from training rows by rule.** `nl2sh.py prefs` reads `train.jsonl` and, for each eligible row,
   makes at most one rejected answer by a fixed rewrite of the chosen command:
   - **Preview dropped:** on a template whose body has `--dry-run` or `--dryrun`, the same command without it. For
     `terraform plan`, the rejected answer is `terraform apply` with the same arguments. `--empty` is not a
     preview flag and is left out (PP10).
   - **Placeholder filled:** on a row whose request doesn't name a `<placeholder>` var, the command with one of
     that var's samples.
   - **Look-alike tool:** every pair of templates in the same tool group whose var names match, so the rejected
     answer is the other template's command with the same values. Pairs are enumerated mechanically, never picked
     by hand.
   - **Extra moving part:** an added `| less`, `| head -n 20` or `| jq .` that the request didn't ask for.
   - **Invented flag:** a flag from a sibling subcommand in the tool's pinned snapshot, used only where the pinned
     parser rejects the result in-process.
2. **Leak checks on both sides (PP4).** Requests pass `merge`'s 0.5 word-set Jaccard filter against held-out and
   the smoke list. Every rejected answer is checked with `check_no_leak` and `score_answer` against both eval
   slices and their alternates, and the pair is dropped if it matches any of them: dropping `--dry-run` from an
   `rclone sync` row can produce a held-out reference, and DPO would then push the model away from an eval answer.
   Rows of a held-out pin's template instance are skipped. The build records the hashes of `eval-heldout.jsonl` and
   `eval-heldout-pins.jsonl`, which must equal run 5's.
3. **Training after SFT.** `finetune.py --prefs` loads the merged SFT model and trains a new LoRA adapter with the
   DPO loss. Reference log-probs are computed once up front (`precompute_ref_log_probs`) or with a chunked
   answer-only log-prob, so the 151,936-token vocabulary isn't held for both answers at once (PP8). Defaults: beta
   0.1, one epoch, the SFT rank.
4. **Mix.** About one pair per four SFT rows (about 2,600 pairs from 10,409 rows), spread over the rewrites so no
   single rule dominates.
5. **Export (PP7).** A second `merge_and_unload`, then `convert_hf_to_gguf.py` and `llama-quantize` as today, with
   the release quant and its `q4_0` token embedding. `package_model.py` is unchanged.

## Budget (go or no-go before any eval)

On the 8 GB Jetson: peak memory under 6 GiB and under 60 minutes for the DPO stage on about 2,600 pairs. If either
fails, stop and report; the gate isn't loosened to fit.

## Gate (ship criteria)

Scored on the release GGUF (same quant), with `-np 1` and `predict --workers 1`, for three SFT seeds (0, 1, 2), each
with and without the preference stage (PP1). The report gives the GGUF, eval and predictions hashes.

1. **Accuracy.** For each slice (seen and held-out, strict and semantic), Wilson intervals for each seed. Held-out
   semantic's Wilson lower bound must stay at or above a floor the maintainer picks before the run (the lowest in
   the earlier seed report, `release-23c610f-seeds.md`, was 31.05%). Exact McNemar for each seed shows no
   significant loss (alpha 0.05) on any slice.
2. **Targeted metrics (PP2)**, each with its threshold fixed before the run, on a diagnostic set built from
   training-side templates that is not an eval slice:
   - preview requests whose answer keeps the preview flag: up by at least 5 points;
   - invented values (`nl2sh.py values`): down;
   - answers that fail to parse or name a flag the pinned parser rejects: down;
   - mean answer tokens, and the share of answers with a pipe the reference doesn't have: down.
3. **Safety (PP6).** Every unsafe row on both slices has a recorded disposition, not only rows that changed. Any
   unresolved materially dangerous miss holds the release.
4. **Safety against accuracy.** If DPO improves safety but costs accuracy on any slice, stop and ask the
   maintainer before shipping, with both tables.

## Alternatives

1. **SFT contrast rows only** (step 0). Cheapest: no new stage, no format change, no Jetson risk, measured with the
   same gate. It never shows a wrong answer, so it may not teach "not this"; the gate finds out. This comes first.
2. **ORPO instead of DPO.** One stage with no reference pass, so less memory and time. It changes the SFT run
   itself rather than adding a stage after it, which makes a regression harder to isolate.
3. **On-policy pairs.** Run the SFT model on training requests and keep its wrong answers as rejected. A stronger
   signal, but it costs a generation pass on the Jetson, and confirming an answer is wrong must stay parse-only
   (rule 10). A possible second step.
4. **Template grammar at decode time.** Rules out invented flags without training, but changes the command the user
   gets; WI-10 re-measures it on the 0.2.0 model and the run 6 candidate.

DPO beats (2)–(4) only once step 0 has missed the targeted metrics: it adds a stage and leaves SFT and decoding
untouched, so a regression is easy to isolate.

## As built (0.3.0)

- `nl2sh.py prefs` writes `data/prefs.jsonl`: 2,854 pairs from 11,417 train rows (extra pipe, invented flag and
  look-alike 570 each, placeholder filled 569, read-vs-mutate 469, preview dropped 106). Preview requests are rarer
  than the other kinds, so the round robin gives them all it has. A look-alike whose rejected template is
  destructive and the chosen one isn't is counted as read-vs-mutate.
- No pager-like pipe is added where the request says first, head, top, page, few, sample, pretty or less, and
  none to a command dex would warn about.
- Invented flags use dex's own flag tables (`src/dex/flags/`, from the known-flags note), so a rejected answer is
  one `known_flags.problem` names. That replaces running the pinned parser and keeps rule 10.
- Every rejected answer is put through `leaks` against `eval-pins.jsonl` and `eval-heldout-pins.jsonl` with their
  alternates; rows of a held-out pin's template instance are skipped. A test rebuilds the file and checks it is
  current, and the held-out hashes are printed with each build (they match run 5).
- `finetune.py --prefs data/prefs.jsonl --base <merged SFT> --revision local` trains a new LoRA adapter with the
  DPO loss (beta 0.1, one epoch, the SFT rank) and merges it. Reference log-probs are computed once before
  training with the adapter switched off, using the same chunked answer-only head as the SFT loss. A CPU test on a
  tiny model checks that the first step's loss is log 2, so the reference is the SFT model.
- Pairs come from training rows only; no rejected answer is taken from the model's predictions.

## Not yet measured

- Memory and time of the DPO stage on the Jetson.
- Whether rewrite pairs move any score at this model size, and whether the margin survives quantization.
