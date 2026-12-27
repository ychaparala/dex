"""Build the prompt sent to the model.

The prompt must be the one the model was trained with, byte for byte: a fixed system line, then the
request wrapped in ``<request>`` tags. The training code (``training/pilot.py`` and
``training/finetune/finetune.py``) builds its rows with this module, so there is one copy.

dex renders the chat template itself (Qwen's ChatML) and sends the result as a raw
completion, so the bytes the model sees don't depend on the inference library.
"""

from __future__ import annotations

# It changes only with the model.
SYSTEM = (
    "Turn the request into one command: its path, NAME=value for each value, then switches. "
    "If it's unclear or one command can't do it, answer ?"
)
MAX_TOKENS = 200
STOP = ("\n\n", "</request>")


def user(request: str) -> str:
    """Return the user turn: the request as the user typed it, in ``<request>`` tags."""
    return f"<request>\n{request.strip()}\n</request>"


def render(user_turn: str) -> str:
    """Wrap the system prompt and a user turn in ChatML, ready for the assistant's answer."""
    return (
        f"<|im_start|>system\n{SYSTEM}<|im_end|>\n"
        f"<|im_start|>user\n{user_turn}<|im_end|>\n"
        "<|im_start|>assistant\n"
    )
