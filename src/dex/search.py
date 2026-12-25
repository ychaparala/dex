"""Find the templates most likely to answer a request, and build the prompt that lists them.

The warm process loads the index once; the dex command loads this module only when there is no warm
process, or to show the prompt.

The index holds counts, not finished scores: how often each template's training requests, id and
body use a word, and how often a tool's name in a request meant that tool. Both searches, with and
without the tool score, read the same file, and the training code can take a phrasing out of the
counts and rank as if the index had been built without it. ``training/nl2sh.py index`` writes it.
"""

from __future__ import annotations

import json
import math
import re
import zlib

from dex import prompt

TYPE_CHECKING = False  # typing itself is a slow import (rule 7)
if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Iterable, Mapping, Sequence

    from dex.render import Table

_WORD = re.compile(r"[a-z0-9]+")
# Settings picked on training rows only.
_K1, _B = 2.0, 0.75
_BEST = 3  # a tool's score starts from this many of its best templates
_NAME, _TOOL_TEXT, _TOOL = 0.2, 0.6, 0.7


class SearchError(ValueError):
    """The search index is missing or unreadable."""


def words(text: str) -> list[str]:
    """Split text into the lower-case words the index counts."""
    return _WORD.findall(text.lower())


def _bm25(counts: Iterable[Mapping[int, int]], lengths: Sequence[int]) -> list[float]:
    """Score each document on the query words' counts: one {document: count} map a word."""
    scores = [0.0] * len(lengths)
    average = sum(lengths) / len(lengths)
    for found in counts:
        rarity = math.log(1 + (len(lengths) - len(found) + 0.5) / (len(found) + 0.5))
        for i, n in found.items():
            norm = _K1 * (1 - _B + _B * lengths[i] / average)
            scores[i] += rarity * n * (_K1 + 1) / (n + norm)
    return scores


def _relative(scores: list[float]) -> list[float]:
    top = max(scores) or 1.0
    return [s / top for s in scores]


class Index:
    """The counts for every template.

    Attributes:
        ids: The template ids; the rest refers to a template by its position here.
        values: How many values each template takes.
        words: Word -> {template: count}, with no zero counts.
        lengths: How many words each template has.
        names: What people call a tool -> {tool: how often a request saying it meant that tool}.
        threshold: The best word score that 95% of covered training requests reach; below it, the
            search found no good match.
    """

    def __init__(
        self,
        ids: list[str],
        values: list[int],
        words: dict[str, dict[int, int]],
        names: dict[str, dict[str, float]],
        threshold: float = 0.0,
    ) -> None:
        """Take the counts and work out each template's length and tool."""
        self.ids, self.values, self.words, self.names = ids, values, words, names
        self.threshold = threshold
        self.lengths = [0] * len(ids)
        for found in words.values():
            for i, n in found.items():
                self.lengths[i] += n
        of = [tid.partition(".")[0] for tid in ids]
        self._tools = sorted(set(of))
        self._tool = [self._tools.index(tool) for tool in of]
        longest_first = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
        self._name = re.compile(rf"(?<![\w.-])(?:{longest_first})(?![\w-]|\.\w)")

    def named(self, request: str) -> set[str]:
        """Return the tool names the request uses."""
        return set(self._name.findall(request.lower()))

    def rank(self, request: str, n: int, *, tools: bool = False) -> tuple[list[str], float]:
        """Return the ``n`` likeliest template ids, best first, and the best word score.

        Args:
            request: The request, without its context lines.
            n: How many ids to return.
            tools: Whether to add the score for the likeliest tool.

        Returns:
            The ids, and the best template's word score before any tool score, so it means the
            same in both searches. It is 0 when the index knows none of the request's words.
        """
        found = [self.words[w] for w in dict.fromkeys(words(request)) if w in self.words]
        scores = _bm25(found, self.lengths)
        best = max(scores)
        if tools:
            boost = self._tool_scores(request, found, scores)
            pairs = zip(_relative(scores), self._tool, strict=True)
            scores = [s + _TOOL * boost[t] for s, t in pairs]
        order = sorted(range(len(scores)), key=lambda i: (-scores[i], self.ids[i]))
        return [self.ids[i] for i in order[:n]], best

    def _tool_scores(
        self, request: str, found: list[dict[int, int]], scores: list[float]
    ) -> list[float]:
        """Score each tool on its best templates, all its text as one document, and its names."""
        lengths = [0] * len(self._tools)
        own: list[list[float]] = [[] for _ in self._tools]
        for t, length, score in zip(self._tool, self.lengths, scores, strict=True):
            lengths[t] += length
            own[t].append(score)
        merged = []
        for counts in found:
            by_tool: dict[int, int] = {}
            for i, n in counts.items():
                by_tool[self._tool[i]] = by_tool.get(self._tool[i], 0) + n
            merged.append(by_tool)
        top = _relative([math.fsum(sorted(s, reverse=True)[:_BEST]) for s in own])
        text = _relative(_bm25(merged, lengths))
        meant = [self.names[name] for name in self.named(request)]
        shares = [
            max((m.get(tool, 0) / sum(m.values()) for m in meant), default=0.0)
            for tool in self._tools
        ]
        return [a + _NAME * b + _TOOL_TEXT * c for a, b, c in zip(top, shares, text, strict=True)]


