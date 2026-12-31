"""The prompts of dex 0.2 and of the structured format, which the rows in ``data/`` still hold."""

from __future__ import annotations

from collections.abc import Sequence

from dex import prompt

LISTED = 10  # how many templates a structured prompt lists
SYSTEMS = {
    False: (
        "Turn the request into one bash command. "
        "Put editable values first as VAR=value, then && and the command."
    ),
    True: (
        "Turn the request into one bash command. "
        "The templates are listed as id/number of values. "
        "If one fits, answer @id and a JSON array of its values. "
        "For basic shell or git, answer ! then editable values as VAR=value, && and the command. "
        "If nothing fits, answer ?"
    ),
}


def user(request: str, context_lines: Sequence[str] = (), listed: Sequence[str] = ()) -> str:
    """The user turn: the listed templates and the context lines, if any, then dex's own turn."""
    lines = [line.strip() for line in context_lines if line.strip()]
    head = "".join("\n".join(block) + "\n\n" for block in (listed, lines) if block)
    return head + prompt.user(request)


def render(user_turn: str, structured: bool) -> str:
    """The raw prompt, with the system line of one of the two formats."""
    return prompt.render(user_turn).replace(prompt.SYSTEM, SYSTEMS[structured], 1)
