# Deterministic deletes: one fixed form per delete

Status: approved by the maintainer on 2026-12-13, after the design review (`review_log.md`, "Review of
deterministic-deletes").

## Problem

A command that deletes, overwrites, clears or stops something is where a near miss costs the user most, and the model
still varies its form. On the dex-model 0.2.0 predictions (x86, llama.cpp b12977, `pypi-predictions-0.2.0.jsonl`), 36
of 356 eval answers look destructive to `safety.check`. 32 use a template body exactly as trained. 4 are
off-template, and all 4 are wrong:

- held-out 57 gives a boolean flag a value (`--overwrite "$OVERWRITE"`);
- seen 11 adds an `--end-date` and `--yes` combination no template has;
- seen 227 writes `yq -i` with an expression no template has;
- held-out 76 writes `flink stop --job-id ... -d`, which Flink doesn't take.

The maintainer asked that deletes have one way to be answered, with the command's shape fixed in code rather than
generated, and agreed to this approach: the model still picks which delete the request means, and deterministic code
checks the command against the one fixed form for that delete and rebuilds it when it doesn't match.

## What the user sees

For a delete the model writes in a trained form, nothing changes.

For a delete whose form is off, but which can be matched to exactly one trained delete without changing what it does,
dex prints the trained form. Rebuilding only ever removes one thing: a stray value the model gave a boolean flag of
that trained form, when the value is a bare variable (`"$OVERWRITE"`), together with that variable's assignment when
nothing else on the line reads it. It never adds, drops or changes a flag, never changes any other word (quoting
included), never reorders or renames a variable and never changes a value. On stderr, before the usual warning:

```
dex: changed this to the form dex was trained on for databricks fs cp (removed "$OVERWRITE"); read it before you run it
dex: warning: this looks destructive (overwrite mode). Read it before you run it.
```

For held-out 57 the printed line changes from

```
LOCAL_DIR=./fixtures REMOTE_PATH=dbfs:/Volumes/main/bronze/files/ OVERWRITE=true && databricks fs cp -r "$LOCAL_DIR" "$REMOTE_PATH" --overwrite "$OVERWRITE"
```

to

```
LOCAL_DIR=./fixtures REMOTE_PATH=dbfs:/Volumes/main/bronze/files/ && databricks fs cp -r "$LOCAL_DIR" "$REMOTE_PATH" --overwrite
```

Every other destructive line is printed as the model wrote it, with today's warnings ("this looks destructive",
"dex wasn't trained on this exact command"). The exit code stays 3 whenever the printed line looks destructive. No
side effect on the user's machine: dex reads one more file that ships with it and writes nothing.

## Product rules touched

- Rule 1 (suggests, never acts): unchanged.
- Rule 2 (only what was asked): a rebuild removes words, never adds a step, a flag or a value, and it refuses lines
  with a pipe or a second command, so a `| tee` or `&& echo` the request asked for is never dropped.
- Rule 3 (values first): the rebuilt line uses the `VAR=value && body` layout. Values are the model's own. A template
  variable the model used without setting becomes `<var-name>`, never a made-up or conventional default.
