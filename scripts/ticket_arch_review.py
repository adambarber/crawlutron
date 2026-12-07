"""Structural architectural-review check: one review heading, three labels inside it.

The heading must read ``architecture review`` (any level, any case); Reach, Design and Walk-past
must be LABELS inside it, because a sentence that names them is not a review (#1538 vs #2014).
"""

from __future__ import annotations

import json
import re
import sys
from itertools import chain, permutations

REQUIRED = ("Reach", "Design", "Walk-past")
#: A verdict is the review heading's level (0 when absent) plus the labels found inside it.
Verdict = tuple[int, tuple[str, ...]]

_HEADING = re.compile(r"^(?P<level>#{1,6})\s+(?P<text>.*\S)\s*$")
_REVIEW = re.compile(r"^architectur(?:e|al)[ \t]+review(?![a-z])", re.IGNORECASE)
#: A bullet's marker starts at 0-3 spaces; four or more is a markdown code block, not a label.
_LIST_LABEL = re.compile(r"^(?P<prefix> {0,3}[-*+]\s+)(?P<body>.*)$")
#: A bold label that opens a paragraph: ``**Reach.** ...`` is how most live reviews label.
_PARAGRAPH_LABEL = re.compile(r"^\*\*(?P<label>[^*]{1,32}?)\*\*\s*(?P<rest>.*)$")
_FENCE = re.compile(r"^\s*(```|~~~)")


def missing_labels(labels: tuple[str, ...]) -> tuple[str, ...]:
    """The required labels the review section never labelled."""
    return tuple(label for label in REQUIRED if label not in labels)


def _canonical(text: str) -> str:
    """One spelling for a label: letters only, case-folded, so ``Walk-past``/``walkpast`` agree."""
    return re.sub(r"[^a-z]", "", text.casefold())


_LABEL_PARTS = tuple(
    tuple(part for part in (_canonical(piece) for piece in re.split(r"[\s-]+", label)) if part)
    for label in REQUIRED
)
#: Every spelling that NAMES a label: one word of it, the whole label, or whole labels fused.
#: A heading containing any of these is prose about the vocabulary, not a label (#2009).
_ENUMERATED = frozenset(
    {"and", "or", "vs"}
    | set(chain.from_iterable(_LABEL_PARTS))
    | {"".join(parts) for parts in _LABEL_PARTS}
    | {
        "".join(chain.from_iterable(fused))
        for size in range(2, len(REQUIRED) + 1)
        for fused in permutations(_LABEL_PARTS, size)
    }
)


def _label_of(text: str) -> str | None:
    """The required label this heading or bullet leads with, or None.

    A bullet's colon ends the label and everything after it is content; a heading's whole
    text is the label, so another label name there means it enumerates labels in prose.
    """
    words = [word for word in (_canonical(token) for token in text.split(":", 1)[0].split()) if word]
    if not words:
        return None
    for label, parts in zip(REQUIRED, _LABEL_PARTS, strict=True):
        if words[0] == "".join(parts) and not _ENUMERATED.intersection(words[1:]):
            return label
    return None


def parse_verdict(body: str) -> Verdict:
    """The review heading's level (0 when absent) and every label candidate inside it.

    Fenced text is an example, an unclosed fence runs to the record's end, and a heading
    at or above the review's level ends the section.
    """
    level = 0
    labels: list[str] = []
    fenced = False
    for line in body.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        heading = _HEADING.match(line)
        if heading:
            depth = len(heading.group("level"))
            if level == 0:
                if _REVIEW.match(heading.group("text")):
                    level = depth
                continue
            if depth <= level:
                break
            named = _label_of(heading.group("text"))
            if named is not None:
                labels.append(named)
            continue
        if level == 0:
            continue
        item = _LIST_LABEL.match(line)
        if item:
            named = _label_of(item.group("body"))
            if named is not None:
                labels.append(named)
            continue
        paragraph = _PARAGRAPH_LABEL.match(line)
        if paragraph:
            named = _label_of(paragraph.group("label"))
            if named is not None:
                labels.append(named)
    return level, tuple(dict.fromkeys(labels))


def render(number: str, verdict: Verdict) -> tuple[int, str]:
    """The exit code and the one line a caller reads: the verdict plus what it is about."""
    level, labels = verdict
    if level == 0:
        return 1, f"FAIL: #{number} has no 'Architecture review' heading (required)"
    missing = missing_labels(labels)
    if missing:
        return 1, f"FAIL: #{number} review is missing required labels: {', '.join(missing)}"
    return 0, f"PASS: #{number} carries an architectural review ({', '.join(labels)})"


def main(argv: list[str]) -> int:
    """Read one ``gh issue view`` record on stdin and print the verdict for ``argv[0]``."""
    if not argv:
        print("usage: ticket_arch_review.sh <issue-number>")
        return 2
    number = argv[0]
    try:
        record = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        record = {}
    if not isinstance(record, dict) or not isinstance(record.get("body"), str):
        print(f"FAIL: issue #{number} returned no readable record")
        return 1
    pieces = [record["body"]]
    for comment in record.get("comments") or ():
        if isinstance(comment, dict) and isinstance(comment.get("body"), str):
            pieces.append(comment["body"])
    verdict = parse_verdict("\n\n".join(pieces))
    code, line = render(number, verdict)
    print(line)
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
