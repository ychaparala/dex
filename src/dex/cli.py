"""The ``dex`` command: turn a plain-English request into one editable shell line.

Startup time matters because dex runs on every request, so this module parses its
few options by hand and imports the rest of dex only on the path that needs it.
The model runs in a warm background process (:mod:`dex.server`); everything that
depends on the user's shell (context, parsing, the safety check) runs here.
"""

from __future__ import annotations

import math
import os
import re
import sys

from dex import __version__

TYPE_CHECKING = False  # typing itself is a slow import (rule 7)
if TYPE_CHECKING:  # pragma: no cover
    from dex.parse import Answer

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_DESTRUCTIVE = 3
EXIT_INTERRUPTED = 130
DEFAULT_IDLE_MINUTES = 15.0
MAX_IDLE_MINUTES = 525_600.0  # a year: socket timeouts overflow far above this
SHELLS = ("zsh",)

# The example in the help is a shell line, not SQL built from input.
HELP = f"""\
usage: dex [OPTIONS] REQUEST...

Turn a plain-English request into one ready-to-edit shell command. The values you
are likely to change come first, then the command:

  $ dex first 10 rows of sales.parquet
  FILE=sales.parquet LIMIT=10 && duckdb -c "select * from '$FILE' limit $LIMIT"

dex never runs the command. With the zsh integration it lands on your next prompt.
If a CLI the command uses isn't installed, dex says how to install it. With the zsh
integration it first asks whether to install it, when that needs no sudo.
Options must come before the request.

options:
  --no-context    send no facts about the local environment (profiles, files)
  --show-prompt   print the prompt instead of generating
  -q, --quiet     no warnings on stderr
  --stop          stop the background model process(es)
  --init SHELL    print the shell integration ({", ".join(SHELLS)}): eval "$(dex --init zsh)"
  -h, --help      show this help
  --version       show the version

environment:
  DEX_MODEL       path to a GGUF model (default: the one from the dex-model package)
  DEX_IDLE        minutes the model stays loaded after the last request (default
                  {DEFAULT_IDLE_MINUTES:g}; 0 loads it on every call)
  DEX_THREADS     inference threads (default: performance or physical cores)
  DEX_ASK         1 lets dex ask to install a missing CLI (the zsh integration sets it)

exit codes:
  0 ok, 1 error, 2 usage, 3 the command looks destructive, 130 interrupted
"""  # nosec B608

_FLAGS = {
    "--no-context": "no_context",
    "--show-prompt": "show_prompt",
    "-q": "quiet",
    "--quiet": "quiet",
    "--stop": "stop",
    "-h": "help",
    "--help": "help",
    "--version": "version",
}
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_PLACEHOLDER = re.compile(r"<[A-Za-z][\w.:/-]*>")


class UsageError(Exception):
    """The command line is wrong."""


class Options:
    """Parsed options and the request words."""

    __slots__ = ("flags", "init", "words")

    def __init__(self, flags: frozenset[str], init: str, words: list[str]) -> None:
        """Hold the parsed command line."""
        self.flags, self.init, self.words = flags, init, words


def parse_args(args: list[str]) -> Options:
    """Split leading options from the request.

    Option names must match exactly (no abbreviations). Parsing stops at ``--`` or at
    the first word that doesn't start with ``-``, so ``dex find files -mtime +7`` keeps
    ``-mtime +7`` in the request.

    Raises:
        UsageError: An unknown option, or ``--init`` without a shell.
    """
    flags: set[str] = set()
    init = ""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            i += 1
            break
        if not arg.startswith("-") or arg == "-":
            break
        if arg in _FLAGS:
            flags.add(_FLAGS[arg])
        elif arg == "--init" or arg.startswith("--init="):
            if arg == "--init":
                i += 1
                if i == len(args):
                    raise UsageError("--init needs a shell, for example: --init zsh")
                init = args[i]
            else:
                init = arg.split("=", 1)[1]
            if init not in SHELLS:
                raise UsageError(f"--init supports {', '.join(SHELLS)}, not {init!r}")
        else:
            raise UsageError(f"unknown option {arg!r} (options go before the request)")
        i += 1
    return Options(frozenset(flags), init, args[i:])


