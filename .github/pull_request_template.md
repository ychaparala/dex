## What changed and why

## Checks

- [ ] `uv run ruff check .` and `uv run ruff format --check .`
- [ ] `uv run mypy`
- [ ] `uv run bandit -c pyproject.toml -r src`
- [ ] `uv run pytest` (coverage stays at 90% or above)

## Product rules

- [ ] If this changes what dex does for the user (its output, what it reads, its side effects, its dependencies, the
      prompt or the training format), the maintainer approved the proposal, in a linked issue or above, before the code.
- [ ] `prompt.py` and the context lines change only together with the training data, or not at all.
- [ ] Nothing new on the request path imports the slow modules CONTRIBUTING.md names.

## Not verified
<!-- Anything you couldn't run or check here (e.g. macOS, a real model, a real training run). -->
