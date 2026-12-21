# Design review log

Draft: `design_draft.md` (first version). Three reviewers read only the draft and the code it references, each with one
lens. 29 findings; 24 accepted in full or in part, 5 declined. Section numbers refer to the revised `design_draft.md`.

## Correctness and edge cases

| # | Finding | Decision |
| --- | --- | --- |
| C1 | `print -z` interprets backslashes, so `\t`, `\n` and `\c` change the command | **Accepted.** `print -rz` and `print -rs` (§9). |
| C2 | zsh globs and redirects unquoted request words (`> 100`, `*.csv`, `what's`) | **Accepted.** `alias dex='noglob dex'`; docs point to the key binding or quotes for `> \| ; ' " #` (§9). |
| C3 | Request words starting with `-` are parsed as options (`-mtime +7`, `-h`) | **Accepted.** Options must come first; parsing stops at the first request word. The wrapper only looks at leading options (§3, §9). |
| C4 | Multi-line or truncated output prints a broken command with exit 0 | **Accepted.** Exit 1 on unbalanced quotes, a trailing `\`, or `finish_reason: "length"` (§6, §7). |
| C5 | Stripping backticks and `> ` corrupts `` echo `date` `` and `> out.txt` | **Accepted.** Backticks are stripped only when one pair wraps the whole line; `> ` is no longer a prompt marker (§7). |
| C6 | Proxy env vars route the "local" request through a proxy | **Accepted.** dex never uses proxies (§6). |
| C7 | Timeouts reported as "unreachable"; `HTTPException`, `ValueError` and Ctrl-C give tracebacks; timeout semantics unclear | **Accepted.** Separate timeout message; both caught as errors; Ctrl-C exits 130 quietly; timeout documented as per connect and per read (§6). |
| C8 | Context claims a profile is "in use" when the CLI would use another | **Accepted.** Only what the tool would really use: env var, `default`/`DEFAULT`, the configured default connection, the active gcloud config, the first kubeconfig file that sets `current-context`. No first-entry fallbacks (§5). JSON kubeconfigs are skipped, marked as a shortcut. |
| C9 | Context values with spaces, newlines, `</request>` or inline comments break the prompt or the command | **Accepted in part.** Values with whitespace, control characters, `<` or `>`, or over 64 characters are skipped; inline comments are dropped (§5). Not flagging the `A=1 cmd` env-prefix form, because it is a valid command. |
| C10 | Widget merges stderr into the buffer; `--init=zsh` form; `DEX_BIN` splitting; exit 3 swallowed; Ctrl-C in the widget | **Accepted.** stderr captured separately; leading `--opt=value` forms handled; `DEX_BIN` removed (P7); the wrapper returns dex's exit code (§9). |

## Security and safety

| # | Finding | Decision |
| --- | --- | --- |
| S1 | Generic destructive forms missed: `>` redirects, `truncate -s`, `/bin/rm`, `bash -c 'rm ...'`, `mv`, `cp -f`, `tee`, `chmod -R`, `crontab -r`, `wipefs`, `curl \| sh`, `curl -XDELETE` | **Accepted**, except `$(echo rm) -rf`: a denylist can't catch obfuscation, so sanitising context (S7) is the defence there (§8). |
| S2 | Tool-specific misses: `gsutil rsync -d`, `bq --replace`/`cp -f`, `snow stage remove`, `REMOVE @stage`, `kafka-delete-records`, `kafka-configs --alter`, `kubectl scale --replicas=0`/`drain`, `compose down -v`, `hdfs -put -f`, `rsync --remove-source-files`, `azcopy remove`, `dbt clean`, `git branch -D`/`stash drop`, `FLUSHALL`, `UPDATE` without `WHERE`, `ALTER ... DROP`, `COPY ... TO` | **Accepted** (§8). `tests/test_training.py` renders every tool template and checks that each pair a tool pattern or template flag marks destructive warns, and direct cases in `tests/test_safety.py` cover every command listed here, even where no rendered pair exercises it. |
| S3 | `VAR=value && cmd` overwrites variables in the user's shell (`AWS_PROFILE=prod`, `PATH=...`) | **Accepted.** Warn (exit 3) when an assigned name is already set in the environment or is on a reserved list (§8). The generator should avoid such names; passed on to the training-data work. |
| S4 | Context and the API key go through a proxy in clear text | **Accepted.** Same fix as C6. |
| S5 | Redirects bypass the scheme check and copy `Authorization`; remote plain-http endpoints accepted silently | **Accepted in part.** Redirects are refused; `DEX_API_KEY` is never sent over plain http to a non-loopback host. Not warning on every non-loopback endpoint, because the user set it on purpose (§6). |
| S6 | `print -z` changes the line after the check ran | **Accepted.** Same fix as C1. |
| S7 | Attacker-chosen file or profile names can inject prompt structure | **Accepted.** Same fix as C9. Model output is untrusted, and the denylist is the only check on it (§7). |
| S8 | Control characters and ANSI escapes in output can disguise a command | **Accepted.** Exit 1 on C0 (except tab), DEL or C1 characters in the line; error text is escaped before printing (§7). |
| S9 | Editing a value can make a command more destructive than what was checked | **Accepted in part.** `rm` is always flagged already. Using `${VAR:?}` in destructive templates is passed on to the training-data work. Declined for now: re-checking the edited buffer on Enter, which needs an accept-line hook nobody asked for. |
| S10 | Widget stderr in the buffer; the plugin evaluates whatever `dex` is on `PATH` (`pip install dex` is another project) | **Accepted.** stderr separate (C10); the plugin evaluates `--init` output only when it starts with dex's header line; docs say `dex-cli` (§9). |

## Simplicity (ponytail)

| # | Finding | Decision |
| --- | --- | --- |
| P1 | The hand-written assignment scanner exists only for one error check | **Accepted.** Replaced by one regex for leading assignments plus `shlex` for quote balance (§7). |
| P2 | gcp, airflow, kafka and dbt sources weren't asked for | **Declined.** The training generator's context table has all four, so dex must send them for the prompt to match. The DAG-id guess is marked as a shortcut. |
| P3 | ruff's `S` rules duplicate bandit, hence double suppressions | **Accepted.** Bandit stays; `S` is dropped from ruff (§11). |
| P4 | The Makefile duplicates uv and is wrong for dependency groups | **Accepted.** Only `make serve` stays; everything else is `uv sync`, `uv run`, `uv build` and pre-commit (§11). |
| P5 | `--context all`, `max_tokens`, endpoint suffix branches, `DEX_API_KEY` | **Accepted in part.** `--context auto/all/none` becomes `--no-context`; `max_tokens` is fixed; only a trailing `/v1` is tolerated, because OpenAI-compatible servers often advertise that URL. `DEX_API_KEY` stays: `llama-server --api-key` is a common setup. |
| P6 | Placeholder tool configs and the `train` extra come before the code | **Declined.** Both were asked for explicitly. |
| P7 | `DEX_NO_WRAP` and `DEX_BIN` | **Accepted.** Removed; `command dex` and `PATH` cover them. |
| P8 | The extension-extraction loop in keyword matching is dead code | **Accepted.** Removed. |
| P9 | The `Env` dataclass exists only for tests | **Accepted.** Sources read the real environment; tests use `monkeypatch` and `tmp_path`. |

## Passed on to the training-data work

- Variable names in templates should not collide with real environment variables (`AWS_PROFILE`, `PATH`, `HOST`, ...).
- Destructive templates should use `${VAR:?}` so an emptied value fails instead of widening the command.
- Context values that dex now skips (whitespace, control characters, `<`, `>`, over 64 characters) shouldn't appear
  in training context lines either.

## Second version: decisions from the maintainer

After the first review, the maintainer asked for three changes, folded into the second version of `design_draft.md`:

| Decision | Effect on the design |
| --- | --- |
| Try typer-slim, then drop Typer: "if all we support is just dex, and then the request, we don't need typer at all" | argparse, imported only when an option is given; hand-written zsh completion (§3, §10). |
| Latency "as fast as it can get with native Python" | The client imports only `os`, `sys`, `socket` and `json`; everything heavy runs in a warm process (§5). |
| No network and no API key: the model ships with the product | In-process llama.cpp in a warm local process over a Unix socket; the model as a separate `dex-model` package (§6, §11). |
| Limit the number of dependencies | Two runtime dependencies, the inference library and the model; each justified (§11). |

Findings from the first review that this makes moot: C6, S4 and S5 (proxies, redirects and the API key: there is no
HTTP any more) and the timeout half of C7. Their protections aren't needed because nothing is sent over a network.
The warm process is new attack surface on the local machine; §6 limits it to a `0700` directory and a `0600` socket
owned by the user, with no TCP port.

## Review of the second version

A fresh reviewer read only the second version, with three lenses (correctness, local security, simplicity), on the
new sections. 10 findings, all accepted.

| # | Finding | Decision |
| --- | --- | --- |
| N1 | An old process exiting after "restart" or idle can unlink a newer process's socket, leaving orphans | **Accepted.** Remove the socket only if the path is still the inode this process bound; clients retry once on a closed connection (§6). |
| N2 | One socket for every install and model makes a pipx install and a dev venv restart each other on every call | **Accepted.** Socket named by a hash of version, `sys.prefix`, model path, size and mtime, and threads; no "restart" message (§6). |
| N3 | Sending the whole environment to a long-lived process is more than needed, and context resolved there sees the server's home and cwd; `--show-prompt` would load the model | **Accepted.** Context, parsing and the denylist run in the dex process; only the rendered prompt crosses the socket (§5, §7, §9). |
| N4 | `sun_path` is 104 bytes on macOS, so long `TMPDIR`s, `tmp_path` and homes fail; NFS homes share sockets across hosts | **Accepted.** Per-platform locations, a length check with a fallback, never the home directory (§6). |
| N5 | No `lstat`/owner check on the socket itself; `sudo -E` mixes root and the user | **Accepted.** `lstat` checks against `geteuid()`, socket type and owner, peer uid on both sides (§6). |
| N6 | A child that dies at once still costs 30 s; llama.cpp's errors go to `/dev/null`; no read timeout; a stale lock file | **Accepted.** Poll the child, log its stderr, read timeouts, `EAGAIN` as busy, `flock` (§6). |
| N7 | argparse's abbreviations (`--vers`) disagree with the zsh wrapper's exact matches | **Accepted.** argparse dropped for an exact-match loop over leading options (§3). |
| N8 | Rendering ChatML through each library's template code can differ from the training render | **Accepted.** `prompt.py` renders the string itself and uses raw completion; a byte-for-byte test (§4). |
| N9 | Option D breaks the offline promise, and B depends on PyPI granting a request | **Accepted.** Option E, the GGUF split into wheels under 100 MB, as the fallback; D not planned (§11.2). |
| N10 | Threads at CPU count oversubscribe efficiency cores and hyperthreads | **Accepted.** Default to performance or physical cores (§3). |

Also raised: an accuracy gate and an Apple Silicon measurement before the model size and the warm process are final
(accepted, §5, and passed on to the training-data work); `json` imports `re`, so the import check in CI allows it.

## Review of the implementation

A code review of the whole diff before the first commit, at high effort. 10 findings, all fixed, each with a test.

| # | Finding | Fix |
| --- | --- | --- |
| R1 | A redirect to a quoted target (`> "$OUT_FILE"`) wasn't flagged, because quoted text was deleted before the redirect check; 112 training pairs write files this way | Quoted words are replaced by a stand-in word instead of deleted (§9). |
| R2 | zsh's own variables weren't reserved: `COLUMNS=...` breaks the line editor, `SECONDS=...` resets the timer, and the data teaches both | `COLUMNS`, `LINES`, `SECONDS`, `TZ`, `LC_*`, `ZSH_*` and others added; the clashing template variables were renamed and the generator's lint now rejects a reserved name. |
| R3 | `| sudo tee /etc/hosts` and `/usr/bin/tee` slipped past the tee rule | The rule starts like the others, after `sudo`, `env` or a path. |
| R4 | `| xargs rm` and `| xargs mv` at the end of a line weren't flagged | `rm` and `mv` may end the line. |
| R5 | `2>err.log` and `&>out` truncate files and weren't flagged | The redirect rule lets `N>` and `&>` through, still skipping `>>`, `>&N` and /dev/null. |
| R6 | Context values could hold backticks, `$`, quotes or `;` from a hostile file name | Values use the generator's safe characters only. |
| R7 | Only the leading group of assignments reached the shell-variable check, so `A=1 && PATH=/x && ls` and `export PATH=...` weren't flagged | `parse.assignments` walks every simple command in the line. |
| R8 | `DEX_IDLE=inf` crashed the warm process (socket timeout overflow); `nan` passed the check | Non-finite values are a usage error; values are capped at a year. |
| R9 | `docker container prune`, `network prune` and `builder prune` weren't flagged | Every `docker ... prune` and `... rm` is. |
| R10 | `DEX_THREADS=0` ran on one thread instead of choosing automatically | 0 means auto, in the dex command and the warm process. |

## Review of missing-cli-hint

A reviewer with fresh context read `missing-cli-hint.md`, AGENTS.md and the code it names. Verdict: approve with
fixes. Items marked "Maintainer" change the design and wait for a decision.

| # | Finding | Decision |
|---|---------|----------|
| H1 | Some hints are `curl ... \| sudo bash` installers (astro, databricks, rclone, helm). Printing one strains rule 1 even on stderr. Suggests package-manager commands only, and the docs link for script installs. | The maintainer chose the docs link. Every script install now gives the tool's install page (also docker, aws, abctl, az), and a test keeps `curl` out of shipped commands. |
| H2 | Hint commands chain steps, and the apt-get ones use `-y`. Not a rule 2 break (stderr), but `-y` skips the user's own check. | The maintainer chose to drop it. A test keeps `-y` out of shipped commands. |
| H3 | Linux is one OS: apt and snap are assumed, and `sudo` is assumed for root. Wrong on Fedora, Arch, Alpine. | The maintainer chose the wording: apt hints say "on Debian/Ubuntu". |
| H4 | Shell functions and aliases (`conda`, `nvm`) aren't on `PATH`, so they get a false "not found". | The maintainer chose this: only programs in `installs.json` get a hint. |
| H5 | The note left out part of what dex reads (`installs.json`, the uv and pipx env vars, installer lookups). | Note corrected. |
| H6 | The note said one line per program (they share lines), showed only macOS, didn't say raw platform names like `win32` show, nor that a home path can. | Note corrected. |
| H7 | Install hints printed before the destructive warning, so the warning could scroll past (rule 6). | Fixed: the warning prints first. |
| H8 | The dbt hint holds an `<adapter>` placeholder that the "fill in" line doesn't flag (rule 3). | Resolved by `dbt-install.md`: the hint becomes `uv tool install dbt-oss`, with no placeholder. |
| H9 | Alternative not considered: "not found" plus an explicit `dex install <tool>`, or a hybrid. | Added to the note as alternative 4. The maintainer has since asked for an interactive install offer; that gets its own note. |
| H10 | Package names (`duckdb-cli`, `get-helm-4`) weren't checked offline. | Rechecked every `installs.json` package against its official upstream source. No typosquats or unofficial forks. `duckdb-cli` is DuckDB's official PyPI CLI. `get-helm-4` is Helm's official installer script; only a training template uses it, and the install table uses `brew install helm`. |

## Review of install-offer

A reviewer with fresh context read `install-offer.md`, AGENTS.md, `missing-cli-hint.md` and the code it names.
Verdict on the first draft: rework. Every finding is answered in the reworked note; the choice of option is the maintainer's.

| # | Finding | Decision |
|---|---------|----------|
| I1 | Running an installer reaches the network, and the note didn't admit rule 4. | Rule 4 wording added to option A. |
| I2 | The zsh function captures stdout, so the installer's output would land on the prompt. | Option A sends the installer's output to stderr. |
| I3 | With stdout captured, the user is asked before seeing the command. | Superseded by the maintainer: the install is an intermediate step, so the question comes first and the command lands after it, with no echo. |
| I4 | dbt's install holds `<adapter>` and can't run as is. | Commands with a placeholder are never offered. |
| I5 | `brew install` isn't always user level: casks can ask for a password, a prefix can belong to another user, taps add sources, and brew may update other formulae. | Core formulas only, prefix must be writable, and the question says Homebrew may update. |
| I6 | Ctrl-C at the question would abort the zsh function, and Ctrl-C during the install wasn't covered. | Both spelled out: the command still lands on the prompt. |
| I7 | Chaining the install onto the line breaks rules 2 and 3, though the note said it needed no rule change. | Corrected; that alternative is rejected. |
| I8 | A uv or pipx folder off `PATH` means the installed CLI won't run. | Not offered then; the hint stays. |
| I9 | The question blocks, and checking only stdin and stderr would hang a user's own `x=$(dex ...)`. | Asked only when the zsh function sets `DEX_ASK=1`. |
| I10 | Which CLI gets the one question, and that its installer must be present, weren't said. | First in the line, installer on `PATH`. |
| I11 | `--no-ask` isn't needed: the widget already redirects stderr. | Dropped; `DEX_ASK` replaces it. |
| I12 | The hint and the question could name different commands. | One rule picks both. |
| I13 | Security sound; say the command is split with `shlex` and run from the installer on `PATH`. | Stated. |
| I14 | Missed alternative: queue the install on zsh's buffer stack, so dex runs nothing and no rule changes. | Added as option B, which the note recommended. The maintainer chose option A, with the rule 1 and 4 wording. |

## Review of dbt-install

A reviewer with fresh context read `dbt-install.md`, AGENTS.md and the code and docs it names, and checked the dbt-oss
package and dbt's docs upstream (the package was inspected as data, not run).

| # | Finding | Decision |
| --- | --- | --- |
| D1 | The note offered dbt v2 while the training data still targets dbt Core 1.x (`DBT_PROFILES_DIR` template). | Fixed: the incompatible template moves to `--profiles-dir`, which both versions accept, in the same change. No model has shipped, so this costs no retraining. |
| D2 | The Postgres gap should be in the hint, not only the note. | Declined for now: the install table has no note field, and adding one is a format and code change. The hint's `docs` entry points to dbt's install page, which covers Postgres. |
| D3 | The note understated failure on musl, old glibc and offline, where dex still asks. | Fixed: new "When it fails" section. No platform or network checks are added (the second would break rule 4). |
| D4 | The pipx fallback is unverified and dbt documents only uv. | Fixed: pipx removed. |
| D5 | The note claimed dbt deprecates the `dbt-core` name; the cited page doesn't say so. | Fixed: claim removed; the OSS install page is cited for uv. |
| D6 | Side effects were incomplete (tool env, link, cache, dependencies, managed Python). | Fixed: listed in "Side effects". |
| D7 | Prefer a docs-only hint until v2 compatibility is settled. | The maintainer chose the dbt-oss offer (alternative 2). The docs-only hint stays recorded as alternative 1. |

## Review of model-under-pypi-limit

A reviewer with fresh context read `model-under-pypi-limit.md`, AGENTS.md, §11.2, `docs/releasing-the-model.md`,
`training/package/package_model.py` and the measurements in `training/results/q5k-embedding.md`, without rerunning
quantization or packaging.

| # | Finding | Decision |
| --- | --- | --- |
| P1 | Option 1 still recommended `q5_K` (fallback `q4_K`) and a future GPU run, although both K-quant overrides fail (896 isn't a multiple of 256) and the chosen build is measured. | Fixed: option 1 now describes shrinking the tied embedding, names `q4_0` as chosen, compares against standard Q4_K_M from the same checkpoint, and keeps the failed K-quant attempts as history. |
| P2 | The runbook still presented the choice as open, gave the failing `q5_K` flag, and packaged a generic `dex.gguf`; `--quant` only labels the manifest. | Fixed: the runbook builds `dex-release.gguf` with `--token-embedding-type q4_0`, packages exactly the evaluated GGUF, and records the quantize command, llama.cpp revision and splitter version in the release notes. `docs/training.md` and the finetune README point to it. A later `--single` release ships the same evaluated GGUF. |
| P3 | A non-significant McNemar result doesn't establish equal accuracy, and offsetting unsafe counts can hide a worse row; "triaged by hand" left the consequence undefined. | Fixed: the gate is named a regression screen (exact McNemar, α = 0.05, strict and semantic), every new unsafe row needs a recorded disposition, and an unresolved, materially worse row holds the release. |
| P4 | "Holds on both runs" covered only two checkpoints; nothing repeated the gate for a new model, and the report's stricter "no new unsafe rows" criterion was superseded without saying so. | Fixed: a per-checkpoint release gate, including absolute scores and a wheel rebuild and size check, and the note says the maintainer replaced the report's criterion. |
| P5 | Sizes mixed units and artifacts. | Fixed: the limit is 100 MiB (104,857,600 bytes) per file, 200 MiB for organization projects; tensor and wheel sizes are labelled, and headroom is quoted from the largest wheel (6.26 MiB for `q4_0`). |
| P6 | §11.2 blurred eligibility for an increase with approval. | Fixed: PyPI considers a request only once an under-limit release exists and decides case by case; the useful split release comes first. |
| P7 | Untested embedding types and the tied-head tradeoff weren't distinguished from measurements. | Fixed: `q4_1`, `iq4_nl` and `q5_1` are marked untested and `q5_1`'s fit is an estimate; the note explains why the output head can't stay Q8_0 alone. |
| P8 | The user-visible section omitted rule 1 and the install footprint. | Fixed: the note states what the install adds, that inference is offline and suggestions still go through the safety checks, and that the prompt contract is unchanged. |

After the review the maintainer simplified the gate from P3 and P4: the per-release paired comparison against a
standard Q4_K_M build is dropped. Only the `q4_0` build is evaluated, on the held-out slice, against an absolute
threshold the maintainer records from the first held-out run, with every unsafe row dispositioned; the packager checks
the embedding type and records the GGUF hash. P3's and P4's points about manual triage, absolute scores and
evaluating the exact shipped file carry over.

## Review of heldout-eval

Codex reviewed PR #37 (head c5f2f3b) and the note `heldout-eval.md` together. Rows are one-based lines of the
first version's `eval-heldout-pins.jsonl`.

| # | Finding | Decision |
| --- | --- | --- |
| H1 | Semantic leak: held-out row 117 (`apply ddl/create_tables.sql to snowflake`, `CONN=default`) is a SEMANTIC match for train's `CONN=dev` answer, which the normalized-string check misses. | Fixed: `check_no_leak` also fails on any train answer that `score_answer` matches against a held-out reference or alternate for its request. A sound prefilter keeps merge fast: only answers with the same word skeleton are checked. It found only row 117, which is replaced. A test covers the renamed-variable case. |
| H2 | Answerability: rows 3, 7 and 59 invent consequential values or contradict the request (rules 2 and 3). Audit all 133. | Fixed: a script rejects any value not named in the request or context, not a placeholder, and not a `default` connection or profile. Then every selected row was read by hand, and 33 templates that add unrequested limits, pagers, `--yes`, overwrite, deploy or auth modes, or invented queries, payloads, fields, branches or paths were excluded. 56 rows removed and 51 added; `training/results/heldout-eval.md` lists each with its reason. trino and mysql now have no rows, because every template defaults to an unnamed server or user. Re-review at be25d9d found rows 83 (helm rollback), 98 (port-forward) and 99 (delete Spark app) still hard-coding `NAMESPACE=default`. Closed: the `default` exception now covers only connections and profiles; the three rows are replaced by helm uninstall in `data` (request), the Spark UI port-forward with the namespace from context, and `kubectl get pods` in `airflow` (request), and `kubectl.secret.from_literal` is excluded. The semantic guard and the value audit were rerun over all 128 rows: every argo, helm and kubectl namespace is named in the request or context, and no value lacks a source. Train stays at 5,437 rows, removals only. |
| H3 | A held-out-only predictions file fails, because `score` always activates the seen slice. | Fixed: `score` scores exactly the slices the file covers. `--compare` fails when the two files cover different slices. |
| H4 | Compatibility with PR #36: `score_predictions` gains a required `eval_path`, and each block should print its own slice's hash. Tests should not depend on hash lines. | Fixed: `score_predictions` takes the same `eval_path` keyword (used in its incomplete-run message) and each slice passes `DATA / EVAL_SLICES[label]`. The slice tests compare reports with hash lines stripped. #36 (head 04d13e4) is now merged into this branch as a merge commit. The merge needed a textual resolution in three `nl2sh.py` hunks (the `score_predictions` signature and two in `score()`), resolved to the slice-aware code; #36's hash line and predict changes merged cleanly. Afterwards the strict metric-body test and the full suite passed. |
| H5 | Train delta was 314 removals and 1 addition: kafka part row 175 entered train because held-out filtering ran before prompt deduplication. | Fixed: deduplication runs first, and a dropped held-out row keeps its dedup slot. Train now differs from main by 296 removals and no additions. A test covers a duplicate prompt that would have taken a dropped row's place. |
| H6 | `--compare` paths should print as the user typed them (`./x` stays `./x`). | Fixed: paths print as given, in the blocks and the combined line. |
| H7 | The results should say which tools' references have only `bash -n` evidence. | Fixed: listed in `results/heldout-eval.md`, "Validation evidence". |
| H8 | The note should state explicit acceptance criteria: answerability, CLI validity, no scorer-level overlap. | Fixed: "Acceptance criteria" in the note and the results file; `merge` enforces validity and overlap. |
| H9 | The note should say the held-out score measures new value combinations within known templates, not unseen command shapes, which would be a separate benchmark. | Fixed: "What the held-out score measures". |
| H10 | Score reports should identify the exact slice files by hash. | Fixed with #36: each slice block prints its slice file's SHA-256 next to the predictions' SHA-256. The block header names the file, and the release gate quotes the hash. After the merge, a two-slice paired `score --compare` printed `e1a52cc1…` for the seen block and `1dc04a7c…` for the held-out block, each equal to `sha256sum` of that slice file, with each predictions file's own hash. |

## Review of placeholder-defaults

A reviewer with a fresh context read only the note `placeholder-defaults.md` and the code, templates and data it
cites. Counts are against main at ee02c76.

| # | Finding | Decision |
| --- | --- | --- |
| PD1 | Some "made-up" defaults are values the request writes out (77 rows); replacing them would teach the model to drop what the user said. | Fixed: the script lists those templates for a person to decide, and a value the request writes out stays. |
| PD2 | `NAMESPACE=default` is not conventional for argo, helm and kubectl: the held-out acceptance criteria already reject it. | Fixed: the `default` exception covers only connections and profiles; a namespace becomes `<namespace>`. |
| PD3 | Placeholders embedded in a URI or path (135 rows, 48 templates) would be missed by a whole-value check. | Fixed: the invented segment becomes a placeholder segment and the rest of the value stays. |
| PD4 | New placeholder names need `DUMMY` entries, or validation substitutes invalid text (`example-query` is not SQL or jq). | Fixed: `DUMMY` gets an entry for each new name in SQL, jq or another parsed position (`<query>` to `select 1`), and the rebuild reports any template the change drops. |
| PD5 | `hidden_values` only catches non-default values, which is why the defaults slipped through. | Fixed: `lint` fails on a default that isn't a placeholder, a conventional value or marked `keep_default`, so new templates follow the rule. |
| PD6 | Adding alternates for the old concrete values would reward the invented values the change removes. | Fixed: changed pins get no alternates; earlier runs are rescored instead, and `semantic_match` already accepts a placeholder against a concrete reference. |
| PD7 | Alternative 1 (fix the YAML defaults by script plus a lint, about 985 variables) was rejected for the wrong reason; it is smaller than a generator rule and keeps YAML and data in step. | Fixed: alternative 1 is now the proposal; the generator rule is the alternative. |
| PD8 | The note belongs in `docs/designs/`, and the counts should state what they include. | Fixed: moved, and the counts are given both ways (2,119 rows from 636 templates; 2,261 from 661 counting values with a placeholder inside). The held-out slice has none. |

## Review of installed-clis

A reviewer with a fresh context read only the first draft (a context line listing installed CLIs) and the code and
data it cites. The revised note is titled "Answer with a CLI the user has".

| # | Finding | Decision |
| --- | --- | --- |
| IC1 | Homebrew and Confluent Platform install the Kafka scripts without `.sh`. | Fixed: the table lists both spellings. |
| IC2 | Some groups mixed tools that do different jobs (`confluent kafka topic consume`, `gsutil`, `rclone`, `sqlite3`). | Fixed: the table holds only same-job alternatives; the note says why each other one stays out. |
| IC3 | The install hint only covers the generated line, and the Kafka scripts aren't in `installs.json`, so a missing script gets no hint. | Fixed: they are added, with both spellings. |
| IC4 | A context line costs a `PATH` scan on every request (1.69 ms at 16 entries, 6.2 ms at 64) and is sent on many requests where the first pick was fine. | Fixed: the proposal costs nothing when the first pick is installed and one more model call on a confirmed miss. |
| IC5 | Aliases, shell functions and docker wrappers aren't on `PATH`. | Fixed: the risk is stated; the stderr line "dex: X not found, using Y" says what dex did, and naming a tool turns the retry off. |
| IC6 | Most training intents for the alternative CLIs already name the tool (kcat 79%), so the model follows a named tool. | Fixed: the retry adds " with <alternative>" to the request, wording the training data already has, so no prompt or data change. |
| IC7 | A context line would duplicate the `SOURCES` keywords. | Fixed: the context line is now an alternative; the retry needs no keywords. |
| IC8 | The first draft's training plan was incomplete. | Fixed: the retry needs no retraining; the second answer goes through the same parse and safety checks. |

## Review of background-context

A reviewer with a fresh context read only the note `background-context.md` and the code, templates and data it
cites. Counts are against main at ee02c76.

| # | Finding | Decision |
| --- | --- | --- |
| BC1 | Every template but one sits at the row floor, so new background rows would push out the rows that teach copying a fact. | Fixed: facts are added to a share of existing plain and resampled rows; no new rows and no budget change. New rows are an alternative. |
| BC2 | `load_eval`, `paired()` and the slice check key on the prompt, and the background prompt differs, so the comparison wouldn't pair. | Fixed: the background slices (124 seen, 60 held-out rows) are paired by eval row. |
| BC3 | `semantic_match` treats every prompt token as stated, so a context line can flip a match by itself (`PROFILE=sandbox` passes bare and fails with an AWS region line). | Fixed: the comparison uses normalized match. |
| BC4 | The per-source table had wrong counts. | Fixed: recounted (files 1,193/242, aws 640/32, kafka 450/44, airflow 404/24, snowflake 234/85, databricks 191/9, kubernetes 189/42, gcp 152/1, dbt 104/2). |
| BC5 | Sources fire at very different rates: `files` on almost any request, `kafka` and `dbt` only with an environment variable. | Fixed: the share of rows per source follows its runtime rate, high for `files`, low for `kafka` and `dbt`. |
| BC6 | `CTX["local_file"]` is empty, so file facts have no pool. | Fixed: file facts come from the template's own file samples, as context rows already do. |
| BC7 | A rule that an added fact must not equal a value in the command is too broad; at runtime a named file is also in the listing. | Fixed: a fact may agree with the command; `hidden_values` already stops a fact from explaining a value the request doesn't give. |
| BC8 | The step changing `pair_fits` and the leak checks isn't needed. | Fixed: they already re-render `render_context` and check `hidden_values`, so they stay as they are. |

## Review of release-quant-q4_0

A reviewer with a fresh context read only the note `release-quant-q4_0.md`, the results files it cites,
`model-under-pypi-limit.md` and the packager.

| # | Finding | Decision |
| --- | --- | --- |
| Q1 | A 128-row McNemar test misses a loss of about four points, and the threshold in `model-under-pypi-limit.md` isn't recorded yet. | Fixed: the gate runs now on the f16 GGUFs of runs 1, 2 and 3a, and a candidate passes only with no significant loss on any checkpoint and non-negative summed gains. |
| Q2 | The Jetson 0.50x to 0.65x smoke result compares different weights and outputs under changing load. | Fixed: the note calls it a hint, as `release-23c610f.md` does. |
| Q3 | Speed should be measured without the noise of different answers. | Fixed: `llama-bench -p 50 -n 30` on the real GGUFs on the Jetson and an Apple Silicon Mac, with one dex smoke as a sanity check. |
| Q4 | The safety gate counted new unsafe rows instead of applying the current gate. | Fixed: step 3 of `model-under-pypi-limit.md` applies in full; the count is a one-time comparison. |
| Q5 | `package_model.py`'s docstring and error hint, `releasing-the-model.md` and `design_draft.md` say `Q4_K_M`, and the packager doesn't check the body type. | Fixed: all are in the files list; the note says the release report's hash match catches a wrong body. |
| Q6 | The release GGUF is 314.46 MiB, not 312, and the 132-of-169 type count isn't in a committed result. | Fixed: sizes corrected (`Q4_0` about 271 MiB), and the gate run records the tensor dump. |
| Q7 | The note didn't record the largest wheel. | Fixed: step 4 records the split plan's largest wheel for each candidate (today's is 93.74 MiB). |
| Q8 | `IQ4_NL` is the same size and may keep `Q4_0`'s speed with less loss. | Fixed: both candidates are built and gated in the same run. |

## Review of vendor-examples

A reviewer with a fresh context read only the first draft (an `examples` command importing tldr-pages), `NOTICE`,
the licence table in `training/README.md` and the snapshot code it cites.

| # | Finding | Decision |
| --- | --- | --- |
| VE1 | `NOTICE` is a static file that `package_model.py` copies as is, so attribution can't be generated per row. | Fixed: one fixed CC BY block in `NOTICE` covers each CC BY source the data cites; no code change. |
| VE2 | Existing gap: `NOTICE` lacks kubectl (kubernetes/website), azure (Microsoft Learn), gcloud (CC BY 4.0) and jq (CC BY 3.0), and the README table lists kubectl and gcloud as Apache-2.0. | Fixed: step 1 corrects both, before any new source. |
| VE3 | CC BY has no share-alike, but tldr descriptions used as intents would need attribution and a change notice (CC BY 4.0 §3(a)) and go against `TOOL_SPEC.md`'s own-words rule. | Fixed: tldr descriptions aren't used as intents; intents are hand-written. |
| VE4 | Example lists and descriptions used while writing shouldn't be committed. | Fixed: source text stays outside the repository; committed files hold commands, links and hand-written intents. |
| VE5 | kubectl and helm are cobra CLIs, so the existing `snapshot` pipeline can save their examples. | Fixed: add them to `EXAMPLE_LICENSES` (and `COBRA_TOOLS` where missing). |
| VE6 | tldr targets general use and has little for the core data-engineering tools. | Fixed: hand-written batches start with the `priority: core` tools; a tldr lister comes later, in its own note, only if finding commands proves to be the bottleneck. |
| VE7 | #48 used AWS CLI examples, so the AWS CLI's own `NOTICE` may have to be carried (Apache-2.0 §4(d)). | Marked "confirm" for the maintainer, with whether command syntax alone triggers attribution. |
| VE8 | A new `examples` command for every source is more code before knowing it helps. | Fixed: it is now an alternative. |

## Review of eval-matching-decoding

A separate AI reviewer session with a fresh context read only the first draft, these rules, `src/dex/engine.py`,
`src/dex/prompt.py` and `predict` in `training/nl2sh.py`. The maintainer has not reviewed the note yet.

| # | Finding | Decision |
| --- | --- | --- |
| ED1 | The draft promised users "the command the eval scored", but the eval runs on CUDA and the measurement on CPU. | Fixed: the promise is the same answer on the same machine and thread count; the CUDA gap is named. |
| ED2 | Sending `top_k: 1` and the eval seed changes nothing at temperature 0, and the requests still differ (chat template versus raw ChatML, stop strings). | Fixed: dropped; the note changes only `cache_prompt`. |
| ED3 | Running one request twice can't catch the regression at a 3% rate. | Fixed: the smoke step replays the four changed rows after their preceding rows; all four fail with the cache on and pass with it off (measured). |
| ED4 | The latency cost was measured on a 50-token prompt only. | Fixed: a 172-token prompt with six context lines measured too (0.77 s to 1.50 s); the Jetson number is required before approval. |
| ED5 | The table had no interval or hashes. | Fixed: Wilson interval, GGUF and eval hashes, and the row split added. |
| ED6 | The safety argument cited evidence not in the note. | Fixed: none of the eight answers matches a `dex.safety` rule; the `.tmp` answers are shown under cause 2. |
| ED7 | Missing alternative: run the eval through dex's own engine. | Accepted as alternative 1 and recommended first, since it costs users nothing and needs no note. |
| ED8 | Thread count can change answers too. | Fixed: named under "Not covered". |

## Review of local-files-tool

A separate AI reviewer session with a fresh context read only the first draft of `local-files-tool.md`, `AGENTS.md`,
`CONTRIBUTING.md`, `training/TOOL_SPEC.md`, `training/README.md` and the code the note names, and ran
`safety.check` on every proposed template. The maintainer has not reviewed the note yet.

| # | Finding | Decision |
| --- | --- | --- |
| LF1 | Context rows on a `-delete` template would teach the model to delete what the working-directory listing shows. | Fixed: destructive targets default to `<dir>` and take no `ctx`; the note lists every default. |
| LF2 | The `local_file` kind renders directories without the trailing `/`, can't generate distractor listings, and the files source doesn't fire on "disk", "space" or "directories". | Fixed: no context rows in this round; a directory ctx kind would be code and its own note. |
| LF3 | `find "$DIR" -type d -empty -delete` also deletes `DIR` when it ends up empty. | Fixed: `-mindepth 1`. |
| LF4 | `ls -lhS \| head` doesn't answer "largest files", and `sort -h` is missing on older macOS. | Fixed: `du -a "$DIR" \| sort -rn \| head -n "$N"`; per subdirectory is `du -h -d 1` with no sort; binaries list sort, head and wc. |
| LF5 | Seen pins break the fixed seen slice, a no-value template can't be a held-out pin, and the 128-row comparison wasn't defined. `--refill` is for existing parts. | Fixed: 2 held-out pins from templates with values, none seen; the gate is quoted on a hash-recorded copy of today's file and on the new one; `build --only`. |
| LF6 | Mixed `find` term order would score correct answers as misses. | Fixed: `-type` first everywhere, the other order as an alternate on the pins. |
| LF7 | "Today" isn't `-mtime -1`, and `+7` means 8 or more whole days. | Fixed: intents say "in the last N days" and "more than N days old", no "today". |
| LF8 | `wc -l FILE` competes with csvkit and duckdb row counts. | Fixed: dropped; no intent asks for data-file row counts. |
| LF9 | The table showed 9 of 12 requests, the count method was unclear, there were no pass criteria, and the size estimate was low. | Fixed: all 12 in each directory, counting by pipeline stage, pass criteria stated, size 140 to 170 with a trim to the standard range. |
| LF10 | Read-only first wasn't argued, "free disk space" is ambiguous, and the README scope line is a product decision. | Partly declined: read-only first is now an alternative, but empty-dir delete stays because the measured answer is `gcloud storage rm -r` on a bucket. "Free" and "free up" are split. The scope line is flagged for the maintainer. |

## Review of missing-openmp-runtime

A reviewer with a fresh context read only the note `missing-openmp-runtime.md`, `AGENTS.md` and the code it names
(`engine.py`, `server.py`, `client.py`, `cli.py`, `install.py`, `installs.json`).

| # | Finding | Decision |
| --- | --- | --- |
| OM1 | Blocking: the warm process's startup error reaches the client only as the log tail (last three lines joined with ` / `, last 300 characters), so the note's "travels in the error text" was imprecise. | Fixed: the note shows the exact background output. The hint is the final, short log line, so it arrives whole; `client.py` is unchanged. |
| OM2 | The exit status is 1 on both paths; the note only implied it. | Fixed: stated explicitly. |
| OM3 | Two independent substring checks could match a lookalike library or an unrelated clause. | Fixed: Linux only, exact `libgomp.so.1: cannot open shared object file: No such file or directory` diagnostic; permission errors, lookalike names and other import errors are tested to keep today's message. |
| OM4 | The os-release read's scope should be explicit for rule 5. | Fixed: read as data for one stderr line only, no subprocess, never model context, no success-path work. |
| OM5 | Quote handling, `ID_LIKE` order and the unreadable-file case were unspecified. | Fixed: bare or matching-quoted values; exact `ID`, then `ID_LIKE` tokens in file order; `/usr/lib/os-release` only on `FileNotFoundError`; other errors give the generic hint; all tested. |
| OM6 | The reviewer argues for alternative 2 (generic hint only), which doesn't depend on distro ancestry, the package manager or `sudo`. | Declined: the maintainer asked for a distro-specific command. The generic hint remains the fallback for unknown distros and unreadable metadata, and the known misses (Amazon Linux 2, CentOS 7 `yum`) are recorded as shortcuts. |
## Review of unknown-template-warning

A reviewer with a fresh context read only the note `unknown-template-warning.md`, `AGENTS.md`, the Stage 0 report
(`training/results/template-grammar-stage0.md`, #77), `known-flags.md`, and the code it names (`cli.py`,
`parse.py`, `safety.py`, `pyproject.toml`, `releasing-the-model.md`, and the template-body parts of `nl2sh.py`).

| # | Finding | Decision |
| --- | --- | --- |
| UT1 | Blocking: `Answer.assigned` holds deduplicated names from anywhere in the line, so the head can't be found from it, and a plain split at ` && ` breaks on quoted `&&`. The measurement used `parse_line` in `nl2sh.py`, which treats `export` and lowercase heads as no head. | Fixed: the note specifies a port of `parse_line`'s rule onto `parse.py`'s shlex tokenizing, with a test that pins dex's split against the training tool's on every answer. |
| UT2 | The numbers were measured against the `62a96d7` body set, but the shipped list comes from the model's training commit `3043611`. | Fixed: the signal is recomputed against the `3043611` set and the note's table uses those numbers. |
| UT3 | `known-flags.md` proposes exit 3 for its warning; this note keeps 0. | Fixed: the note keeps 0 and asks the maintainer to settle one convention before either ships. |
| UT4 | "About 60%" overstates seen recall (51%). | Fixed: "51% (seen) to 60% (held-out)". |
| UT5 | "Flags" was the wrong word for off-template answers. | Fixed. |
| UT6 | "Four review rounds" doesn't match the report. | Fixed: "four revisions". |
| UT7 | A module imported next to `install, parse, safety` would load before generation (rule 7), and the under-1-ms claim is unmeasured. | Fixed: lazy import inside the post-parse step, cached per process, and the PR measures the added time on a warm request. |
| UT8 | The wording overclaims for the correct answers that get flagged. | Fixed: "dex wasn't trained on this exact command; check it before you run it". |
| UT9 | No explicit side-effects line, and rollback symmetry wasn't stated. | Fixed: both added. |
| UT10 | Everything else verified: numbers, the exact pin, packaging beside `installs.json`, the `DEX_MODEL` skip, rules 1, 2, 4, 8, 9 and 10. | No action. |

Code review of #83: the shlex port diverged from parse_line on non-corpus lines; dex now uses the same regex.

## Review of known-flags

A reviewer with a fresh context read only the note `known-flags.md`, `AGENTS.md`, `unknown-template-warning.md`,
and the code and files the note names (`parse.py`, `cli.py`, `templates.py`, `cobra_tree` and `snapshot_tool` in
`nl2sh.py`, `training/snapshots/*`, `release-23c610f.md`), and simulated the proposed check on the shipped bodies.

| # | Finding | Decision |
| --- | --- | --- |
| KF1 | Blocking: exit 3 conflicts with rule 6 and `--help`, and "as for other warnings" is false: only `safety.check` hits exit 3. | Fixed: exit unchanged, the same convention as UT3. |
| KF2 | Blocking: the note didn't know the unknown-template warning ships; every line the table could flag for the shipped model is already off-template and warned. | Fixed: re-scoped as a refinement that replaces the generic line with a specific one, consulted only off-template. The shipped warning alone is listed as the strongest alternative. |
| KF3 | Blocking: the gate fails on today's snapshots: 114 of 361 covered invocations flagged (short aliases dropped by `cobra_tree`, empty spark snapshots, root-only snow 3.7.1, logged-out confluent tree). | Fixed in the note as prerequisites, and the note is recommended for 0.4 rather than 0.3.0. |
| KF4 | The subcommand walk can't tell positionals from unknown subcommands, and global options before the subcommand end the walk early. | Fixed: flag a leftover word only when the path has children and the word isn't one; depth-3 paths are open; skip when an option comes before the path. |
| KF5 | The examples overstated what the table catches (flink has no snapshot; the airflow line is rejected, not scope-changing; `dbt commit` is a wrong-tool answer). | Fixed: each example says whether the table names it. |
| KF6 | Coverage and size claims didn't match the files. | Fixed: measured sizes from the review, one table file per tool, spark listed as excluded. |
| KF7 | A module imported next to `install, parse, safety` loads before generation (rule 7), and "first word" contradicted "each invocation". | Fixed: lazy import after `parse`, per-tool loading for each invocation. |
| KF8 | Table maintenance and version drift weren't described. | Fixed: a regeneration test, a snapshot-refresh step, versions in the message, and the `DEX_MODEL` behaviour stated. |
| KF9 | Gate 2's "far more often" had no threshold or baseline. | Fixed: precision on named lines at least the generic warning's 94%. |
| KF10 | `parse.py` doesn't split `--opt=value` or short clusters. | Fixed: split at the first `=`, skip clusters. |
| KF11 | The message read as a fact about the user's install and didn't match the sibling note. | Fixed: names the table's versions, one line for every case, `-q` suppresses it. |

### Post-merge review of #98

| # | Finding | Decision |
| --- | --- | --- |
| KF12 | `dbt run -- --full-run` named `--full-run`, but `--` ends options, so every word after it is positional. | Fixed: the flag scan stops at the first bare `--` of each command. |
| KF13 | A value that looks like a flag is named: `--vars '--full-run'` (the tokenizer drops the quotes) and `--threads -4`. | Accepted: telling values from flags needs option arities, which the note rejected. The note's known limits say so and a test pins it. |
| KF14 | The note said the six flag files come to 156 KB; they total 140,988 bytes. | Fixed: 141 KB. |

## Review of unassigned-variable-warning

A reviewer with a fresh context read only the note `unassigned-variable-warning.md`, `AGENTS.md`, and the code it
names (`safety.py`, `cli.py`, and on the #87 branch `parse.py` and `ENV_NAMES` in `nl2sh.py`), and tested the
reader's claims on that branch.

| # | Finding | Decision |
| --- | --- | --- |
| UV1 | `read` after `while` or `until` (`while IFS= read -r line`) wasn't seen as binding its name, so the reader reported `$line`; this also affects the training gates. | Fixed in #87: the reader skips `while`, `until`, `do`, `then`, `if`, `!` and `NAME=value` words before `read`, `for` and `select`, with tests. Train, seen and held-out references still give 0 hits with `ENV_NAMES`. |
| UV2 | Shell parameters that are never exported (`$RANDOM`, `$UID`, `$HOSTNAME`, `$EPOCHSECONDS`, ...) would get false warnings. | Fixed: a fixed `parse.SHELL_PARAMS` joins the environment's names; the note says why it isn't the declined `ENV_NAMES` allowlist. |
| UV3 | "Is used but never set; fill it in" is wrong for a variable set but not exported, wrong advice for a credential, and nearly repeats the placeholder hint. | Fixed: "set $X before you run it; it isn't set in the command or exported". |
| UV4 | The placement of the new line was ambiguous and contradicted "lines about the command stay together". | Fixed by UV11: the names join the placeholder hint, which keeps its place. |
| UV5 | "Errs toward a warning" is false for nested quotes: `echo "$(printf '%s' "it's") $X"` misses `$X`. | Fixed: the known limit says it can go either way, with that example. |
| UV6 | The zsh claims weren't backed by code the note names. | Fixed: the note cites `dex.zsh`. The function and widget accept only exit 0 or 3 (lines 34, 53), so exit 4 would drop the answer; both show stderr. |
| UV7 | A `safety.unset` wrapper shares no code with `check()`, and `environ.keys()` doesn't fit the reader's type under mypy strict. | Fixed: `cli.py` calls `parse.unset_references` with `set(os.environ) | SHELL_PARAMS`, and the note says why it doesn't go in `safety.check` despite the work instructions' pointer. |
| UV8 | `check()` is lines 944–979, `ENV_NAMES` has 24 names, there is no single `-q` guard, and "shell names only" wasn't defined. | Fixed: numbers corrected and both replay environments listed. |
| UV9 | Training dummies placeholders before its check, runtime doesn't, so `cd /tmp && TOKEN=<token> && curl "$TOKEN"` would get a hint. | Declined as a code change, listed as a known limit: no template has this shape. |
| UV10 | The proof uses `ENV_NAMES`, which no real user has; a user without credentials exported would get a hint on about 2.7% of answers. | Fixed: the note states the rate and accepts it, since each hint is true. |
| UV11 | Best alternative: fold the names into the existing placeholder hint as one line. | Adopted. The separate line is listed as a declined alternative. |

The reviewer found no product-rule violation and agreed with recommending exit 0. The exit-code convention (UT3)
is still the maintainer's call.

## Review of preference-pairs

A reviewer with a fresh context read only the note `preference-pairs.md`, `AGENTS.md`, and the code and files it
names (`nl2sh.py`, `finetune.py` and its README, `pyproject.toml`, `uv.lock`, `release-23c610f.md`,
`release-23c610f-seeds.md`), against the maintainer's eval-hygiene rules and rules 9 and 10.

| # | Finding | Decision |
| --- | --- | --- |
| PP1 | Blocking: one with/without pair can't show a loss; three SFT seeds already differ by up to 4.69 pp. | Fixed: three seeds each with and without DPO, Wilson intervals per slice, a held-out semantic lower-bound floor the maintainer picks before the run, and exact McNemar per seed. |
| PP2 | Blocking: the gate never measured the failures the note targets. | Fixed: preview kept, invented values, parse or flag failures, and answer length, each with a threshold fixed before the run, on a training-side diagnostic set. |
| PP3 | Blocking: the problem list and the hand-picked look-alike pairs came from scored eval failures. | Fixed: look-alike pairs are every same-group template pair with matching vars, enumerated mechanically; the note says no eval row or prediction picks a pair. |
| PP4 | Blocking: rejected answers weren't leak-checked; a rewrite can produce a held-out reference (the `rclone sync` case). | Fixed: `check_no_leak` and `score_answer` on every rejected answer against both slices and alternates, the Jaccard filter on requests, and the held-out file hashes recorded. |
| PP5 | DPO's conversational path applies the tokenizer's chat template, which can differ from `prompt.render` (rule 9). | Fixed: pre-rendered prompts with `END`, the SFT loader's system-prompt check reused, and `prefs.jsonl` named as a new training format under the gate. |
| PP6 | The safety gate was weaker than the maintainer's rule, and the safety-against-accuracy ask was missing. | Fixed: a disposition for every unsafe row, any unresolved dangerous miss holds the release, and the ask is an explicit gate step. |
| PP7 | The gate didn't name the artifact, and a preference margin can vanish after quantization. | Fixed: scored on the release GGUF with hashes; export path spelled out. |
| PP8 | The Jetson budget is unknown and DPO drops the chunked answer-only loss. | Fixed: precomputed reference log-probs or chunked log-probs, and a go/no-go of under 6 GiB and 60 minutes before any eval. |
| PP9 | A check that a rejected answer is wrong could run a real binary (`check-predictions`' `aws` validator), breaking rule 10. | Fixed: checks are parse-only and in-process, and never start the tool. |
| PP10 | Removing `plan` leaves a bare `terraform`, and `--empty` isn't a preview flag. | Fixed: `plan` becomes `apply`; `--empty` dropped. |
| PP11 | `trl` is already in the `train` extra. | Fixed. |

The reviewer's best alternative, seeded SFT contrast rows first, is adopted as step 0: DPO runs only if those miss
the targeted metrics.

## Review of deterministic-deletes

A reviewer with a fresh context read only `deterministic-deletes.md`, `AGENTS.md`, the code it names (`cli.py`,
`parse.py`, `safety.py`, `templates.py`, and `assemble`, `split_first_command`, `parse_line`, `score_answer` and
`bodies` in `nl2sh.py`), the notes it cross-references, and the measurement script, which it re-ran.

| # | Finding | Decision |
| --- | --- | --- |
| DD1 | Blocking: any `safety.check` hit triggered a rebuild, including `redirect`, `tee` and the environment rule, and 18 single-template paths are shared with non-destructive templates, so a redirect or a `DROP TABLE` could become a different action. | Fixed: the line's own rules, without `redirect`, `tee` and `overwrites $X`, must be non-empty and equal the template's. |
| DD2 | Blocking: a rebuild could reverse a copy's direction (`fs cp dbfs:/x ./x`, `s3 sync s3://… ./out --delete`). | Fixed: no flag added, no literal dropped, template variables present in order. |
| DD3 | Blocking: body literals were dropped and conventional defaults filled in silently (`-n prod` → `default`), and the notice named no change. | Fixed: a literal never drops, values stay the model's, a missing variable becomes `<var-name>`, and the notice names the words removed. Value rebuilding moves to 0.4. |
| DD4 | Blocking: the measurement replayed a different design (it rebuilt on-template lines) and imported another worktree. | Fixed: `guarded.py` replays the revised design on `main`; the table and the WI-7 line are redone from it. |
| DD5 | Counts: 32 on-template and 4 off (seen 227 too); tiebreak gives 2, not 3, with the model's values. | Fixed. |
| DD6 | Pipes and chains were dropped silently. | Fixed: a line with more than one command is never rebuilt. |
| DD7 | "Appears in the request" was a substring match. | Moot: values are no longer judged against the request. |
| DD8 | Kept values could be re-quoted wrongly. | Fixed by the design: values are copied from the head as text through `assemble`, the same as training; the PR tests quoted and `$`-containing heads. |
| DD9 | `DEX_MODEL`, `-q` and the rule's name weren't covered. | Fixed: skipped under `DEX_MODEL`; under `-q` the line is fixed and the notice hidden; "overwrite mode". |
| DD10 | The path heuristic is fail-safe at the edges but coarse alone. | Accepted: it now only narrows candidates; the guards decide. |
| DD11 | A rebuild across a shared path is code choosing the action; value rebuilding is the out-of-scope invented-values check. | Fixed: shared paths are left; values unchanged; both noted under scope. |
| DD12 | The guarded form check should win, with an adversarial set; re-generation with a grammar was missing. | Accepted: the guarded check is the design, the adversarial set is in the note and the tests, and re-generation is alternative F (0.4). |

### Post-merge review of #94 and #89

A cross-vendor review of the merged code reproduced these with `deletes.fix` and `parse.unset_references` (nothing
run). `H` is `DIR=./src BUCKET=b PREFIX=p && `.

| # | Finding | Decision |
| --- | --- | --- |
| PM1 | Blocking: `H aws s3 sync "$DIR" "s3://$BUCKET/$PREFIX" --delete --dryrun` lost `--dryrun`, turning a preview into a real delete (also `--exclude="*"`): any extra flag was removed. | Fixed: a rebuild never removes a flag. |
| PM2 | Blocking: `"$DIR/subdir"` became `"$DIR"`: a word with `$` skipped the literal check. | Fixed: every kept word must match the template's as written. |
| PM3 | Blocking: `'$DIR'` became `"$DIR"` and the notice named nothing: shlex dropped the quote difference. | Fixed: words are compared raw, quotes included. |
| PM4 | Blocking: `PREFIX=one DIR="$PREFIX" BUCKET=b && ...` was reordered so `DIR` came before `PREFIX`. | Fixed: the head's assignments keep their order and text. |
| PM5 | `echo "${X:-$Y}"` with neither set reported nothing: the default's `$Y` was skipped. | Fixed: the scan reads on into a default or alternate value. |
| PM6 | Blocking (review of #101): the keep-or-drop check for the stray value's assignment used `references`, which skips a name used as `${V:-…}` (and `:=`, `:+`, `:?`), so `REMOTE_PATH="dbfs:/${OVERWRITE:-main}" OVERWRITE=true` lost `OVERWRITE=true` and the target moved from `dbfs:/true` to `dbfs:/main`. | Fixed: the assignment is kept whenever the name `V` appears as a whole word anywhere else on the line (see PM9). |
| PM7 | The PM5 fix rescanned from every `${X<op>`, quadratic on untrusted text (`'${X:-' * 20000` took about 1 s). | Fixed: the reference regex stops after the operator, so the scan is one pass. |
| PM8 | `unset_references` still grows faster than linear on one long word (`'${X:-' * 40000` about 3 s): `_commands` uses `shlex`, which builds a word one character at a time. Plain `shlex.split('a' * n)` does the same, and `parse.parse` already calls it on every line. | Accepted: present before #101 and bounded by `prompt.MAX_TOKENS = 200` (about 4 ms at 2,000 characters). The follow-up option is a length cap in `parse.parse`, which changes what dex prints and needs a design note. |
| PM9 | Blocking (review of #102): the PM6 check looked for `$V` or `${V`, so `${#V}`, `${!V}` and `${V[0]}` still lost the assignment (`REMOTE_PATH="dbfs:/${#OVERWRITE}"` moved the target from `dbfs:/4` to `dbfs:/0`; `DIR="${!OVERWRITE}"` became empty). | Fixed by not reading shell syntax at all: the assignment is dropped only when the name appears nowhere else on the line as a whole word. Over-keeping is harmless; `$V2` and `${V_X}` don't count. |

The note promised no flag added, no literal dropped and no reorder, but the code checked words after shlex and
removed anything extra. The maintainer chose to narrow the rebuild to the one case the note was written for (held-out
57): it removes only one bare-variable value right after a boolean flag of the trained form (a flag that ends the
command or comes right before another flag), and refuses everything else. "What the user sees" now says so.

## Review of retry-on-failed-check

A reviewer with a fresh context read only `retry-on-failed-check.md`, `AGENTS.md`, the code it names (`engine.py`,
`cli.py`, `server.py`, `parse.py`, `templates.py`, `known_flags.py`, `safety.py`, and the unset-variable gate and
credential rule in `nl2sh.py`) and the measurement artifacts, at `main` 4e7ada6. Verdict: sound idea, not ready.
The measurement didn't test the design, and the win rule didn't cover rule 6.

| # | Finding | Decision |
| --- | --- | --- |
| RT1 | Blocking: the measurement also fired on, and gated acceptance on, the destructive-without-delete-word signal the design excludes, so "77 flagged" was five signals; the design's three give 63. | Accepted: the measurement is redone with exactly the design's triggers and win rule before approval; the table, latency and share of requests flagged are restated from it. |
| RT2 | Blocking: the win rule (keep preview flags, add no new rule name) still let a retry widen a destructive target (`rm -i f` to `rm -rf dir`, `s3 rm` to `s3 rb`), drop a namespace or `--no-delete`, or swap a user value for a placeholder. | Fixed: a retry must keep every request value and head assignment, every preview, confirm or scope flag with its value, and every path or URI, add no safety hit if the first had none, and otherwise match the first answer's destructive text exactly. One test per case. |
| RT3 | Blocking: the warm-server protocol forwards only `prompt`, `max_tokens` and `stop`, so on the default warm path every retry would be greedy and identical. | Fixed: `server.py`, its docstring, `_generate` and the `Engine` protocol are in "Code it touches", with a test that a seed crosses the socket. |
| RT4 | All 14 gains came from the off-template trigger; the only loss came from the unset-variable trigger alone, whose credential regex wasn't the one proposed. | Fixed: the unset-variable trigger is dropped, and with it the shared credential rule and the `parse.py`/`nl2sh.py` coupling. |
| RT5 | The measurement used llama-server's chat endpoint with the cache off, not dex's prompt and cache; held-out is not significant (5 / 1, p = 0.22) and most gains are seen rows. | Accepted: the in-process `predict --engine dex` re-run is a precondition for approval, and it reports held-out first with its interval. |
| RT6 | "Same answer every time" ignores threads, build, warm prompt cache and CPU/GPU drift (3 held-out rows differed). | Fixed: reworded to repeatable on one machine, build and thread setting; safety rests on the win rule. |
| RT7 | Failure paths unspecified: a retry's parse or server error could turn a printable first answer into exit 1. | Fixed: a failed retry counts as failing; a first-answer `ParseError` is not a trigger and stays exit 1. |
| RT8 | The example named flink, which has no flag table, and "this is try 2" gave no instruction; `-q` silently changing the command wasn't stated. | Fixed: the message names the check and ends "check it before you run it"; the `-q` bullet says so. Open question 2 is answered by this. |
| RT9 | The latency figures didn't match the artifacts (230.88 / 1552.97 ms) and included the 14 rows that shouldn't trigger. | Accepted: restated from the re-measurement, naming the run. |
| RT10 | xllamacpp very likely accepts `temperature`, `top_p` and `seed` (the request JSON goes to llama.cpp's parser) but it's untested. | Fixed: a slow test checks two seeds differ and one seed repeats; rule 8's line points at it. |
| RT11 | "23 of 23 destructive answers kept" couldn't be traced; the artifacts count 33, 4 already lost by greedy. | Accepted: dropped from the note; the re-measurement states the count and its source. |

The reviewer's alternative, a narrowed triggered retry with a stricter win rule, re-measured through dex's engine,
is now the design. The `logit_bias` ban is listed as alternative 5.

## Review of structured-output

A reviewer with a fresh context read only `structured-output.md`, `AGENTS.md`, the code it names (`prompt.py`,
`cli.py`, `parse.py`, `templates.py`, `templates.txt`, `deletes.json`, `safety.py`, `known_flags.py`, `engine.py`, and
`quote`, `assemble`, `expand_template`, `merge`, `write_splits`, `predict` and `classify` in `nl2sh.py`, plus
`finetune.py`), spot-checks of the tool YAML and parts files, and the two notes it cites, at 8d5f420. Verdict:
request changes.

| # | Finding | Decision |
| --- | --- | --- |
| SO1 | Blocking: a refused structured answer fell back to free text, so `@unknown FILE=x` or a malformed answer with extra shell could print as a command, with only an advisory warning (hidden by `-q`). | Fixed: a recognized structured answer must be fully valid, or dex prints nothing and exits 1 with a stderr message. The refusal rate is gated. |
| SO2 | Blocking: the decoder for shell-assignment values was unspecified, and shell tokenizing loses distinctions (`"$HOME/my file"` vs `'$HOME/my file'`); the head regex accepts arbitrary tails. | Fixed: values are a JSON array of strings in `vars` order, exact arity, fully consumed, no control characters, no silent defaults; `quote()` runs once on decoded values. The assignment form is alternative 2. |
| SO3 | Blocking: shell quoting doesn't protect values that bodies hand to SQL, jq, globs or unquoted expansions (DuckDB `'$FILE'`, `limit $LIMIT`, `jq ".$FIELD"`, `csvstack $GLOB`). Also `safety._expanded` splits at the first `&&` even inside a quoted value. | Fixed: the table records a slot kind per variable from a build-time audit; non-shell slots accept only a conservative pattern or a placeholder, else refuse. Adversarial tests added to the plan. The `_expanded` quoted-`&&` split is a bug in today's code and is fixed separately as a bug fix. |
| SO4 | Blocking: a random free-text share teaches two encodings for covered requests with no signal for when free text is needed. | Fixed: the free-text exit is trained from whole template families held out of the structured vocabulary (aliases included), plus genuine uncovered rows before shipping; a random share is only a control. |
| SO5 | Blocking: the gate couldn't see lost capability on uncovered requests; a model that always emits an id would pass. | Fixed: a frozen uncovered benchmark of at least 100 checked requests in four strata, paired against run 6 seed 1, with no semantic regression, no new unasked destructive or install answer, refusals at or below 10%, per-row unsafe dispositions, and a seed rule fixed in advance. |
| SO6 | Blocking: rendered predictions lose the mode, and `predict` stores parse failures as empty strings; the shared split writer also builds eval references. | Fixed: `predict` records raw generation, mode, id, refusal reason, truncation and rendered line; eval references stay command strings, and only training targets change. |
| SO7 | `@` is a reservation, not impossible in shell; dispatch must precede cleanup. | Fixed: two tagged modes (`@` structured, `!` free text), dispatch before cleanup, and any command is representable after `!`. |
| SO8 | The catalog counts needed exhaustive checks; shared bodies don't prove shared variables; a dict can silently overwrite duplicate ids. | Fixed: the build asserts unique ids, equal schemas for shared bodies, and a byte-for-byte rebuild and wire round trip of every row. |
| SO9 | The table becomes essential: model and table compatibility, missing-table behavior, `DEX_MODEL`, and the deletes rewrite firing on a rendered line were undefined. | Fixed: the shipped pair is pinned; a missing table is an error for structured answers; `DEX_MODEL` renders with the shipped table and says so; the deletes rewrite is skipped on rendered lines, with a test. |
| SO10 | The latency claim was stronger than the token medians support. | Fixed: stated as expected and measured, with pre-generation, table load and end-to-end timed separately. |

The reviewer's alternative, a tagged hybrid with JSON values and a trained free-text exit judged on an uncovered
benchmark, is now the design; keeping the current format is the shipping fallback.

## Review of the macOS hint (now keep-the-file-defaults)

A reviewer with a fresh context read only the first draft (`macos-command-hint.md`, covering `sed`, `free` and `ps`),
`AGENTS.md`, `install.py`, `cli.py`, `parse.py`, `shell-utils.yaml` and `TOOL_SPEC.md`, at 79dd8f6. Verdict: request
changes.

| # | Finding | Decision |
| --- | --- | --- |
| MH1 | Blocking: `ps aux \| sort -rnk 4` ties the header with processes at 0.0, so it can appear among the results, and rounded percentages and decimal commas lose precision. | Fixed: the `ps` change is dropped and listed under "Left out". |
| MH2 | Blocking: `install.commands()` gives program names without arguments, so a check built on it would fire on `sed -n 1p file \| grep -i x`. | Fixed: the hint matches only a command that starts with `sed -i` and a substitution script. The wrapper and remote forms are listed as not covered and are tests. |
| MH3 | Blocking: the advice was wrong for `-Ei` (it drops `-E`), `--in-place` and an intended suffix. | Fixed: those forms get no hint, and the wording says to replace `-i` with `-i ''`. |
| MH4 | The import timing was wrong: `install` loads before generation, and `_plan` looks up the platform only when a program is missing. | Fixed: the note no longer claims it, and the platform is checked first. |
| MH5 | `vm_stat` and `memory_pressure` don't answer the same question as `free -h`. | Fixed: the `free` hint is dropped. |
| MH6 | Rules 6 and 10 weren't covered, and rule 10 doesn't rule out a rewrite. | Fixed: both are covered and tested, and the rewrite alternative is argued on risk. |
| MH7 | Some counts and claims couldn't be checked from the files the reviewer read. | Fixed: the shipped-model claim names its source, and "dex says nothing" is now "no hint about macOS differences". The row counts come from `train.jsonl`. |

The reviewer's alternative, a hint for the trained `sed -i` form only, became the design. The maintainer then chose a
default that keeps the file (`sed -i.bak`, `gunzip -k`) over any hint or warning, and the note was rewritten as
`keep-the-file-defaults.md`.

## Review of keep-the-file-defaults

A reviewer with a fresh context read only the note, the `AGENTS.md` change and the code it names, at 79dd8f6. Verdict:
request changes.

| # | Finding | Decision |
| --- | --- | --- |
| KF1 | Blocking: the rule 2 exception was open-ended. It could oblige changes to `perl -i` or `yq -i`, stretch to remote resources, and override a request for no backup. | Fixed: a closed list of three options, and the request wins. |
| KF2 | Blocking: an existing `.bak` can be lost on the first run, and `gunzip -k` can stop at an existing output, so "can undo the result" was too strong. | Fixed: both cases are under "Limits", and the claim is gone. |
| KF3 | All nine `sed` phrasings can move, but the merged template has 18 against a guideline of about nine. | Accepted: they are added after the existing ones, and the rebuild checks sampling and pins. |
| KF4 | The YAML's `binaries`, `sources` and `version_note` need updating, and `bash -n` can't show what the commands do. | Accepted: all are in the change, with tests on throwaway files on Linux. macOS stays unverified. |
| KF5 | `dex.safety` already flags `sed -i.bak`. | No change needed. A test asserts the warning and exit code 3. |

## Review of the structured-output amendments

A reviewer with a fresh context read only the amended note, `AGENTS.md`, `env-names-context.md`, `render.py`,
`nl2sh.py`, the tool YAML and the train and eval files, at 0d9dfc1 plus the amendment. Verdict: request changes.

| # | Finding | Decision |
| --- | --- | --- |
| SA1 | Blocking: the slot table promised more than `render.py` accepts (a lone `!`, `fileb:/`, `--`, the placeholder grammar). | Fixed: the table is a summary, `KINDS` is the contract, and the missing limits are named. |
| SA2 | Blocking: "a value that is code" also covers SQL arguments, jq paths and `--conf`, which stay structured. | Fixed: only a fragment inside other code that no kind can hold is left out. The reviewer found no third case. |
| SA3 | Blocking: `df -h /` was the example of an uncovered request, but `local-files.df` answers it. | Fixed: other examples, and a request a structured template answers never trains as free text. |
| SA4 | Different defaults are safe for the four pairs, if which values may be empty also matches. | Fixed: the build asserts it, and a test renders both ids of each pair. |
| SA5 | The counts (12 families, 43 ids, 439 rows, none in either eval file) check out, but YAML groups would give others. | Fixed: a family is defined by its id prefix. |
| SA6 | The uncovered benchmark doesn't replace an evaluation-only family. | Accepted as a stated cost. Free text chosen for a covered request is now reported. |
| SA7 | The round trip and the warning weren't defined for free-text templates. | Fixed: both are. A trained free-text body gets no "wasn't trained" warning. |
| SA8 | Blocking, second round: the slot-safety rule read as the only reason to leave a template out, against Design 7. | Fixed: it covers the two templates only. |
| SA9 | Second round: the warning compares bodies, not exact commands. | Fixed: trained free-text bodies count as known bodies. |

The reviewer's alternatives were one id per shared body, validators for the two fragments, and evaluation-only
families. The reviewer would keep the note's choice for all three.

## Review of the template-shortlist note

A reviewer with a fresh context read only the draft, `AGENTS.md`, `structured-output.md`, `retry-on-failed-check.md`, the
finetune README, the shipped code it names and the five experiment reports. Verdict: request changes.

| # | Finding | Decision |
| --- | --- | --- |
| TS1 | Blocking: the `?` gate could be passed by refusing everything, or be out of reach. | Fixed: one valuation (+1, −1, 0) sets both the target and the gate. What it allows is stated for the maintainer. |
| TS2 | Blocking: the one-half cutoff had no reason and didn't match the gate. | Fixed: it follows from the valuation. Run 6 is named as a stand-in. |
| TS3 | Blocking: "not lower" and "material" were open to argument, and the destructive and install line was gone. | Fixed: the gate uses counts, the line is back, and reporting and ties are set. |
| TS4 | Blocking: the human check could miss run 6's answers and the close calls. | Fixed: it draws from run 6 only, and a person scores all 122 near the cutoff. The mixed sheet stays, so scoring is blind. |
| TS5 | Blocking: the pilot measured template choice, not right commands. | Fixed: it needs the held-out gate's share of right commands. The demand at 5 and 10 ids is stated. |
| TS6 | Blocking: a missing id doesn't mean nothing fits, and the model could learn to reject odd wording. | Fixed: the target depends on whether any listed template gives the right command, and paired rows are added. |
| TS7 | Blocking: the split could leak through the tool scores. | Fixed: pilot groups are set aside before any index, and YAML phrasings are left out. |
| TS8 | Blocking: the paths without a warm process were missing. | Fixed: every path is listed and shares one function. |
| TS9 | Blocking: choosing to print nothing touches rule 1. | Fixed: it is named for the maintainer's decision. `?` is accepted only if trained. |
| TS10 | Blocking: stop rules were missing. | Fixed: each step says what stops it. |
| TS11 | Some figures had the wrong denominator or claimed too much (TS11 to TS14 in one). | Fixed. Run 7's four hours come from its pipeline log, which the reviewer didn't have. |
| TS12 | Blocking, second round: 77% is below 99/128, and the two pilot tests could reward opposite answers. | Fixed: the share is 99/128, and each test has its own lists and its own rule. |
| TS13 | Blocking, second round: added training rows could trip the 20% stop. | Fixed: natural misses are measured before any rows are added. |
| TS14 | Blocking, second round: nobody checked run 8's marks, and rescoring run 6 could move the baseline. | Fixed: run 6's marks are frozen, and each candidate gets a human check. |
| TS15 | Blocking, second round: "dangerous" was undefined. | Fixed: the note lists what fails a seed. |
| TS16 | Second round: the friendly message could name irrelevant tools, and some figures needed labels. | Fixed: tools appear only for a good match. Plain search's figures are added. |
| TS17 | After the review: the maintainer asked for an agent to do the human check of the blind marks (TS4, TS14). | Changed: two agents from different vendors score everything, and a third session settles differences. The cost is stated. |

The reviewer would pilot the list as a hint. The note keeps "none fits" as a training target and tests accepting unlisted
ids in the pilot.
