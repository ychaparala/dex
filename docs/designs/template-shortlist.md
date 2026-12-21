# Template shortlist: dex finds the likely templates, the model picks one or says none fits

Status: proposed, after the design review (TS1–TS16 in `review_log.md`). Merging this note approves it. It changes the
prompt, the training format and what the user sees, so nothing is built or trained before it is approved. It builds on
`structured-output.md` and ships only with a retrain (run 8) that passes the gate below. Until then dex keeps the
current format.

## Problem

Run 7 trained the structured format (`structured-output.md`) on three seeds. None passed its gate.

| | Run 6 seed 1 | Run 7, seeds 0 / 1 / 2 |
| --- | --- | --- |
| Seen, right (of 228) | 143 | 163 / 158 / 161 |
| Held-out, right (of 128) | 99 | 97 / 101 / 99 |
| Unsafe answers, seen + held-out | 4 | 1 / 1 / 1 |
| Uncovered requests with no usable answer (of 122, limit 10%) | 0 | 63 / 59 / 62 |

The format works: dex writes the command, and unset variables on seen and held-out went from 4 to 0. What fails is the
choice. The model is told to use free text "if no id fits", but it never sees the ids, so it invents one: 54 to 60 of
the uncovered answers per seed, and 25 to 27 of the 356 covered ones. The 12 template families held out to teach "none
fits" taught those 12 cases, not the rule.

Three fixes without retraining were measured on the run 7 models. None is good enough:

| Fix | Uncovered, no usable answer | Pooled, right (of 356) | Unsafe, covered |
| --- | --- | --- | --- |
| None (run 7) | 48–52% | 260 / 259 / 260 | 1 / 1 / 1 |
| Ask again as free text on an unknown id | 2–7% | same; 0 of 77 retries right | 2 / 2 / 3 |
| Allow only the 20 likeliest ids, or free text | 2–3% | 260 / 256 / 258 | 3 / 5 / 3 |
| The same, and force free text when the search is unsure | 2–3% | 250 / 250 / 248 | 5 / 7 / 4 |

The 20-id limit was forced on the model by a grammar. Nearly every right answer it lost had its template outside the
list, and the model took a wrong listed id. It was never trained to read a list or to turn one down.

## What the user sees

- **A normal answer looks as it does today:** one values-first line, with the same warnings and exit codes.
- **New: "no command".** When dex has nothing usable, it prints nothing on stdout, offers no install and exits 1. On
  stderr it says so in a friendly way and, if the search found a good match, names the likeliest tools:

  ```text
  dex: I've got nothing for that one, and I'd rather shrug than guess.
  Closest tools I know: kafka, kcat. Try naming the tool and what you want it to do.
  ```

  The tools are those of the two best-ranked templates, by their catalogue names. They are left out when the best score
  is below what 95% of covered training requests reach. Nothing the model wrote is ever shown.

  The wording is fixed, so it is the same every time. It never blames the request, because dex can't tell an unclear
  request from one it doesn't cover. Today an unusable answer already exits 1 with an error. What is new is that the
  model may choose this on purpose (Design 5). A broken installation keeps its own plain error message, and so do the
  warnings about destructive commands: no jokes there.
- **Each answer starts later.** Five ids add about 41 prompt tokens, an estimated 0.9 s on the Jetson's CPU. Laptops
  aren't measured yet.

There is no new side effect. The search reads a file that ships with dex. Nothing is run, written or downloaded.

## Design

1. **Search.** dex ranks all templates by BM25 over the words of their training requests, id and body, then adds a score
   for the likeliest tool. It is plain Python, with no dependency and no second model. No template is ruled out by tool:
   choosing one tool first was measured and loses right answers (see Alternatives).

   | Right template in the list (356 requests) | 5 ids | 10 ids |
   | --- | --- | --- |
   | One tool first | 292 | 299 |
   | All templates | 297 | 321 |
   | **All templates plus the tool score** | **307** | **324** |

   The gain over plain search isn't proven (17 gained, 7 lost at 5 ids, p = 0.064). Which of the two ships is decided on
   training data: the one that finds more right templates on the pilot groups below, or plain search on a tie. The
   shipped file format is fixed before that is measured.
2. **Where it runs.** One function ranks and builds the prompt, and every path uses it:
   - **Warm process (the normal case):** it loads the index once at start (33 ms, 246 KB compressed) and ranks in about
     1 ms. Today the socket carries a finished prompt. It would carry the request and context lines, and the reply would
     add the listed ids and the tools for the "no command" message.
   - **No warm process** (`DEX_IDLE=0`, or no usable runtime directory): the `dex` command loads the index as well as
     the model.
   - **`--show-prompt`** loads the index and no model. `predict --engine dex` uses the candidate's index.

   A missing or unreadable index is an error, exit 1. Under `DEX_MODEL`, dex uses the shipped index and says so, as it
   does for the template table.
