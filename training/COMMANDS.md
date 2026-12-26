# Drafting a command table

`commands/<tool>.yaml` lists what a CLI can do as short entries: one base command each, plus optional parts. dex will
look a command up by tool, action, object and details, so the table is written once per CLI and no combination is
written out. A person or an agent drafts it by judgement; `onboard.py check` finds the mistakes. No code here calls an
AI service.

```yaml
- action: read                       # a word from vocabulary.yaml
  object: topic                      # a word from vocabulary.yaml
  base: rpk topic consume "$TOPIC"   # runs as it is, with only what the command can't do without
  parts:                             # each adds one detail; they go after the base, in this order
  - {detail: limit, add: -n "$N"}
  - {detail: group, add: -g "$GROUP"}
  together:                          # any two parts of one group can be used together
  - [limit, group]
  values: {TOPIC: <topic>, N: "10", GROUP: <group>}   # every $VAR, with what a request that names none gets
```

Mark a base or a part that deletes, overwrites or resets something with `destructive: true`. A destructive base covers
all its parts.

## Steps

1. Run `python onboard.py read <tool>`. It writes the CLI's commands, flags, value types and one-line help to
   `$NL2SH_CACHE/help/<tool>.json`, and prints every help line it could not read. Look at those before you go on. The
   file is not committed: the help text belongs to the vendor.
   If plain `--help` shows only some flags, start the table with `help:` and what shows them all (`help: --help all`).
2. Read that file and the templates in `tools/<tool>.yaml`. The templates show what people ask for.
3. Write one entry for each thing a user would ask for. Templates that differ only by a flag are one entry with parts.
4. Pick the action and object from `vocabulary.yaml`. Look at how the other tables name the same thing, and add a word
   only when none fits. Two entries can't share an action and object: when they would, they are one entry with parts,
   or they act on different things. Reuse the detail labels of other tables too (`limit`, `target`, `json`).
5. Keep to common flags and one spelling of each. Name the variables as the templates do. Use a `<placeholder>` unless
   the value is a conventional one (TOOL_SPEC.md, "vars"). A secret comes from the environment (`$API_TOKEN`) and has
   no entry under `values`.
6. Put a pair in `together` only when the two parts make sense at once. `--select a` and `--select b` don't.
7. Mark what is destructive by what the command does, not by what the check says. When dex.safety flags a command that
   you think is harmless, mark it anyway and say so in the pull request.
8. If the CLI runs a command its help doesn't list (`dbt ls`), name it under `hidden` and run `read` again: it is added
   when its own `--help` answers.
9. Put every command you leave out under `left_out`, by its longest shared prefix, with the reason in a few words.
10. Run `python onboard.py check <tool>` until it says ok, then read what it prints. It lists the templates the table
    can't rebuild and the commands you marked destructive that dex.safety misses. Both need a reason in the pull
    request.

## What the check proves

- Every command and flag is in the CLI's own help, and a flag that takes a value has one.
- The base, the base with each part, and with each pair in `together`, pass the CLI's offline parser. Where
  `nl2sh.py` has no parser for the CLI, the command runs with `--help` at the end, after a check that this
  CLI then still rejects a made-up flag. Nothing else is ever run.
- No two commands have the same tool, action, object and details.
- Every command dex.safety flags is marked destructive.
- Every command of the CLI is in the table or left out with a reason.

It can't tell whether a command does what its action and object say, whether the marks are complete, or whether three
parts work together. That is what the review is for.
