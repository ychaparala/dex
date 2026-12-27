# Drafting a command table

`commands/<tool>.yaml` lists what a CLI can do as short entries: one real command each, and the values that can change
in it. dex will look a command up by its action and object, then change a few things in it, so the table is written once
per CLI and no combination is written out. A person or an agent drafts it by judgement; `onboard.py check` finds the
mistakes. No code here calls an AI service.

```yaml
- action: read                                # a word from vocabulary.yaml
  object: topic                               # a word from vocabulary.yaml
  purpose: Print a topic's records.            # when someone wants this: one line, without flags
  base: rpk topic consume "$TOPIC"            # runs as it is
  values: {TOPIC: <topic>, N: "10", GROUP: <group>, PARTITION_IDS: <partition-ids>}   # every $VAR
  parts:                                      # optional; they go after the base, in this order
    N: {add: -n "$N"}                         # takes a value: called after it, and added when a request gives it
    GROUP: {add: -g "$GROUP"}
    PARTITION_IDS: {add: -p "$PARTITION_IDS"}
    key-value: {add: -f '%k\t%v\n'}           # takes none: has a short name
  apart:                                      # any two parts can be used together, except two of one group here
  - [GROUP, PARTITION_IDS]
```

What a request gives replaces the value in `values`. A value in the base that no request gives stays as it is there. For
a part, the value in `values` is only an example for the check.

Mark a base or a part that deletes, overwrites or resets something with `destructive: true`. A destructive base covers
all its parts. Every `delete` and `reset` needs the mark.

## Steps

1. Run `python onboard.py read <tool>`. It writes the CLI's commands, flags, value types and one-line help to
   `$NL2SH_CACHE/help/<tool>.json`, and prints every page that failed and every line it saw but could not read. Look at those before you go on. The
   file is not committed: the help text belongs to the vendor.
   If plain `--help` shows only some flags, start the table with `help:` and the words after `--help` that show them all
   (curl: `help: all`).
2. Read that file and the templates in `tools/<tool>.yaml`. The templates show what people ask for.
3. Write one entry for each thing a user would ask for. Templates that differ only by a flag are one entry with parts.
4. Pick the action and object from `vocabulary.yaml`. Look at how the other tables name the same thing, and add a word
   only when none fits. Two entries can't share an action and object: when they would, they are one entry with parts,
   or they act on different things. Reuse the names of other tables too (`TARGET`, `json`).
5. Keep to common flags and one spelling of each. Name the variables as the templates do. Use a `<placeholder>` unless
   the value is a conventional one (TOOL_SPEC.md, "vars"). A secret comes from the environment (`$API_TOKEN`) and has
   no entry under `values`.
   Give each value a name that says what it does, since a reader may see only the names: `MODEL_AND_DOWNSTREAM`.
6. A default nobody asked for belongs in the base only when the command needs one, as a value the user can edit
   (`NUM: "3"`). Leave the flag out when the CLI does well without it. Add no default that is unsafe or that changes
   what was asked: a limit on `rpk topic consume` would stop a command that keeps reading.
7. Put parts that don't make sense at once in one `apart` group: `--select a` and `--select b`. The check rejects a pair
   when a flag's own help line says it is incompatible or mutually exclusive with the other, and a flag given twice
   unless its help says it repeats. It finds no other conflict.
8. Write each `purpose` in plain words, true to the CLI's help. Where two entries are close, say in both what sets them
   apart. Run `python onboard.py list <tool>` and see whether you can pick the right entry from that alone: it
   prints the entries without their commands and flags.
9. Mark what is destructive by what the command does, not by what the check says. When dex.safety flags a command that
   you think is harmless, mark it anyway and say so in the pull request.
10. If the CLI runs a command its help doesn't list (`dbt ls`), name it under `hidden` and run `read` again: it is added
    when its own `--help` answers. It must sit directly under a command that has subcommands.
11. Put every command you leave out under `left_out`, by its longest shared prefix, with the reason in a few words.
12. Run `python onboard.py check <tool>` until it says ok, then read what it prints. It lists the templates the table
    can't rebuild and the commands you marked destructive that dex.safety misses. Both need a reason in the pull
    request.

## What the check establishes

- Every command and flag is in the CLI's collected help, a flag that takes a value has one, and one that takes none has
  none. This holds for the base, the base with each part, and each two parts not kept `apart`.
- For a CLI in `OFFLINE_PARSERS` (`nl2sh.py`), those commands also pass the CLI's own parser, which doesn't run them.
  For any other CLI there is only the comparison with its help: no drafted command is passed to it. The check prints
  which of the two a tool got.
- Each base and part is plain words of one command: no substitution, pipe, redirect or second command.
- No two entries have the same action and object. A part adds the one value it is called after, or none.
- Every command dex.safety flags, and every `delete` and `reset`, is marked destructive.
- Every command found in the help is in the table or left out with a reason.

## What the review has to catch

- Whether a command does what its action, object and purpose say, and whether an unmarked one destroys something.
- Parts that conflict and are not kept `apart`, when the flag's own help line doesn't say so, and any three parts
  together.
- Values: whether a flag accepts the value it gets, when the CLI has no parser here.
- Commands the reader can't see: ones the help shows only in running text (`pip cache dir`), and a command that has
  subcommands and also runs by itself. Read the failed and unparsed lines `read` prints.