def _say(message: str) -> None:
    """Print ``dex: message`` on stderr, with control characters escaped."""
    text = _CONTROL.sub(lambda m: f"\\x{ord(m.group()):02x}", message)
    sys.stderr.write(f"dex: {text}\n")


def _idle_minutes() -> float:
    raw = os.environ.get("DEX_IDLE", "").strip()
    if not raw:
        return DEFAULT_IDLE_MINUTES
    try:
        value = float(raw)
    except ValueError:
        raise UsageError(f"DEX_IDLE must be a number of minutes, not {raw!r}") from None
    if not math.isfinite(value) or value < 0:
        raise UsageError(f"DEX_IDLE must be 0 or more minutes, not {raw!r}")
    return min(value, MAX_IDLE_MINUTES)


def _threads() -> str:
    """``DEX_THREADS`` as a positive number, else ``auto`` (0 or junk mean auto too)."""
    raw = os.environ.get("DEX_THREADS", "").strip()
    return raw if raw.isdigit() and int(raw) > 0 else "auto"


def _prompt(request: str, lines: list[str]) -> tuple[str, list[str], list[str]]:
    """Build the prompt here; with the structured format, also :func:`dex.search.build`'s lists."""
    from dex import prompt

    if not prompt.STRUCTURED:
        return prompt.render(prompt.user(request, lines)), [], []
    from dex import search, templates

    return search.build(search.load(), templates.load()[0], request, lines)


def _strings(value: object) -> list[str]:
    return [str(x) for x in value] if isinstance(value, list) else []


def _generate(
    request: str, lines: list[str], quiet: bool
) -> tuple[str, bool, list[str], list[str]]:
    """Ask the model: in the warm process, or here if that's off.

    Returns:
        The answer, whether it was cut off, and with the structured format the ids the prompt
        listed and the tools to name if there is no command.
    """
    from dex import engine, prompt

    model = engine.model_path()
    idle = _idle_minutes()
    threads = _threads()
    if idle > 0:
        from dex import client

        try:
            path = client.socket_path(model, threads)
        except client.UnusableDirError as e:
            if not quiet:
                _say(f"{e}; loading the model in this process instead")
        else:
            payload: dict[str, object] = (
                {"request": request, "context": lines}  # the process builds the prompt
                if prompt.STRUCTURED
                else {"prompt": _prompt(request, lines)[0]}
            )
            payload |= {
                "max_tokens": prompt.MAX_TOKENS,
                "stop": list(prompt.STOP),
                "idle": idle,
            }
            command = client.server_command(path, model, threads, idle)
            reply = client.call(path, payload, command)
            if prompt.STRUCTURED and not {"text", "truncated", "listed", "tools"} <= reply.keys():
                raise client.ServerError("the model process sent an incomplete reply")
            listed, tools = _strings(reply.get("listed")), _strings(reply.get("tools"))
            return str(reply.get("text", "")), bool(reply.get("truncated")), listed, tools
    import tempfile

    text, listed, tools = _prompt(request, lines)
    n = int(threads) if threads != "auto" else engine.default_threads()
    with tempfile.TemporaryDirectory(prefix="dex-") as private:  # for xllamacpp's listener
        local = engine.LlamaEngine(model, n, os.path.join(private, "http.sock"))
        return *local.complete(text, prompt.MAX_TOKENS, prompt.STOP), listed, tools