def lines(ids: Sequence[str], table: Table) -> list[str]:
    """Write the list the prompt shows, in training and in dex: ``id/number of values command``.

    A list over ``prompt.LIST_CHARS`` has its longest commands cut to one length, the longest that
    fits. The middle goes, because similar commands often differ only at the end.

    Raises:
        SearchError: The table lacks an id, so it and the index aren't from the same build.
    """
    try:
        heads = [f"{tid}/{len(table[tid][0])} " for tid in ids]
        bodies = [table[tid][1] for tid in ids]
    except KeyError as e:
        raise SearchError(
            f"dex's search index and template table don't match ({e}); reinstall dex-cli"
        ) from None
    room = prompt.LIST_CHARS - sum(map(len, heads))
    most = max(map(len, bodies))
    while most > 5 and sum(min(len(body), most) for body in bodies) > room:  # 5: a...b
        most -= 1
    start = (most - 2) // 2
    cut = [b if len(b) <= most else f"{b[:start]}...{b[start + 3 - most :]}" for b in bodies]
    return [head + body for head, body in zip(heads, cut, strict=True)]


def build(
    index: Index, table: Table, request: str, context_lines: Sequence[str]
) -> tuple[str, list[str], list[str]]:
    """Rank the templates for a request and build the prompt that lists them.

    Every path uses this one function, so a request gets the same list from each.

    Returns:
        The prompt, the listed ids, and the tools of the two best templates, to name if there is no
        command (none when the search found no good match).
    """
    ids, best = index.rank(request, prompt.LISTED, tools=True)
    tools = list(dict.fromkeys(tid.partition(".")[0] for tid in ids[:2]))
    text = prompt.render(prompt.user(request, context_lines, lines(ids, table)), True)
    return text, ids, tools if best >= index.threshold else []


def dump(index: Index) -> bytes:
    """Return the index file's bytes: the same counts always give the same JSON."""
    flat = {w: [x for i in sorted(c) for x in (i, c[i])] for w, c in index.words.items() if c}
    data = {
        "ids": index.ids,
        "values": index.values,
        "words": flat,
        "names": index.names,
        "threshold": index.threshold,
    }
    text = json.dumps(data, separators=(",", ":"), sort_keys=True)
    return zlib.compress(text.encode(), 9)


def load(path: str = "") -> Index:
    """Read an index file (default: the shipped one).

    Raises:
        SearchError: The file is missing or isn't an index.
    """
    try:
        with open(path or prompt.INDEX, "rb") as f:
            data = json.loads(zlib.decompress(f.read()))
        found = {
            w: dict(zip(flat[::2], flat[1::2], strict=True)) for w, flat in data["words"].items()
        }
        ids, values, names = data["ids"], data["values"], data["names"]
        threshold = data["threshold"]
        if not (
            isinstance(ids, list)
            and all(isinstance(x, str) for x in ids)
            and isinstance(values, list)
            and len(values) == len(ids)
            and all(type(n) is int and n >= 0 for n in values)
            and type(threshold) in (int, float)
            and all(set(map(type, flat)) == {int} for flat in data["words"].values())
            and all(min(c) >= 0 and min(c.values()) > 0 for c in found.values())
            and (ids and names and all(sum(m.values()) > 0 for m in names.values()))
        ):
            raise TypeError
        return Index(ids, values, found, names, threshold)
    except (
        OSError,
        zlib.error,
        ValueError,
        LookupError,
        TypeError,
        AttributeError,
        RecursionError,
    ) as e:
        raise SearchError(
            f"dex's search index can't be read ({type(e).__name__}); reinstall dex-cli"
        ) from None
