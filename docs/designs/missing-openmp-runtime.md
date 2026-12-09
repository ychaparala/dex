# Missing OpenMP runtime

## What the user sees

On Linux, xllamacpp's native extension links against `libgomp.so.1`. On a slim system or container image without it,
`import xllamacpp` fails with the loader error
`libgomp.so.1: cannot open shared object file: No such file or directory`, and dex today reports
`the inference library isn't installed (...)`, which sends the user to reinstall the wrong thing.

With this change, that one error prints a distro-specific hint on stderr and keeps the exit status dex uses for a
model load failure today. For a non-root Debian user:

```text
dex: missing system library libgomp.so.1. Run 'sudo apt-get install libgomp1' where dex runs, then retry.
```

The command comes from a fixed table, never from the model:

| Match (`ID` first, then each `ID_LIKE` word in order) | Command |
| --- | --- |
| `debian`, `ubuntu` | `apt-get install libgomp1` |
| `fedora`, `rhel` | `dnf install libgomp` |
| `arch` | `pacman -S libgomp` |

`sudo ` is prefixed when the effective uid isn't 0 (`os.geteuid()`), and left off for root, the usual case in Docker.
For any other distribution, or when neither `/etc/os-release` nor `/usr/lib/os-release` can be read, the hint is:

```text
dex: missing system library libgomp.so.1. Install the package that provides libgomp.so.1 where dex runs, then retry.
```

"Where dex runs" matters: inside a container, the files read are the container's, so the hint names the container's
package manager, not the host's.

Both paths exit with status 1, as a model load failure does today (`ModelError` -> `EXIT_ERROR`).

In the foreground the line above is printed as shown. In the warm background process, `server.main` prints
`dex server: <hint>` to its log and exits 1. The client then reports its existing wrapped diagnostic, built from
the last three log lines joined with ` / ` and capped at the last 300 characters. The hint is the final line and
well under 300 characters, so it arrives whole at the end:

```text
dex: the model process exited (... / dex server: missing system library libgomp.so.1. Run 'sudo apt-get install libgomp1' where dex runs, then retry.; log: <path>)
```

No change to `client.py`: the existing tail already carries the hint. The import fails in well under the start
timeout, so the timeout message (log path only) doesn't apply to this error.

## Trigger

Only on Linux, and only an `ImportError` from `import xllamacpp` whose message contains the exact loader diagnostic
`libgomp.so.1: cannot open shared object file: No such file or directory`, with `libgomp.so.1` as the subject. A
permission error, a lookalike name (`libgomp.so.10`, `mylibgomp.so.1`) or any other import failure keeps today's
message, detail and exit status unchanged, and tests pin each.

The OS metadata is read only on this path, as data for one stderr line: no subprocess, no shell evaluation, never
model context, and no work or new imports on the success path (rule 5, rule 7). `/etc/os-release` is read first;
`/usr/lib/os-release` is tried only if the first raises `FileNotFoundError`. Any other read or decode error, or no
match, gives the generic hint.

Parsing: `KEY=value` lines; a value is bare or wrapped in matching single or double quotes, which are removed;
anything else on a line is ignored. Match the exact `ID` value first, then each whitespace-separated `ID_LIKE` token
in file order; the first hit in the table wins.

## Side effects and product rules

- Rule 1 and 2: dex prints the command and never runs it. No prompt, no install, no file written. The install-offer
  flow (dex's install table plus a y/N) is not used: it is for missing CLIs, needs no root, and this package needs root.
- Rule 4: no network.
- Rule 5: dex reads one small system file and runs no program (no `lsb_release`, no `ldconfig`). This is not context
  for the model. It's error-path only, so the "files for the tools a request mentions" scope isn't widened for
  requests.
- Rule 8: standard library only (`os.geteuid`, file read, a few lines of `KEY=value` parsing with quote stripping).
- Rule 9, 10: no prompt or model output involved.

Known limits, recorded as `shortcut:` comments: Amazon Linux 2 (`ID_LIKE` contains `rhel`) gets `dnf` though it
ships `yum`. openSUSE and Alpine get the generic hint. RHEL 7 / CentOS 7 also use `yum`.

## Alternatives

1. **Document `libgomp1` in the README.** No code, but it only helps users who read it, and it can't name the right
   package for their distro at the moment of failure.
2. **Generic hint only (no distro detection).** Smallest code and reads no file, but most users still have to search
   for the package name. The detection is ~20 lines on a path that only runs after a failure.
3. **Check for `libgomp.so.1` on every start.** Adds work to every request (rule 7) and would wrongly fail wheels that
   bundle OpenMP or build without it.
4. **Offer to install it through the install-offer flow.** Rule 1 limits that flow to missing CLIs from dex's own
   table that need no root. A system library needs root, so this is out of scope without a rule change.
5. **Ask xllamacpp upstream to bundle libgomp.** Worth filing separately; it doesn't help users of wheels already
   published.

This design wins because it fires only on the real loader failure in the user's real environment, costs nothing on
the success path, and leaves running the command to the user.

## Code it touches

- `src/dex/engine.py`: the `import xllamacpp` `except ImportError` branch builds the hint.
- A small helper for reading os-release and picking the command (in `engine.py` or beside the install table).
- `src/dex/server.py` / `src/dex/client.py` / `src/dex/cli.py`: no change expected beyond confirming the background
  error text reaches the client unchanged.
- Tests: foreground and background error reporting, each distro row plus `ID_LIKE` fallback, root vs non-root, the
  unknown-distro and missing-file fallbacks, `/usr/lib/os-release` fallback, and an unrelated `ImportError` staying
  unchanged.
