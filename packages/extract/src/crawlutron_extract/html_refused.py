"""Frames the HTML depth ceiling refused, folded so memory cannot follow the input.

A refusal keeps its suppression until its own end tag or its enclosing frame releases it,
so a bucket released by position may fold away while a secret one keeps its slot (#1671).
"""

from __future__ import annotations

__all__ = ["RefusedFrames"]

#: A tag outside the ceiling's vocabulary fold: never matched by an end tag, so only an
#: enclosing frame releases it, and the tag dimension cannot grow with the document.
_OVERFLOW_TAG = ""


def _frame_signature(frame: dict) -> tuple[bool, bool, bool, bool]:
    """The suppression a frame contributes: refused frames fold only when this matches."""
    return (frame["boilerplate"], frame["main"], frame["secret_text"], frame["raw_text"])


def _holds_secret(entries: dict) -> bool:
    """True when a bucket's frames are released only by their own end tag, not by position."""
    return any(signature[2] for signature in entries)


class RefusedFrames:
    """Frames past the depth ceiling, folded into one counted entry per signature (#1671).

    Both dimensions are bounded: signatures per tag, and distinct tags (an unknown tag
    folds into one shared bucket, released only by an enclosing frame).
    """

    __slots__ = ("by_tag", "limit")

    def __init__(self, limit: int = 64) -> None:
        self.by_tag: dict[str, dict[tuple[bool, bool, bool, bool], dict]] = {}
        self.limit = limit

    def record(self, tag: str, frame: dict) -> None:
        """Fold a refused frame into its tag's entry, keeping the newest position."""
        if tag not in self.by_tag and not self._free_slot(tag):
            self._fold(self.by_tag.setdefault(_OVERFLOW_TAG, {}), frame)
            return
        self._fold(self.by_tag.setdefault(tag, {}), frame)

    def _free_slot(self, tag: str) -> bool:
        """Reserve a distinct-tag slot for ``tag`` by folding an evictable bucket away.

        A secret bucket must keep its own tag since only its end tag releases it; every
        other bucket is released by position, so it yields the slot.
        """
        while True:
            sink = self.by_tag.get(_OVERFLOW_TAG)
            if len(self.by_tag) + 1 + (0 if sink is not None else 1) <= self.limit:
                return True
            evictable = next(
                (
                    other
                    for other, entries in self.by_tag.items()
                    if other not in (tag, _OVERFLOW_TAG) and not _holds_secret(entries)
                ),
                None,
            )
            if evictable is None:
                return False
            if sink is None:
                sink = self.by_tag[_OVERFLOW_TAG] = {}
            for signature, entry in self.by_tag.pop(evictable).items():
                target = sink.setdefault(signature, {"frame": entry["frame"], "count": 0})
                target["count"] += entry["count"]
                target["frame"]["seq"] = entry["frame"]["seq"]

    @staticmethod
    def _fold(entries: dict, frame: dict) -> None:
        """Add one count to ``frame``'s signature entry, keeping the newest position."""
        signature = _frame_signature(frame)
        entry = entries.get(signature)
        if entry is None:
            entries[signature] = {"frame": frame, "count": 1}
            return
        entry["count"] += 1
        entry["frame"]["seq"] = frame["seq"]

    def innermost(self, tag: str) -> dict | None:
        """The entry for ``tag`` whose last occurrence came deepest in the document."""
        entries = self.by_tag.get(tag)
        return max(entries.values(), key=lambda entry: entry["frame"]["seq"]) if entries else None

    def forget(self, tag: str, frame: dict) -> None:
        """Release one count of ``frame``, dropping the entry and tag once empty."""
        entries = self.by_tag[tag]
        entry = entries[_frame_signature(frame)]
        entry["count"] -= 1
        if entry["count"] == 0:
            del entries[_frame_signature(frame)]
        if not entries:
            del self.by_tag[tag]

    def pop_all(self, tag: str) -> list[dict]:
        """Take this tag's folded entries, each carrying its own count."""
        return list(self.by_tag.pop(tag, {}).values())

    def above(self, seq: int) -> list[dict]:
        """Take every entry opened after ``seq``, as closing an enclosing frame releases."""
        taken: list[dict] = []
        for tag in list(self.by_tag):
            entries = self.by_tag[tag]
            for signature in [s for s, entry in entries.items() if entry["frame"]["seq"] > seq]:
                taken.append(entries.pop(signature))
            if not entries:
                del self.by_tag[tag]
        return taken
