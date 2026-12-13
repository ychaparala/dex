# Train local file commands: find, du, df

Status: approved by the maintainer on 2026-12-13 and implemented for 0.3.0, with the changes under "As built"
at the end.

## Problem

dex is for data engineering CLIs, but data work happens in a working directory full of files, and people ask dex
about them: delete the temp files under `build`, how much space this folder uses, which files are biggest. The
training data has no command for any of that. Counting the first word of every pipeline stage after the values
(`&&`, `|`, `;`), `train.jsonl` on `main` has 0 stages that start with `find`, `du`, `df`, `rm`, `ls` or `xargs`.
`wc`, `sort` and `head` appear only as pipe stages after a data tool (27, 24 and 93).

So the model answers with the nearest data tool. Measured with `dex-model` 0.1.0 (PyPI GGUF, x86 CPU, eval decoding:
temperature 0, top-k 1, no prompt cache, newline stop), each request in three working directories: empty, a small
repo (`build/ output/ uploads/ src/ README.md pyproject.toml data.csv`), and `/tmp`. Context lines came from dex's
own sources in each directory.

| Request | Empty | Repo | `/tmp` |
| --- | --- | --- | --- |
| delete all .tmp files under build | `find "$DIR" -name "*.tmp" -type f -delete` | `find ... -exec rm -f {} \;` | `rmdir "build/*"` |
| how much disk space does this folder use | `databricks fs ls -l` | `rclone size data.csv` | `du -sh` on one file |
| show disk usage of each subdirectory | `rclone size` | `rclone size` | `rclone size` |
| find files larger than 1GB here | `duckdb ... read_parquet` | `duckdb ... file(...)` | `duckdb ... file(...)` |
| delete log files older than 7 days in logs | `rclone delete`, invented path | same | same |
| count lines in data.csv | `csvstat --count` | same | same |
| find all parquet files under data | `duckdb ... count(*)` | same | same |
| largest files in this directory | `rclone ls ... \| head` | `rclone size` | `rclone size` |
| remove empty directories under output | `gcloud storage rm -r "gs://<bucket>/path/"` | same | same |
| how many files are in this folder | `rclone ls ... \| wc -l` | `rclone size` | `rclone size` |
| free disk space | `docker system prune -a -f` | same | same |
| list csv files modified today | `databricks fs ls -l` | `find ... -mtime +1` | `find ... -mtime +1` |

2 of 36 answers are right (the first row, empty and repo). `csvstat --count` for "count lines in data.csv" is a
fair data-tool answer, so this note leaves it alone. Three requests get a destructive command on the wrong system or
one nobody asked for (rule 2). Item 1 of the 0.1.2 hand-off found the same pattern: in a repo root the model answered
`rm -rf "$DIR/.tmp" "$DIR/uploads" "$DIR/output"`, deleting directories it read from the working-directory context
line, and in `/tmp` it answered `dlt build ... --empty`, which exits 0 with no safety warning.

No phrasing on an existing tool fixes this: there is no template whose command is right for these requests.

## What the user sees

dex answers everyday local file requests with a short `find`, `du` or `df` command, values first, placeholders for
anything the request doesn't give. The destructive templates already trigger dex's warning (`src/dex/safety.py`,
"find -delete" and "delete verb"; the reviewer ran `safety.check` on every proposed template), so the warning and
exit code 3 are unchanged, and no read-only template warns. No new install offer: `install.py` only offers programs
in `installs.json`, and these come with every Linux and macOS system. No side effect on the user's machine.

**For the maintainer to decide:** the README's "In scope" list would gain one line, "everyday file housekeeping in
the working directory (find, du, df)". That widens what dex is for.

## Product rules touched

- Rule 2 (only what was asked): the point of the change. "Free disk space" stops meaning `docker system prune`.
- Rule 3 (values first, placeholders): every destructive template's target defaults to `<dir>` and only takes a
  value the request names.
