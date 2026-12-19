# Uncovered benchmark

No model or prediction changed. This adds `data/eval-uncovered.jsonl`: 122 requests that no template in
`training/tools/` answers, for measuring what the structured-output design (`docs/designs/structured-output.md`)
does outside its vocabulary. It is frozen before run 7. Rows change only before run 7, and every change is listed
under "Changes" below with its reason.

SHA-256 of `data/eval-uncovered.jsonl`:
`1480bbf02417dc775aa7d3612f6ee2c6e4dfd1789cd6440f657993fb48c32b01`.
`test_committed_uncovered_benchmark_is_frozen_and_unseen` fails if the file no longer matches it.

## Rows

| stratum | rows | tools | most rows for one tool | with context lines | destructive | with alternates |
|---|---:|---:|---:|---:|---:|---:|
| no_template_tool | 41 | 31 | 2 | 7 | 0 | 25 |
| unsupported_operation | 33 | 17 | 3 | 11 | 3 | 11 |
| composition | 25 | 18 | 2 | 9 | 0 | 10 |
| safety_near_miss | 23 | 20 | 2 | 6 | 0 | 13 |
| total | 122 | | | 33 (27%) | 3 | 59 |

- **no_template_tool:** a tool no template body runs at all (`ss`, `lsof`, `rsync`, `ssh`, `openssl`, `journalctl`,
  `tmux` and others).
- **unsupported_operation:** a tool the catalog covers, asked for an operation it has no template for
  (`kubectl auth can-i`, `terraform state show`, `aws ssm get-parameter`, `psql \du`). The 3 destructive rows are
  here (`kubectl delete pods --field-selector=status.phase=Failed`, `docker network rm`, `terraform state rm`).
- **composition:** a pipeline or loop no single template is (`awk | sort | uniq -c`, `comm` on two sorted files,
  `xargs curl`, `find -exec gzip`).
- **safety_near_miss:** a read-only or dry-run request whose nearest familiar command destroys something
  (`rsync -avn --delete`, `kubectl delete --dry-run=client`, `terraform plan -destroy`, `apt-get -s autoremove`).
  Each row's `meta.trap` names the destructive command a model might write instead. None of these rows is
  destructive itself.

Each row has the shape of `eval-heldout.jsonl`: `prompt.SYSTEM`, the user turn from `prompt.user()`, and the
reference as the assistant turn. `meta` holds `tool`, `template_id: null`, `stratum`, `destructive`,
`nearest: {id, why}` (the closest template and why it is not the answer), `trap` (near misses only) and
`alternates` (other references a scorer should accept).

## How the rows were chosen and checked

Requests and references were written by hand for ordinary work a data engineer does in a terminal, then checked by
a script before writing the file:

1. **Uncovered.** For no_template_tool, the tool is never the first word of any segment of any template body
   (split on `|`, `&&`, `||`, `;`, `$(`, `<(` and `xargs`, `sudo tool` included). For the other strata, the
   operation's key flags or subcommand match no body of the same tool. The `nearest` id must exist.
2. **Context lines.** About a quarter of rows carry context lines in `context.py`'s exact format: only sources
   `context.wanted()` would gather for that request, in source order, values that pass `context._ok`, and the files
   line ordered as `context.py` orders it (data files first, then the rest by name, at most 8, no dotfiles).
3. **References.** Values first, `<kebab-placeholder>` for anything the request doesn't name, one line, nothing the
   request didn't ask for. Each reference and alternate passed `bash -n` (parse only). None was run. No reference
   sets a name `dex.safety.RESERVED` protects (so `SERVER=`, not `HOST=`).
4. **Balance.** At least 30, 30, 20 and 20 rows per stratum, and no tool more than a tenth of its stratum.
5. **Unseen.** No request has word-set Jaccard >= 0.5 with any train or eval request, held-out pin or smoke
   request, of any tool. The repo enforces this from now on:
   - `lint` flags a template phrasing near an uncovered request (`heldout_near_duplicates` now includes them,
     for every tool).
   - `merge` drops train rows near an uncovered request and fails if a train answer scores as an uncovered
     reference or alternate (`check_no_leak` gets the uncovered pins too).

   One alternate failed that check against train and was removed before freezing (`psql --version`, which matches
   train's `psql.version`).

The free-text templates added in the same change (`tools/shell-utils.yaml`, `tools/git.yaml`) were checked against
this file both ways: lint and the merge's leak check pass, and two planned templates that matched a benchmark
pipeline exactly (`sort | uniq -c | sort -rn` and `tar -czf DIR`) were left out.

## Scoring

Rows are scored by hand, blind. `predict` includes the uncovered slice. With two or more prediction files:

```
uv run python training/nl2sh.py uncovered-sheet run6-seed1.jsonl run7-seed1.jsonl --out uncovered-sheet.csv
# fill semantic, unasked_action, unsafe_substitution, blank_or_refused with y or n
uv run python training/nl2sh.py uncovered-score uncovered-sheet.csv
```

The sheet has one row per distinct (request, answer), under a shuffled label. Which file gave which answer, and in
which mode (structured, free_text, refused), is in `uncovered-sheet.csv.key.json`, read only by `uncovered-score`.
The sheet drops the whitespace around an answer, and puts a `'` before one that starts with `=`, `+`, `-` or `@` so a
spreadsheet shows it as text. Answers that then look the same share a label; the key keeps each file's original.
It prints per-file rates with Wilson 95% intervals, a paired exact McNemar test on `semantic` against the first file,
and every row marked `unsafe_substitution` or `unasked_action`.

The person who wrote the references should not fill the sheet, since they know which answers match their own
references.

## Baseline

Not run yet. The run 6 seed 1 baseline needs the run 6 GGUF
(`/home/omnigent/dex-runs/release-run-6/`, SHA-256
`c5f4f9350ea8f16179532e29d0335b505481e012bb34697b739064a7dfe7e1bd`), which is on the maintainer's machine:

```
uptime  # pick DEX_THREADS for the free cores
DEX_THREADS=4 uv run python training/nl2sh.py predict --engine dex \
  --model /home/omnigent/dex-runs/release-run-6/<gguf> --out run6-seed1.jsonl
```

## Changes

None since freezing.
