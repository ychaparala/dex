# One default form that keeps the user's file

Status: draft. The maintainer chose this direction over a macOS hint and over new warnings. Needs approval of this note
before the templates change.

## Problem

Two everyday commands replace the user's file without saying so:

- `gunzip data.gz` deletes `data.gz` once `data` is written. dex doesn't warn, so the template was dropped in PR #123.
- `sed -i "s/$OLD/$NEW/g" "$FILE"` overwrites the file. On macOS it fails instead, because `sed` there requires a backup
  suffix after `-i`.

Earlier drafts treated these as two problems: a new safety rule for `gunzip`, and a stderr hint on macOS for `sed`. One
default form solves both.

## What the user sees

The same command every time, on Linux and macOS, with the original still there afterwards:

```console
$ dex unzip events.log.gz
FILE=events.log.gz && gunzip -k "$FILE"

$ dex replace localhost with db.internal in config.yaml
dex: warning: this looks destructive (in-place edit). Read it before you run it.
OLD=localhost NEW=db.internal FILE=config.yaml && sed -i.bak "s/$OLD/$NEW/g" "$FILE"
```

`gunzip -k` leaves `events.log.gz`. `sed -i.bak` leaves the old version as `config.yaml.bak`. `gzip -k` is already the
only `gzip` form taught.

## The change

1. **Rule 2 in `AGENTS.md`** gets one exception: when a command would delete or overwrite its input, and the tool has an
   option that keeps it and works the same on Linux and macOS, the template uses that option.
2. **`training/tools/shell-utils.yaml`:**
   - a `gunzip` template comes back as `gunzip -k "$FILE"`;
   - `sed.replace_in_place` is removed, and its phrasings move to the `sed -i.bak` template.
3. **Rebuild** `shell-utils` and train it in run 7. The prompt, the context lines and the format don't change.

## Side effects

dex itself still writes nothing. A command the user runs leaves one extra file: the archive or the `.bak`.

## Product rules it touches

- **2:** `-k` and `.bak` weren't asked for, so this needs the exception above. It is narrow: an option on the same
  command, never an extra step.
- **6:** no safety rule changes. `sed -i.bak` still warns. `gunzip -k` keeps its input, so it has nothing to warn about.
  `brew cleanup` gets no warning, by the maintainer's decision.
- **9:** the prompt and the format stay as they are.

## Alternatives

1. **Warn instead** (a safety rule for `gunzip` and the other compressors). It was drafted and tested, about 40 lines.
   It tells the user about the loss but doesn't avoid it.
2. **A macOS hint for `sed -i`.** The user has to read stderr and fix the command by hand.
3. **Rewrite `sed -i` on macOS.** dex would have to detect which `sed` is in use, and a wrong guess breaks a working
   command.
4. **Keep rule 2 as it is** and teach plain `gunzip` and `sed -i`. Shortest commands, but one loses a file silently and
   the other fails on macOS.

The default wins because it needs no code in dex, reads the same everywhere, and the user can undo the result.

## Limits

- It is training, not a guarantee. The model can still write plain `gunzip` or `sed -i`, and `gunzip` would get no
  warning.
- A second `sed -i.bak` run replaces the first `.bak`.
- The shipped 0.2.0 model doesn't change. This arrives with run 7.
- `ps --sort` and `free` still fail on macOS. They don't touch files and need their own change.
- `gunzip -k` and `sed -i.bak` on macOS come from Apple's documentation. Neither was run on a Mac.

## Tests

- Both templates pass lint and `bash -n`, and `sed -i.bak` still trips `dex.safety`.
- No train row has `sed -i` without a suffix or `gunzip` without `-k`.
- The eval files don't change.
