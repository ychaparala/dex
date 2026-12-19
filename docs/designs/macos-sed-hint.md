# macOS hint for `sed -i`

Status: draft, revised after the design review (MH1 to MH7 in `review_log.md`). Needs the maintainer's approval before
any code is written.

## Problem

The free-text rows added for run 7 (PR #122, #123) teach `sed -i "s/$OLD/$NEW/g" "$FILE"`
(`shell-utils.sed.replace_in_place`, 11 of 12,039 train rows). GNU `sed` accepts it. macOS `sed` requires a backup
suffix after `-i`, so it reads the script as the suffix and the file name as the script. The edit doesn't happen and
the error is confusing. From Apple's source, a file name starting with `w` is worse: `worker.log` reads as "write to
`orker.log`", which may create or empty that file.

The template list of the shipped 0.2.0 model (`src/dex/templates.txt`) doesn't have this body, so the problem arrives
with the run 7 model. The model isn't told the platform, and dex has no hint about macOS differences.

## What the user sees

On macOS only, one more line on stderr after the command:

```console
$ dex replace localhost with db.internal in config.yaml
dex: warning: this looks destructive (in-place edit). Read it before you run it.
OLD=localhost NEW=db.internal FILE=config.yaml && sed -i "s/$OLD/$NEW/g" "$FILE"
dex: macOS sed requires a backup suffix: replace -i with -i '' to edit without a backup
```

The command on stdout, the destructive warning and exit code 3 stay as they are, with or without `-q`. `-q` hides the
hint. Linux users see nothing new.

## When it shows

All of these hold:

- `sys.platform` is `darwin`, checked before anything else;
- the command after the values is `sed -i` followed directly by a substitution script (`s`, then a delimiter that
  isn't a letter, digit or space). A script there can't be a suffix the user meant;
- the `sed` first on `PATH` is `/usr/bin/sed`, so someone with GNU `sed` first isn't told to change a working command.

Everything else gets no hint: `-i ''`, `-i.bak`, `-i .bak`, `-Ei`, `--in-place`, `sudo sed`, `xargs sed`,
`kubectl exec POD -- sed -i ...` and `ssh HOST "sed -i ..."`. The advice would be wrong for some of them, and the last
two usually run on Linux. A line that doesn't tokenize gets no hint either.

The check runs after the command is printed, next to the install hints.

## Side effects

None. dex reads `sys.platform`, the command it generated and `PATH`. It runs nothing and writes nothing.

## Product rules it touches

- **1 and 2:** the command is printed as generated; the hint is text on stderr.
- **5:** `sed --version` is never run. The program's location stands in for its version.
- **6:** the destructive warning and exit code 3 are unchanged.
- **7:** no new import. Off macOS the cost is one comparison.
- **9:** the prompt, the context lines and the training data don't change.
- **10:** the line is only matched, and a malformed one gets no hint.

## Alternatives

1. **Do nothing.** The limit is in the tool's `version_note`, which only maintainers read.
2. **Rewrite the command on macOS**, `-i` to `-i ''`. This is the strongest alternative: many people copy stdout and
   never read stderr. dex already has a checked rewrite for deletes. But it makes dex responsible for detecting the
   platform and `sed` correctly every time, because a wrong guess breaks a working command, while a wrong hint only
   misleads. Choose this one if stdout must work on both systems as printed.
3. **Teach an edit that works on both.** `sed -i.bak` leaves a backup nobody asked for (rule 2). `sed -i ''` breaks GNU
   `sed`. `perl -pi -e "s/$OLD/$NEW/g"` is unsafe: with `me@example.com` as the new value it wrote `me.com`. The safe
   Perl form is too long to read at a glance.
4. **Tell the model the platform** with a context line. It changes the prompt (rule 9), needs paired rows for both
   systems and would blur run 7's comparison with run 6, for one command.

The hint wins because it is the smallest change and can't break a command.

## Left out

- **`ps aux --sort=-%mem`** (2 templates, 20 rows) and **`free -h`** (1 template, 9 rows) fail on macOS too, but with a
  plain error and no risk to files. An earlier draft replaced `ps --sort` with `sort -rnk 4`. The review showed that can
  put the header among the results, so a portable `ps` needs its own change, tested on both systems.
- **Nine Linux-only install templates** (84 rows, 38 of which don't say Linux in the request) are a separate data
  question.

## Not verified

Nothing was run on a Mac. Someone should try the printed command, the corrected one and the hint on one before release.

## Tests

- With `sys.platform` set to `darwin`: the trained command gets the hint. Each "everything else" form above doesn't,
  nor do `sed -n 1p FILE | grep -i x`, `sed -i` with nothing after it, and the trained command with GNU `sed` first on
  `PATH`.
- On Linux there is no hint. `-q` hides it. Stdout, the destructive warning and exit code 3 are the same in every case.
- The request-path import test still passes.
