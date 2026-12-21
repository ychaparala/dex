# Contributing

## Setup

```sh
uv sync                    # Python 3.11+, dev tools, editable dex
uv run pre-commit install  # run the checks on every commit
```

## Checks

CI runs these, and pre-commit runs the fast ones:

```sh
uv run ruff check .
uv run ruff format --check .
uv run mypy                # strict, over src, tests and training
uv run bandit -c pyproject.toml -r src training
uv run pytest --cov=training --cov-fail-under=0
uv run coverage report --include='src/dex/*'
uv run coverage report --include='training/*' --precision=2 --fail-under=51.80
```

The coverage reports enforce 90% for dex and the measured CPU-only baseline of 51.80% for training.
Mypy checks both training scripts and allows missing imports for the optional model and SQL libraries.
The standard dev environment includes PyYAML and its stubs for the dataset generator. Tests that need
PyTorch or Transformers skip when those libraries are absent.

The tests need no model: a fake engine stands in. The zsh tests drive a real interactive zsh on a pseudo-terminal
and are skipped when zsh isn't installed.

## Conventions

- **The CLI's runtime is the standard library plus xllamacpp.** Add a runtime dependency only after a discussion.
- **Startup time is a feature.** Don't import `pathlib`, `typing`, `contextlib` or `subprocess` on the request path
  (`cli`, `client`, `context`, `engine`, `parse`, `prompt`, `safety`, `templates`); a test checks this.
- **The prompt is a contract.** Change `prompt.py` or a context line's wording only together with the training data.
- **The denylist leans broad.** A false warning is fine; a missed destructive command isn't.
- **Model output is untrusted.** It's parsed and checked, never executed, and never trusted to be well-formed.
- Google-style docstrings, 100-character lines, type hints everywhere. AGENTS.md has dex's product rules, the
  approval process for changes and the general coding principles this repo follows.
- Use plain words in docs and messages, and say what something does rather than how clever it is.

## Releases

Bump `__version__` in `src/dex/__init__.py` and `version` in `pyproject.toml`, run `uv lock` (the release
workflow syncs with `--locked`, so a stale lockfile fails it) and merge that. Then tag the merge
commit and push the tag (`git tag v0.1.0 && git push origin v0.1.0`): the release workflow checks the tag matches
both versions, runs the tests and publishes to PyPI through trusted publishing.

dex-cli and dex-model share major.minor; see [Pin it in dex-cli](docs/releasing-the-model.md#pin-it-in-dex-cli).