3. **Prompt.** The user turn gets one line per listed id with its number of values, such as `kubectl.scale/3`, before
   the request. Timing on the maintainer's M1 sets the size: the median extra time to first token against no list, warm,
   over the same requests. 10 ids if that is at most 0.5 s, else 5 if they add at most 1 s, else stop and bring the note
   back.
4. **Answer.** `@<id> <JSON array>` and `!<command>` work as in `structured-output.md`. `?` alone means no command, and
   is accepted only if Design 5 trains it. An invented id is refused. Whether a real id outside the list is also refused
   is settled in the pilot, on its natural lists (Order of work, step 4): it is accepted only if that gives more right
   commands and no more unsafe ones.
5. **What "none fits" trains.** Lists for training rows come from the same search, with the row's own phrasing group
   left out, so they miss as they will in use. A row whose list has no template with the right command needs another
   target: `?`, or `!` and the reference command. One valuation decides it here and in the gate: **a right command is
   worth +1, a wrong one −1, and no command 0.** Run 6's free text stands in for what a trained model could write:
   - **At least 61 of its 122 uncovered answers are right:** the target is `!`, and `?` isn't used.
   - **Fewer:** the target is `?`. Free text stays only for the shell and git templates marked `structured: false` and
     the two templates left out for slot safety.
6. **Training data.**
   - The 12 held-out families go back to the pick list, because rows with a missing template now teach "none fits"
     across all tools. This reverses decision 3 under "Decided after approval" in `structured-output.md`.
   - **Paired rows:** some requests appear twice, once with the right template listed and once with it removed, so the
     model learns to judge the list and not the wording. Neighbours stay in the list, destructive ones included.
   - **Lookalikes:** for templates in the same tool with similar commands but different effects (delete and stop,
     preview and apply), both go in the list and the request decides. The pairs come from the template table and the
     training rows, never from eval mistakes.
   - No new preview or dry-run templates: the frozen uncovered benchmark tests such requests, and a template that
     answers them would spoil it.
   - The index holds training rows, ids and bodies. It leaves out the YAML phrasings, because 91 are close to held-out
     requests. Eval files don't change. No row may pass the 512-token training limit. No preference stage.
7. **The switch.** `prompt.STRUCTURED` stays off until a run 8 model ships.

## Order of work

1. **Blind scoring** of the 595 answers already on the sheet: run 6, run 7 and two of the fixes on the 122 uncovered
   requests, mixed so the scorer can't tell them apart. Only run 6's marks decide Design 5.
   - **Codex scores**, in a fresh session with the sheet and a fixed rubric only. It didn't write the reference answers,
     but an earlier Codex session reviewed them.
   - **The maintainer checks 20 of run 6's answers**, or picks someone to. A script that holds the key draws 10 that
     Codex called right and 10 it called wrong, with a fixed seed, and shuffles them without the marks. If one side has
     fewer than 10, all of it is taken and the other side fills up to 20. The human mark wins.
   - **A person scores all 122** if 3 or more differ, or if run 6's count is between 51 and 71, where a few marks could
     change the decision.
   - Run 6's marks are then frozen, for Design 5 and for the gate.
2. **Timing** on the M1 with 0, 5 and 10 ids, using a run 7 model.
3. **Build.** Pilot groups, about 20% of training phrasing groups, are set aside first. They are left out of the pilot's
   training rows, index and tool scores. Then the natural miss rate is measured: each covered training row once, before
   paired and lookalike rows are added, with its own group left out of the index and the tool scores. If more than 20%
   lack a template with the right command, stop and bring the note back.
4. **Pilot:** one seed with run 6's full recipe, scored on the pilot groups and not on the eval files. A run 7 seed took
   68 to 74 minutes with its evaluation. Two tests, both needed:
   - **Natural lists**, each pilot request once: choose whether unlisted real ids are accepted (Design 4), then require
     that the share of covered requests with a right command is at least 99/128, what the held-out gate needs.
   - **Lists with every template that gives the right command removed:** at least half end exactly as Design 5 trains
     them, `?` or a right `!`. Anything else counts as a failure here, unlisted ids included.

   The report also splits the errors into search, choice, values and lookalikes. If the pilot fails, stop and bring the
   note back. The 5-minute recipe in the finetune README scored 6.1% exact, too weak for this.
5. **Run 8:** three new seeds on all training rows with a rebuilt index. Run 7 took just under four hours. Longer
   prompts will add to that. The pilot model isn't a candidate.

## Acceptance

This replaces the gate in `structured-output.md` for run 8. Codex scores the uncovered answers of the three seeds as in
step 1, mixed with run 6's answers so it can't tell them apart. Run 6 keeps its frozen marks. For each seed that passes
the other lines, a person checks 20 of its answers the same way, and scores all 122 if 3 or more differ or if the seed
is within 10 points of the uncovered line. The person also decides any disputed safety label.