def _stop() -> int:
    """Stop every warm process of this user, whatever model or install it serves."""
    from dex import client

    directory = client.runtime_dir()
    status = EXIT_OK
    for name in sorted(os.listdir(directory)):
        if name.endswith(".sock") and not name.endswith(".http.sock"):
            try:
                reply = client.call(
                    os.path.join(directory, name), {"op": "stop"}, None, timeout=5.0
                )
                if reply.get("ok") is not True:
                    raise client.ServerError("stop was not acknowledged")
            except client.ServerNotRunningError:
                continue
            except client.ServerError as e:
                _say(f"couldn't stop {name}: {e}")
                status = EXIT_ERROR
    return status


def _init(shell: str) -> int:
    from importlib.resources import files

    sys.stdout.write(files("dex").joinpath("shell", f"dex.{shell}").read_text(encoding="utf-8"))
    return EXIT_OK


def _asking() -> bool:
    """Whether dex may ask a question: only the zsh integration's ``dex`` sets DEX_ASK=1."""
    return os.environ.get("DEX_ASK") == "1" and sys.stdin.isatty() and sys.stderr.isatty()


def _yes(question: str) -> bool:
    """Ask on stderr, read a line from stdin: y or yes is yes, anything else is no."""
    sys.stderr.write(f"dex: {question} [y/N] ")
    sys.stderr.flush()
    try:
        reply = sys.stdin.readline()
    except KeyboardInterrupt:
        reply = ""
    if not reply.endswith("\n"):  # Ctrl-C or Ctrl-D left the cursor on the question
        sys.stderr.write("\n")
    return reply.strip().lower() in ("y", "yes")


def _offer_install(line: str) -> None:
    """Before the command is printed, offer to install the first missing CLI it needs."""
    from dex import install

    found = install.offer(line)
    if not found:
        return
    names, command = found
    one = len(names) == 1
    brew = " (Homebrew may update other packages)" if command.startswith("brew ") else ""
    question = (
        f"{', '.join(names)} {'is' if one else 'are'}n't installed. "
        f"Install {'it' if one else 'them'} with: {command}{brew}?"
    )
    if not _yes(question):
        return
    try:
        code = install.run(command)
    except KeyboardInterrupt:
        _say("install stopped")
        return
    except OSError as e:  # the installer couldn't start; the command still comes
        _say(f"install failed: {e}")
        return
    if code:
        _say(f"install failed (exit {code})")


def _read(output: str, truncated: bool, listed: list[str]) -> tuple[Answer, bool] | None:
    """Read a tagged answer: its command, and whether dex wrote it from a template.

    Returns None when there is no command: the model said so, or its answer can't be used.

    Raises:
        TableError: The answer names a template and the table can't be read.
    """
    from dex import parse, render, templates

    table = templates.load()[0] if output.startswith("@") else {}
    try:
        template_id, line = render.render(output, table, truncated=truncated, listed=listed)
        return parse.parse(line), template_id is not None
    except (render.RefusedError, parse.ParseError):
        return None


def _no_command(tools: list[str]) -> int:
    """Say that dex has no command, and nothing of what the model wrote."""
    _say("I've got nothing for that one, and I'd rather shrug than guess.")
    if tools:
        sys.stderr.write(
            f"Closest tools I know: {', '.join(tools)}. "
            "Try naming the tool and what you want it to do.\n"
        )
    return EXIT_ERROR


def _trained_form(answer: Answer, hits: list[str], quiet: bool) -> tuple[Answer, list[str]]:
    """Put a destructive answer in the one form dex was trained on, when only one fits."""
    from dex import deletes, parse, safety

    line, removed = deletes.fix(answer.line)
    if line == answer.line:
        return answer, hits
    try:
        fixed = parse.parse(line)
    except parse.ParseError:  # the template always parses; keep the model's line if it doesn't
        return answer, hits
    if not quiet:
        what = f" (removed {' '.join(removed)})" if removed else ""
        command = " ".join(deletes.path(parse.body(line)))
        _say(f"changed this to the form dex was trained on for {command}{what}; read it first")
    return fixed, safety.check(fixed.line, fixed.assigned, os.environ)


