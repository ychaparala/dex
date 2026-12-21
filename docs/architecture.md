# Architecture

How a request becomes a command line.

## The request path

1. **`cli.py`** reads the leading options by hand (no argparse: seven options, and every millisecond of startup
   counts) and joins the rest into the request.
2. **`context.py`** picks the sources whose keywords appear in the request and asks each for its lines, such as
   `AWS profile in use is etl`. Sources read env vars and small config files only. Values may use only
   letters, digits and `_ . / : @ % + , = -`, up to 64 characters, so a file name can't change the prompt or slip
   shell syntax to the model.
3. **`prompt.py`** renders the system prompt, the context lines and the request in ChatML. These bytes must match
   the training data; `tests/test_prompt.py` compares them with `training/data/eval.jsonl`.
4. **`client.py`** sends the prompt to the warm process over a Unix socket, starting it if nothing answers.
5. **`server.py`** (the warm process) generates with **`engine.py`**, the only module that imports the inference
   library, and sends back the text and whether it hit the token limit.
6. **`parse.py`** takes the first line, strips code fences and prompt markers, and rejects answers that were cut
   off, hold control characters, don't tokenize as shell, or set values without running anything.
7. **`safety.py`** checks the line against a denylist and the assigned names against variables a shell must keep.
   A match is a warning on stderr and exit code 3, never a block.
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

With the structured format (`prompt.STRUCTURED`, off until a model trained on it ships), four steps differ:

- The dex command sends the request and context lines, not a prompt. The warm process ranks the templates with
  **`search.py`**, lists the likeliest in the prompt (`search.build`), and sends back the listed ids too. Without a warm
  process, and for `--show-prompt`, the dex command calls the same function itself.
- **`render.py`** reads the answer before step 6: a listed template's id and values, `!` and a command, or `?`.
- For `?`, or any answer it can't use, dex prints no command, says so on stderr and exits 1. It names the closest tools
  if the search found a good match: those of the two best-ranked templates, when the best word score reaches what 95% of
  covered training requests do. The wording is fixed, nothing the model wrote is shown, and no install is offered.
- A missing or unreadable index or template table is an error of its own, exit 1.
- `--show-prompt` needs the index but no model. Under `DEX_MODEL`, dex still uses the shipped index and table, and says
  on stderr that they may not match that model (not with `-q`).

Everything that depends on the caller (working directory, environment, files) runs in the dex process, so the warm
process only ever generates.

## Startup time

The request path imports only `os`, `sys`, `socket`, `json`, `re`, `shlex` and small C modules. `pathlib`, `typing`
and `contextlib` stay out (they cost about 10 ms together), which is why paths in those modules are strings and
records are small classes. `shutil` costs 6 ms, so `install.py` looks programs up on `PATH` itself. A denylist rule's regex is compiled only when one of its literal needles is in the line.
`tests/test_cli.py::test_request_path_imports_stay_light` fails if a slow module creeps back in.

Measured on a 4 vCPU Linux VM with Python 3.13: `dex --help` 21 ms, a request against an instant fake model 31 ms,
bare `python -c pass` 13 ms. Inference with a 0.5B-shaped model takes about a second on the same VM.

## The warm process

- One per install and model: the socket name is a checksum of the dex version, `sys.prefix`, the model file and the
  thread setting, and with the structured format the search index, which the process loads once. An old process after an upgrade is never asked again and idles out.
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