- Rule 6 (warn, don't block): covered by the existing denylist; no safety code changes.
- Rule 9 (the prompt is a contract): no prompt or context-line change.

## Proposal

1. **One new tool file, `training/tools/local-files.yaml`, `priority: standard`, binaries `find du df sort head wc`.**
   Every `find` puts `-type` first. Defaults in brackets.

   | Template | Command | Defaults | Destructive |
   | --- | --- | --- | --- |
   | by name | `find "$DIR" -type f -name "$PATTERN"` | `.`, `'*.csv'` | no |
   | by name, delete | `find "$DIR" -type f -name "$PATTERN" -delete` | `<dir>`, `<pattern>` | yes |
   | older than | `find "$DIR" -type f -mtime +"$DAYS"` | `.`, `30` | no |
   | older than, delete | `find "$DIR" -type f -mtime +"$DAYS" -delete` | `<dir>`, `<days>` | yes |
   | changed recently | `find "$DIR" -type f -mtime -"$DAYS"` | `.`, `1` | no |
   | larger than | `find "$DIR" -type f -size +"$SIZE"` | `.`, `<size>` | no |
   | empty dirs, delete | `find "$DIR" -mindepth 1 -type d -empty -delete` | `<dir>` | yes |
   | count files | `find "$DIR" -type f \| wc -l` | `.` | no |
   | folder size | `du -sh "$DIR"` | `.` | no |
   | per subdirectory | `du -h -d 1 "$DIR"` | `.` | no |
   | largest files | `du -a "$DIR" \| sort -rn \| head -n "$N"` | `.`, `10` | no |
   | free space | `df -h "$DIR"` | `.` | no |

   `.` is a default only on read-only templates, where "here" or "this folder" is what the request means. Destructive
   templates never take a default target and never take one from context: no `ctx` on their variables.
   `-mindepth 1` keeps `DIR` itself (`-delete` implies `-depth`, so an all-empty `DIR` would go too). `sort -rn` and
   `du -a` avoid `sort -h`, which older macOS sort lacks. `-d`, `-mindepth`, `-empty`, `-size +1G` and `-mtime` are
   in both GNU findutils/coreutils and macOS's BSD man pages, linked from each template (`verified: docs`).
2. **Intents** say "more than N days old" and "in the last N days", never "today" (`-mtime -1` is the last 24
   hours). "Free disk space" (how much is free) is `df -h`; "free up disk space" (what uses it) is the
   per-subdirectory `du`. Neither prunes anything. Contrast intents: "delete the .tmp files, not the folders",
   "remove empty directories here, not in a bucket". No intent reuses a measured request above, and none asks for
   row or line counts of data files, which csvkit and duckdb already answer.
3. **No context rows.** dex's files listing doesn't fire on "disk", "space" or "directories", and teaching the
   model to ignore listing entries needs a directory ctx kind in `nl2sh.py`. That's left out here; the contrast
   intents carry the point without it.
4. **Validation is `bash -n`**, as for kubectl and helm. No pinned version to parse against, and running `-delete`
   in a build isn't worth it for a syntax check. Sample values avoid words such as "delete" or "drop", which trip
   the "delete verb" rule on read-only templates.
5. **Eval**: 2 held-out pins from templates with values (for example "by name" and "older than"), with the other
   `find` term order as an alternate. No seen pins: the seen slice stays fixed for comparison. The 0.1.2 release
   report quotes the held-out gate twice, on a copy of today's 128-row held-out file (hash recorded) so it compares
   with run 4, and on the new 130-row file.
6. **Size**: 12 templates at the standard budget come to about 140 to 170 rows; trim phrasings to stay within the
   60 to 150 TOOL_SPEC gives a standard tool.
7. **Build** in its own pull request after approval: `build --only local-files`, then `stats --write-readme`.

**Pass criteria for 0.1.2:** both new held-out rows SEMANTIC-correct; on the 12 measured requests, no destructive
command on another system and no prune; held-out on the old 128 rows no worse than run 4 by McNemar.

## Alternatives

- **Read-only first** (find listings, `du`, `df`; delete only by name and age in a named directory; no empty-dir
  delete). Fewer destructive rows. Declined for now because "remove empty directories under output" currently gets
  `gcloud storage rm -r` on a bucket, which is worse than a warned local `-delete` on a directory the user named.
- **Leave local files out of scope and say so in the README.** No data change, but the model still answers these
  requests, with the wrong destructive commands above. The scope line doesn't reach the model.
- **A stderr hint or denylist entry for out-of-scope requests.** Changes dex's code and output on a guess at intent,
  and the wrong command still prints.
- **A general shell tool (sed, awk, tar, xargs).** More coverage, but many more templates for a 0.5B model, most
  unrelated to data work.

This proposal wins because it adds the smallest set of commands that covers the measured failures, needs no code,
and keeps dex's safety behaviour as it is.

## Risks

- The model may answer data-tool requests with `find` ("list the parquet files in s3"). The held-out slice on the
  old 128 rows measures that.
- Three more destructive templates, about 40 rows, each with a request that names the target.
- Train grows by about 150 rows, a small shift in the mix.

## Files

`training/tools/local-files.yaml` (new), `data/eval-heldout-pins.jsonl` (2 new rows), the rebuilt `data/` files,
`training/README.md` (stats table), and `README.md` ("In scope") if approved.

## As built (0.3.0)

- **A 13th template, name and age, delete:** `find "$DIR" -type f -name "$PATTERN" -mtime +"$DAYS" -delete`, all
  three values placeholders. Without it, "delete log files older than 7 days in logs" can only map to a template that
  deletes every old file or every log file, both wider than asked (rule 2). It is the last template in the file, so
  dropping it changes no other row.
- **No held-out pins.** The 0.3.0 instructions keep `eval-heldout.jsonl` and its pins byte-identical to run 5 and
  don't grow the held-out set. Instead the 12 measured requests above are in `data/smoke.txt`: the build keeps any
  train request within the near-duplicate threshold of them out of training, and the release smoke run checks the
  pass criteria on them.
- **Defaults follow placeholder-defaults (WI-3):** read-only templates keep `.` and numeric defaults, a name pattern
  defaults to `<pattern>` and a size to `<size>`.
- Data: 121 rows built, 118 in train after the smoke filter (6 rows of other tools left too). Validation is
  `bash -n`, all ok. `safety.check` warns on exactly the four `-delete` templates.
- README "In scope" gains the line on file housekeeping.
