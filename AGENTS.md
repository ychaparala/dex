# dex: rules for agents

Read this before you change anything. A change that breaks a product rule is wrong however well it is coded, and only
the maintainer can change a rule.

## Product rules

1. **dex suggests and never acts.** It prints one command for the user to read, edit and run, and never runs it.
   Neither dex nor a command it generates installs, downloads or configures anything the user didn't ask for. dex
   writes only its own runtime files: the warm process's socket, lock and log. One exception: when a CLI the command
   needs is missing, dex may ask to install it, and runs the install only after the user types y. That install comes
   from dex's own install table, never from the model, needs no root, and is shown in full in the question.
2. **The command does only what was asked.** One line, no extra steps chained in: no installs, setup, logins or cleanup
   the request didn't name. Anything else dex has to say (a warning, a hint) goes to stderr, outside the command. The
   only options dex adds unasked keep the user's file: `gzip -k` and `gunzip -k` for a single file, and `sed -i.bak`
   for an in-place edit. What the request says about keeping the file wins over these.
3. **Values first.** The values a user is likely to change come first as shell variables, then `&&` and the command,
   pipes allowed: `FILE=sales.parquet LIMIT=20 && duckdb -c "select * from '$FILE' limit $LIMIT"`. Values dex can't
   know stay as `<placeholders>`.
4. **Offline.** No network, no API key, no server to set up. The model ships with dex, runs on the user's machine and
   stays as small as it can be. dex itself makes no network calls. One exception: an install the user said yes to under
   rule 1, which the installer runs.
5. **Context is read, never run.** dex reads env vars and small config files for the tools a request mentions. It never
   runs a program to learn something.
6. **Warn, don't block.** A command that looks destructive is still printed, with a warning on stderr and exit code 3.
   The denylist leans broad: a false warning is fine, a missed destructive command isn't.
7. **Fast startup.** dex runs on every request: about 30 ms before the model call. The request path keeps out the slow
   imports CONTRIBUTING.md names, and a test checks it.
8. **Minimal dependencies.** The runtime is the standard library plus xllamacpp. Options are parsed by hand, with no CLI
   framework. Add a runtime dependency only after the maintainer agrees.
9. **The prompt is a contract.** `prompt.py` and the context lines change only together with the training data.
10. **Model output is untrusted.** It is parsed and checked, never executed, and never assumed to be well formed.

## Code and commits

- Make the smallest change that fully does the job, including the callers and tests it affects. Add nothing unasked.
- Reuse what the repo, the standard library or a current dependency offers before you write something new.
- Fix a bug at its root, in the shared code every caller goes through. Leave one test for any logic that isn't trivial.
- Never trade away input validation, security, protection against data loss, or accessibility to save code.
  (These four are inspired by [ponytail](https://github.com/DietrichGebert/ponytail).)
- Run the [checks in CONTRIBUTING.md](CONTRIBUTING.md#checks) and pre-commit before you push.
- Report a training or eval run as one table (each slice's scores with intervals, the unsafe rows and
  their dispositions, and the GGUF, eval and predictions hashes) plus anything unexpected, not a narrative.
- Open a pull request for every change. Only the maintainer merges.
