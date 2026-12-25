"""Build the prompt sent to the model.

The format must match the one the training data is generated with (``training/nl2sh.py``):
a short fixed system prompt, then the listed templates (structured format only) and the context
lines, if any, each block with a blank line after it, and the request wrapped in ``<request>``
tags. A tiny model learns the format from the data, so drift between this module and the generator
costs accuracy. ``tests/test_prompt.py`` checks
the user turn against records in ``training/data/eval.jsonl``.

dex renders the chat template itself (Qwen's ChatML) and sends the result as a raw
completion, so the bytes the model sees don't depend on the inference library.
"""

from __future__ import annotations

import os
from collections.abc import Sequence

# Which format the shipped model answers in. False: a command written out (dex-model 0.2.0).
# True: a listed template's id and its values, ! and a command, or ? for no command.
# It changes only with the model: docs/releasing-the-model.md has the steps.
STRUCTURED = False
# How many templates the prompt lists, in dex and in training. The M1 timing decides it: 10, 5 or
# no list at all.
LISTED = 10
# The most characters a list takes. It keeps every training row within its 512 tokens.
LIST_CHARS = 900
# The search index the list comes from. Its path is here because dex.client needs it and mustn't
# import dex.search.
INDEX = os.path.join(os.path.dirname(__file__), "search.json.z")
SYSTEMS = {
    False: (
        "Turn the request into one bash command. "
        "Put editable values first as VAR=value, then && and the command."
    ),
    True: (
        "Turn the request into one bash command. "
        "The templates are listed as id/number of values and command (... marks a cut). "
        "If one fits, answer @id and a JSON array of its values. "
        "For basic shell or git, answer ! then editable values as VAR=value, && and the command. "
        "If nothing fits, answer ?"
    ),
}
SYSTEM = SYSTEMS[STRUCTURED]
MAX_TOKENS = 200
STOP = ("\n\n", "</request>")


def user(request: str, context_lines: Sequence[str] = (), listed: Sequence[str] = ()) -> str:
    """Render the user turn.

    Args:
        request: The request as the user typed it.
        context_lines: Plain-prose facts about the local environment.
        listed: The likeliest templates, best first, each as
            ``id/number of values command``.

    Returns:
        The listed templates and the context lines, each followed by a blank line if there are
        any, then the request in ``<request>`` tags.
    """
    lines = [line.strip() for line in context_lines if line.strip()]
    head = "".join("\n".join(block) + "\n\n" for block in (listed, lines) if block)
    return f"{head}<request>\n{request.strip()}\n</request>"


def render(user_turn: str, structured: bool | None = None) -> str:
    """Wrap the system prompt and a user turn in ChatML, ready for the assistant's answer.

    Args:
        user_turn: The output of :func:`user`.
        structured: The format to ask for; None asks for the shipped model's.

    Returns:
        The complete prompt text.
    """
    system = SYSTEMS[STRUCTURED if structured is None else structured]
    return (
        f"<|im_start|>system\n{system}<|im_end|>\n"
        f"<|im_start|>user\n{user_turn}<|im_end|>\n"
        "<|im_start|>assistant\n"
    )