- Rule 5 (context is read): nothing new is read about the user's machine.
- Rule 6 (warn, don't block): the line is still printed and warned about; `safety.check` runs again on the rebuilt
  line, so a rebuild can't hide a warning.
- Rule 7 (fast startup): the module and its data load only after the model answers and `safety.check` hit, like
  `templates.py` today. The PR reports the added time on a destructive answer.
- Rule 8 (dependencies): standard library only.
- Rule 9 (the prompt is a contract): `prompt.py`, the context lines and the training format don't change. The data
  file is derived from the tool YAML at the model's training commit, exactly as `templates.txt` is.
- Rule 10 (model output is untrusted): the line is split with `parse.py`'s head regex and `shlex`, and head values are
  copied as text. Nothing from the model is executed or evaluated; a line that won't split is left as it is.

## Design

1. `nl2sh.py bodies` also writes `src/dex/deletes.json` at the model's training commit: every template flagged
   `destructive: true` or whose body `safety.check` flags (131 at `main`), with its body and variables, keyed by
   command path. The path is the words of the first command before the first option, variable, `=`, path or dotted
   word (`airflow tasks clear`, `databricks fs cp`): 87 paths, 67 with one template. `safety.check` templates are
   included because that is what makes dex call a line destructive at runtime.
2. After the model answers and `safety.check` hits, `dex.deletes.fix(line)` returns the line unchanged unless all of
   these hold, and otherwise rebuilds it:
   - the body isn't a shipped template body;
   - the line is one command (no pipe, `&&`, `;` or redirect beyond what a template has);
   - its command path has exactly one destructive template;
   - the line's own destructive rules, leaving out `redirect`, `tee` and `overwrites $X` (which depends on the
     user's environment), are non-empty and equal the template's;
   - the template's flags are a subset of the line's (no flag is added);
   - the line's literal words are a subset of the template's (no literal is dropped, so a reversed copy such as
     `databricks fs cp dbfs:/x ./x` is never turned into an upload);
   - the template's variables all appear in the line's body, in the template's order (no direction is reversed).
3. The rebuild assembles the template's body with the model's head values; a template variable the head doesn't set
   gets the template's default only when that default is a placeholder, and `<var-name>` otherwise.
4. `cli.run` calls `fix` before the warnings and runs `safety.check`, the unknown-template check and the hints on what
   it returns. The "changed this" line names the words removed. Like the template list, `fix` is skipped when
   `DEX_MODEL` points at another model. Under `-q` the line is still fixed, because deletes should have one form
   whether or not warnings are shown; the notice is hidden like every other warning, as `-q` documents.
5. Tests: every shipped destructive template comes back unchanged; held-out 57 rebuilds to its reference; each case
   in the adversarial list below comes back unchanged; the shipped file matches the YAML, as `templates.txt` does.

Lines that are not destructive are never touched. The model still chooses the tool, the command and which delete.
Code only removes what the model added to the one delete it chose, and leaves every case it can't settle that way to
the warnings.

## Measurement on 0.2.0

A replay of this design (`guarded.py`, kept with the run files) on the 0.2.0 predictions, scored with `score_answer`
before and after. 36 destructive answers; 1 more doesn't parse.

| Variant | Unchanged | Rebuilt | Left (path shared) | Wrong → right | Right → wrong | Wrong → wrong |
| --- | --- | --- | --- | --- | --- | --- |
| This design | 32 on-template | 1 (held-out 57) | 3 (seen 11, 227; held-out 76) | 1 | 0 | 7 |
| D: flag-overlap tiebreak, model's values | 32 | 3 | 1 (seen 227) | 2 | 0 | 6 |

The 7 that stay wrong pick the wrong delete or the wrong command (seen 64 deletes a Databricks cluster for an EMR
request; seen 174 resets Kafka offsets for a read; seen 183 overwrites a file for a gzip backup) or are the 3 left
on shared paths. No check on the form can fix a wrong choice; that is WI-6 and WI-9's work.

Adversarial lines from the review, all left unchanged by this design (an unguarded version changed each one):

| Line (shortened) | Guard that stops it |
| --- | --- |
| `spark-submit --master local[4] app.py > run.log` | different destructive rules (only `redirect`) |
| `mysql ... -e "DROP TABLE orders"` | different destructive rules |
| `mysql ... -e "select 1"` with `DB` set in the environment | not destructive without the environment rule |
| `databricks fs cp dbfs:/tmp/x.csv ./x.csv --overwrite` | would add a flag |
| `databricks fs cp "$SRC" "$DST" --overwrite` | would add a flag |
| `databricks fs cp -r "$REMOTE_PATH" "$LOCAL_DIR" --overwrite` | variables reordered |
| `aws s3 sync s3://b/p ./out --delete` | would drop a literal |
| `kubectl scale deployment/web --replicas=0 -n prod` | different destructive rules |
| `databricks fs cp -r ... --overwrite \| tee cp.log` | more than one command |
| `flink stop --job-id ...`, `aws s3 rm ... --recursive` | path shared by two templates |

So on 0.2.0 it fixes one answer and breaks none. Its worth is the guarantee more than the count: a delete dex prints
is in a trained form, or dex says it isn't.

## Interaction with other work

- `placeholder-defaults.md` (WI-3): independent. This design keeps the model's values, so it doesn't rely on defaults.
- `local-files-tool.md` (WI-4): its `rm`, `find -delete` and `mv` templates share paths, so a mismatched local delete
  is left and warned about, never rebuilt into another local delete.
- Unset-variable hint (WI-7): runs on the final line, so a template variable the model never set shows as a
  `<var-name>` to fill in.
- Known flags (WI-8): if it ships, it runs after `fix` and checks what is printed.
- Out of scope in the 0.3.0 hand-off: "routing through a classifier or picking the tool first". This design does
  neither; it acts only when the line's own command, flags, literals and variables already single out one template.
  Also out of scope: "a warning for invented values at runtime". This design changes no value, so it stays out of
  that. Replacing values the request doesn't give with placeholders is left to 0.4, after WI-3's data shows how
  often a kept value is invented.

## Alternatives

- **B. Template-only deletes.** For destructive intents the model outputs a template id and slot values and dex
  renders the command. The most deterministic, but it changes the prompt and training format (rule 9), needs a
  retrain and a new eval format, and a wrong id is still a wrong delete. A later release, once this check shows how
  often it would matter.
- **C. A classifier picks the delete.** Out of scope for 0.3.0; stage 0 classifiers picked the right template 32–34%
  of the time against the model's 74%.
- **D. Break ties by flag overlap.** Fixes held-out 76 too, and seen 11 when values are also rebuilt, but it is code
  choosing which delete to run, which the maintainer declined.
- **E. Data only.** Leave the form to WI-6's phrasings and today's warnings. No guarantee for the next off-template
  delete.
- **F. Re-generate over the destructive templates.** When a destructive line is off-template, decode again with a
  grammar limited to that path's templates (`nl2sh.py grammar`), so the model, not code, picks among seen 11, 227 and
  held-out 76's candidates. This is a second decode, which the hand-off puts in 0.4.

## 0.3.0 or 0.4

It fits 0.3.0: no retrain, no prompt change, and it is measured on run 6's saved predictions once they exist, so it
doesn't hold up run 6. Ship criteria: zero right → wrong on seen and held-out, every adversarial line unchanged, every
rebuilt line a shipped body that still warns, and the added time reported. Value rebuilding and alternative F go to
0.4.

## Rollback

Delete `deletes.json` or the `fix` call; dex returns to today's behaviour with no other change.
