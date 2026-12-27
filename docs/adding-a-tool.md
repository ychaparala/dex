# Adding a tool

Teaching dex a new CLI is mostly data: its config, corrections to its generated command table, and example requests.
Code changes are needed only for destructive verbs that the denylist doesn't know. A new tool reaches users with the
next model, because the model has to learn its commands.

1. **Scaffold the config.** From `training/`:

   ```sh
   uv run --with pyyaml python nl2sh.py add-tool flyte --binary pyflyte --category orchestration
   ```

   This writes `training/tools/flyte.yaml`. Pin the CLI under `versions:` and run
   `uv run --with pyyaml python nl2sh.py setup-envs --only flyte`. Without a pin, the CLI on your PATH is used.

2. **Generate the command table.** Read the CLI's real help, turn it into the table, and check that:

   ```sh
   uv run --with pyyaml python onboard.py read flyte      # commands, flags and one-line help, as data
   uv run --with pyyaml python onboard.py generate flyte  # the table, and a list of what a person should look at
   uv run --with pyyaml python onboard.py check flyte     # against the CLI's own parser and dex.safety
   ```

   The table has every command and flag that the CLI's parser or help shows, and the check lists what is missing or
   wrong. Every value has one of these types: `text`, `int`, `float`, `bool`, `choice`, `duration`, `datetime`, `path`,
   `url`, `key=value`. A type that no source gives is `text`, marked as assumed. What the help can't say, such as a command that destroys
   something without saying so, goes in a short `training/commands/flyte.yaml`;
   [training/COMMANDS.md](../training/COMMANDS.md) says how. Many tools need none.

3. **Write the requests.** Add `training/pilot/train-flyte.jsonl` and a smaller `dev-flyte.jsonl` that isn't trained
   on: each line is a request, its command, values and switches, or `null` for a request that is unclear or that one
   command can't do. Write them the way people type. This checks every row against the tables:

   ```sh
   uv run --with pyyaml python pilot.py TABLES out.jsonl   # TABLES: the folder with every tool's generated table
   ```

4. **Install commands.** Add `install:` with the official package-manager command per OS (Homebrew on macOS, apt
   or snap on Linux, `uv tool install` for a Python package) and `docs:`, the install page, where the only way is
   a vendor script. Then run
   `uv run --with pyyaml python nl2sh.py installs`. dex uses it for the install hint it prints when the CLI is
   missing. TOOL_SPEC.md, "Install commands", has the rules.

5. **Ship the table.** `uv run --with pyyaml python ship_tables.py TABLES` replaces the tables in `src/dex/`, without
   the CLIs' help texts. TABLES must hold every tool, not only the new one. Commit the result only together with the
   model that was trained on these tables.

6. **Destructive verbs.** `onboard.py check` fails if dex.safety flags a command that the table doesn't mark, and
   prints commands whose help sounds destructive. Add a rule to `RULES` in `src/dex/safety.py`, with literal needles
   that every match must contain, for a verb the denylist should know.
