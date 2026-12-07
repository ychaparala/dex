# Train with the context lines dex adds at runtime

Status: draft, revised after the design review (`review_log.md`, "Review of background-context"). Needs the
maintainer's approval before any code or data changes.

## Problem

At runtime dex adds context lines whenever a request's words match a source in `src/dex/context.py` (`wanted`) and
that source finds something: the AWS profile, the kube namespace, the files in the current directory, and so on. A
user with `AWS_PROFILE` set gets "AWS profile in use is ..." on every request that says "s3", and a user in a
directory with a few CSVs gets a files line on every request that says "file", "csv", "rows" or "here".

Training rarely shows that. `expand_template` adds context only through a variable marked `ctx`, so a row gets
context lines only when the fact fills a value in the command. Measured on `training/data/train.jsonl` at `main`:
3,191 of 5,400 requests match at least one source, and 2,719 of those (85%) were trained with no context at all.
Only 472 rows have any context, and 50 of those lack a line for another source their request matches.

| Source | Train requests that match | With that source's line |
| --- | ---: | ---: |
| files | 1,193 | 242 |
| aws | 640 | 32 |
| kafka | 450 | 44 |
| airflow | 404 | 24 |
| snowflake | 234 | 85 |
| databricks | 191 | 9 |
| kubernetes | 189 | 42 |
| gcp | 152 | 1 |
| dbt | 104 | 2 |

How often each source fires at runtime differs. `files()` writes a line in any non-empty directory, so it almost
always fires, including on loose words such as "here", "rows" or "schema" (208 of its 1,193 train matches).
`kafka()` and `dbt()` need an environment variable (`KAFKA_BOOTSTRAP_SERVERS`, `DBT_TARGET`), so they fire rarely.
A few ignore-this-line examples already exist: 41 rows carry a kubectl context line the command doesn't use, and file
listings add `README.md` and `notebooks/`.

So the model has almost only seen context lines that it must copy into the command. At runtime it will see them on
most requests where they don't apply, a prompt shape it was barely trained on. Whether that costs accuracy is not
measured, which is why this note asks for an eval slice first.

## What the user sees

Nothing new: the same prompt and context lines. The model should copy a context fact only when the command needs it
and otherwise give the same answer as with no context. No side effect on the user's machine.

## Product rules touched

Rule 9 (the prompt is a contract): the prompt and context lines don't change, the training data catches up with
them. Rule 5 (context is read, never run): unchanged.

## Proposal

1. **Measure first.** Make a background version of the seen and held-out slices: every row whose request matches a
   source with no line of its own (124 seen and 60 held-out rows) gets that source's synthetic lines from
   `render_context`, and the reference answer stays the same. Score the current model on both versions, paired by
   eval row rather than by prompt, since `load_eval`, `paired()` and the slice check in `score` key on the prompt and
   the background prompt differs. Compare on normalized match, not SEMANTIC: `semantic_match` treats every prompt
   token as stated, so a context line can flip a match by itself (measured: `PROFILE=sandbox` against
   `PROFILE=default` passes on the bare prompt and fails once "Default AWS region is us-east-1" is added).
2. **Then add facts to existing rows, not new rows.** In `make`, a share of plain and resampled rows whose request
   matches another source get that source's facts in `context_facts`, so `render_context` adds its lines and the
   answer is unchanged. The share per source follows how often it fires at runtime: high for `files`, low for
   `kafka` and `dbt`. Facts come from the `CTX` pools, and for `files`, where `CTX["local_file"]` is empty, from the
   template's own file samples as context rows already do. A fact may agree with a value in the command (a named file
   that is also in the listing), as it would at runtime; `hidden_values` already stops a fact from explaining a value
   the request doesn't give.
3. No change to `pair_fits` or the leak checks: they already re-render `render_context(request, context_facts)` and
   check `hidden_values`, so rows with extra fact kinds pass as they are.

## Alternatives

1. **Only send context when it can fill a value.** dex would have to know which command the model will write before
   it writes it. It can't, so it would need a second model call or a guess from keywords.
2. **Narrow the `files` source's keywords** (drop "here", "rows", "schema"). It cuts the biggest mismatch at runtime,
   but loses facts the model does use, and it is a prompt-side change that needs its own data.
3. **New background rows.** Every template but one sits at the row floor (intents plus `EXTRA_ROWS`), so the only
   spare slots are the ones context variants fill; background rows would push out the rows that teach copying a
   fact.
4. **Facts on existing rows (proposed).** No budget change, no new row kind, no runtime change, and step 1 says
   whether it is needed before any training time is spent.

## Risk

Rows that teach "ignore this line" may make the model ignore context it should use. The existing context rows in
both eval slices check this: their score must not drop. If it does, lower the share per source.

## Files that change after approval

`training/nl2sh.py` (`make` in `expand_template`, the background eval files and pairing by eval row in `score`),
`training/TOOL_SPEC.md`, `training/data/` (a full rebuild with validators), and tests.
