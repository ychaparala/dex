# Architecture

How a request becomes a command line.

## The request path

1. **`cli.py`** reads the leading options by hand (no argparse: seven options, and every millisecond of startup
   counts) and joins the rest into the request.
2. **`prompt.py`** puts the request in ChatML after a fixed system line. The bytes are the ones the model was trained
   with: the training code builds its rows with this module, and `tests/test_prompt.py` compares the two. Nothing from
   the environment goes in.
3. **`client.py`** sends the prompt to the warm process over a Unix socket, starting it if nothing answers.
4. **`server.py`** (the warm process) generates with **`engine.py`**, the only module that imports the inference
   library, and sends back the text and whether it hit the token limit.
5. **`table.py`** reads the answer and writes the line; see [From an answer to a line](#from-an-answer-to-a-line).
   For `?`, a cut-off answer, or one the table refuses, dex says it has nothing, prints no command and exits 1.
6. **`parse.py`** checks that the line tokenizes as shell and finds the names it assigns.
7. **`safety.py`** checks the line against a denylist and the assigned names against variables a shell must keep. The
   table marks destructive commands and options too. Either gives a warning on stderr and exit code 3, never a block.
8. **`install.py`** finds the programs the line runs (the first word of each command, and the word after `sudo`,
   `xargs` and the like) and looks each one up on `PATH`. For a missing one it prints a hint on stderr with the
   install command for this OS, from `installs.json` (written from the tool configs by `training/nl2sh.py
   installs`): `duckdb not found, install with: brew install duckdb`. A tool with no package-manager install for
   this OS gets its install page instead, and a program `installs.json` doesn't list (a shell function, say) gets
   no hint. The line itself is unchanged. When the zsh function ran dex (`DEX_ASK=1`, stdin and stderr are
   terminals), dex first asks whether to install the first missing CLI whose install needs no root (uv tool or pipx
   with its folder on `PATH`, or a core brew formula with a writable prefix). On y it runs that install without a
   shell, its output on stderr, before the line is printed, and the hints are worked out after it.
9. `cli.py` prints the line. The zsh integration puts it on the next prompt.

## From an answer to a line

```text
request   read the first 5 messages of the orders topic
model     rpk topic consume TOPIC=orders NUM=5
dex       TOPIC=orders NUM=5 && rpk topic consume "$TOPIC" --num "$NUM"
```

- `programs.json.z` leads from the first word to one file in `tables/`, and only that one is loaded. A command table
  holds every command of a CLI and, for each value and switch, how it is written and what it takes.
- The command, each name and each value are looked up and checked. Anything the table lacks is refused, and so are
  invisible characters and those that turn text around. `render.py` quotes the values.
- A value with a word that the request doesn't have becomes a `<placeholder>`, because the model made it up. `table.py`
  lists the few words that a request can say in another way, and SQL's own words.
- A query is one value for the model. `values_first` takes quoted file names, URLs and bucket paths out of it as `FILE`,
  `FILE_2` and so on, and the number after a final `limit` as `LIMIT`. The shell puts the same query together again; a
  test compares both forms with a strict parser and runs no shell.
- A model for dex-cli 0.2.0 in `DEX_MODEL` wrote whole command lines. dex recognizes such an answer by its `&&`, `|`,
  leading `NAME=` or dashes, and says which version that model needs.

The tables come from each CLI's own help ([COMMANDS.md](../training/COMMANDS.md)). `training/ship_tables.py TABLES`
writes the ones dex ships, without the help texts; a test fails on any field that isn't on the list.

Everything that depends on the caller (its environment, its `PATH`) runs in the dex process, so the warm process only
ever generates.

## Startup time

The request path imports only `os`, `sys`, `socket`, `json`, `re`, `shlex`, `zlib` and small C modules, and everything
that reads the answer only after the model call. `pathlib`, `typing`
and `contextlib` stay out (they cost about 10 ms together), which is why paths in those modules are strings and
records are small classes. `shutil` costs 6 ms, so `install.py` looks programs up on `PATH` itself. A denylist rule's regex is compiled only when one of its literal needles is in the line.
`tests/test_cli.py::test_request_path_imports_stay_light` fails if a slow module creeps back in.

Measured on a 4 vCPU Linux VM with Python 3.13: `dex --help` 21 ms, a request against an instant fake model 31 ms,
bare `python -c pass` 13 ms. Inference with a 0.5B-shaped model takes about a second on the same VM.

## The warm process

- One per install and model: the socket name is a checksum of the dex version, `sys.prefix`, the model file and the
  thread setting. An old process after an upgrade is never asked again and idles out.
- Lives in `$XDG_RUNTIME_DIR/dex` (Linux), else `/tmp/dex-<uid>`, or `$TMPDIR/dex` (macOS). dex refuses the
  directory unless it is a real directory owned by the user with mode 0700, and both sides check the other's uid on
  connect. No TCP port is opened: xllamacpp's own HTTP listener is put on a Unix socket in the same directory.
- Started under an `flock`, detached, with output in `<name>.log`. It binds a temporary name and renames it into
  place, so a socket that answers belongs to a process whose model is loaded.
- Exits after `DEX_IDLE` minutes without a request, on `dex --stop` or on SIGTERM, and removes its socket only if
  the path still points at the socket it bound.
- If the directory can't be used, dex loads the model in its own process and says so.

## The model

A fine-tuned Qwen2.5-Coder-0.5B, quantized to GGUF, run by llama.cpp through
[xllamacpp](https://github.com/xorbitsai/xllamacpp) (MIT, prebuilt wheels, no dependencies). It ships as a
separate `dex-model` package, so a dex release doesn't re-download the model.
While PyPI's 100 MB file limit applies, the GGUF is split with llama.cpp's `gguf-split` and each part is
its own wheel (`dex-model-1` to `dex-model-N`) installing `dex_model/dex-<version>-0000k-of-0000N.gguf`; `dex-model`
pins them exactly. Once PyPI raises the limit, `dex-model` holds `dex_model/dex.gguf` alone. `engine.py` looks for
`dex.gguf` first, then for a complete set of parts (file names only, no hashing), and hands llama.cpp the first part,
which loads the rest from the same folder. [releasing-the-model.md](releasing-the-model.md) has the release steps. Generation is greedy, at most 200 tokens, and stops at a blank
line or `</request>`.