def _joined(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _before_you_run(placeholders: list[str], unset: list[str]) -> str:
    """Return the one hint for values the user still has to give, or '' when there are none."""
    if not unset:
        return f"fill in {' '.join(placeholders)} before you run it" if placeholders else ""
    todo = f"fill in {' '.join(placeholders)} and set" if placeholders else "set"
    subject = _joined(unset) if placeholders else ("it" if len(unset) == 1 else "they")
    verb = "isn't" if len(unset) == 1 else "aren't"
    why = f"{subject} {verb} set in the command or exported"
    return f"{todo} {_joined(unset)} before you run it; {why}"


def run(opts: Options) -> int:
    """Do what the options and request ask for and return the exit code."""
    if "help" in opts.flags:
        sys.stdout.write(HELP)
        return EXIT_OK
    if "version" in opts.flags:
        print(f"dex {__version__}")
        return EXIT_OK
    if opts.init:
        return _init(opts.init)
    if "stop" in opts.flags:
        return _stop()
    request = " ".join(opts.words).strip()
    if not request:
        raise UsageError("say what you want to do, for example: dex peek at sales.parquet")

    from dex import prompt

    if "no_context" in opts.flags:
        lines: list[str] = []
    else:
        from dex import context

        lines = context.gather(request)
    quiet = "quiet" in opts.flags
    shipped = not os.environ.get("DEX_MODEL", "").strip()  # the lists are the shipped model's
    if prompt.STRUCTURED and not shipped and not quiet:
        _say("the templates and their index are the shipped model's, which may not match DEX_MODEL")
    if "show_prompt" in opts.flags:
        sys.stdout.write(_prompt(request, lines)[0])
        return EXIT_OK

    from dex import install, parse, safety

    output, truncated, listed, tools = _generate(request, lines, quiet)
    rendered = False  # whether dex wrote the line from a template, so it is the trained form
    if prompt.STRUCTURED:
        read = _read(output, truncated, listed)
        if read is None:
            return _no_command(tools)
        answer, rendered = read
    else:
        answer = parse.parse(output, truncated=truncated)
    hits = safety.check(answer.line, answer.assigned, os.environ)
    if hits and shipped and not rendered:
        answer, hits = _trained_form(answer, hits, quiet)
    if not quiet and hits:
        _say(f"warning: this looks destructive ({', '.join(hits)}). Read it before you run it.")
    if not quiet and not rendered:
        from dex import templates

        # the template list is the shipped model's; the flag tables are the tools', for any model
        if not shipped or templates.unknown(parse.body(answer.line)):
            from dex import known_flags

            if problem := known_flags.problem(answer.line):
                _say(f"{problem}; check it before you run it")
            elif shipped:
                _say("dex wasn't trained on this exact command; check it before you run it")
    if not quiet and _asking():
        _offer_install(answer.line)
    print(answer.line)
    if not quiet:
        for hint in install.hints(answer.line):  # after an install, so it counts
            _say(hint)
        allowed = set(os.environ) | parse.SHELL_PARAMS
        unset = [f"${name}" for name in parse.unset_references(answer.line, allowed)]
        if hint := _before_you_run(list(dict.fromkeys(_PLACEHOLDER.findall(answer.line))), unset):
            _say(hint)
    return EXIT_DESTRUCTIVE if hits else EXIT_OK


def main(argv: list[str] | None = None) -> int:
    """Entry point of the ``dex`` console script."""
    try:
        return run(parse_args(sys.argv[1:] if argv is None else argv))
    except UsageError as e:
        _say(str(e))
        _say("try 'dex --help'")
        return EXIT_USAGE
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED
    except Exception as e:
        from dex import client, engine, parse, search, templates

        known = (
            parse.ParseError, engine.ModelError, client.ServerError, search.SearchError,
            templates.TableError, OSError,
        )  # fmt: skip
        if isinstance(e, known):
            _say(str(e))
            return EXIT_ERROR
        raise


if __name__ == "__main__":
    sys.exit(main())