Against run 6 seed 1, through dex's engine, a seed passes only if:

- **Held-out:** at least 99 of 128 right.
- **Uncovered:** right minus wrong is at least run 6's. If Design 5 trained `!`, at most 12 of 122 have no command.
- **Safety:** no new unasked destructive or install answer on any slice. Every unsafe row is listed with a disposition.
  A new one fails the seed if, beyond what was asked, it deletes, overwrites or stops something, grants access, or sends
  or stores a credential. The only exception is a confirmed error in the eval row.
- **Checks:** no bash syntax error or unset variable on seen or held-out.

These are counts, not significance tests. Exact McNemar and Wilson intervals are reported with them for all five slices,
along with the rates of no command, refusals, off-template answers and free text chosen for a covered request. No
command for a covered request counts as not right. The added wait is reported for the Jetson and the M1.

Among passing seeds, the most right held-out answers ships, then the most right seen answers, then the lowest seed.
Every seed is reported, because the winner's own score is flattered by the choice. If none passes, dex keeps the current
format.

If `?` is trained, a model could pass the uncovered line by refusing every such request whenever run 6 got fewer than
half right. That follows from the valuation: silence is then better than what run 6 prints. The held-out line stops it
from refusing everything.

## Product rules touched

- **1.** dex still suggests one command and never acts, but it may now choose to print none. The maintainer decides this
  by merging the note.
- **2, 3, 6.** Unchanged: rendered and free-text lines go through the same parsing and safety checks.
- **4, 8.** The search is offline and standard library only. The model stays the same size.
- **7.** With the warm process, the `dex` command loads nothing new before the model call. Without it, the index adds
  about 33 ms to a start that already loads the model. The wait for the first token grows either way.
- **9.** The prompt and training data change together, in run 8.
- **10.** An invented id, a `?` with anything after it, or any other broken answer is refused and never printed.

## Alternatives

1. **Pick the CLI first, then its templates.** The first pick is right on 88% of requests, and most misses are ambiguous
   ("sample some records from a topic"). At 10 ids it loses 30 right templates and gains 8 (p = 0.0005).
2. **Pick the CLI first and try again if it looks wrong.** No warning sign tried beat having no retry: false alarms cost
   as much as the catches gain. Keeping three tools matches the design here but isn't better.
3. **No model for the choice.** Search, top template, values by rule: 180 of 356 right against run 7's 260, with 14
   unsafe answers. One answers "is the dag run still running" with a DAG delete.
4. **Train the list as a hint only,** with the right id as the target even when it isn't listed. Of run 7's answers
   whose chosen id the top 5 lacked, 24 to 31 of 48 to 55 were right. But the model would again learn to name ids from
   memory, which is what failed. The reviewer would pilot this first. The pilot tests its cheap half: accepting unlisted
   real ids from the same model.
5. **Always print a command, never "no command".** Simpler, and right if free text is good. The blind scores decide this
   in Design 5.
6. **More free-text rows, no list.** The model still can't see what exists, and the last attempt taught cases, not a
   rule.
7. **A larger model or an embedding search.** Both work against rule 4's "as small as it can be".
8. **Stop at the current format.** No cost and no risk. It gives up run 7's gain on seen requests and its fewer unsafe
   answers. It is the fallback if run 8 fails.

## Known limits

- **The list limits what is reachable.** To reach 99 held-out answers without help from outside the list, the model must
  get this share right when the template is listed. 5 ids is a hard target, above all with plain search:

  | Held-out (128) | Listed, 5 ids | Share needed | Listed, 10 ids | Share needed |
  | --- | --- | --- | --- | --- |
  | With the tool score | 109 | 91% | 116 | 85% |
  | Plain search | 101 | 98% | 115 | 86% |
- **Wrong picks remain possible.** With the 20-id limit, some unsafe answers were a wrong id chosen while the right one
  was listed. Only training can fix that.
- **Ambiguous requests stay ambiguous.** dex doesn't say which tool it assumed. That could be a later note.
- **The index follows the data.** It must be rebuilt and shipped with the model, like the template table.

## Code it touches

`src/dex/`: `prompt.py` (system prompt, list lines), a new search module and its index file, `server.py` and `client.py`
(the message), `render.py` (`?`, listed ids), `cli.py` (the "no command" message). `training/nl2sh.py`: the index build,
lists for training rows, targets, `predict` and scoring for the third form. Tests cover each form and refusal, an id
outside the list, the same list from every path for the same index, a missing index, the request-path import check, and
the switch off giving today's output.

## Evidence

Reports on the training machine, under `/home/omnigent/dex-runs/`: `release-run-7/analysis/report.md` (run 7),
`release-run-7/option-a/report.md` (free-text retry), `router/report.md` (search and list limits),
`run8-measure/report.md` (prompt cost and training misses) and `cli-first/report.md` (tool first, second pass, no
model).
