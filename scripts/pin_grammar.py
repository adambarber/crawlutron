"""The pin grammar the offline check and the upstream resolver agree on.

SHA pins, release tags, action refs and registry tables each have one spelling; a
widened or narrowed form would let one side accept what the other refuses.
"""

from __future__ import annotations

from collections.abc import Sequence

from utils.pin_model import UsesRef as UsesRef


def is_commit_sha(value: str) -> bool:
    """Whether ``value`` is exactly 40 lowercase hexadecimal characters."""
    return len(value) == 40 and all(char in "0123456789abcdef" for char in value)


def parse_dotted_version(value: str) -> tuple[int, ...] | None:
    """Numeric dotted version, refusing signs, pre-releases and empty segments."""
    if not value:
        return None
    parts = value.split(".")
    if any(not part or not all(char.isdecimal() for char in part) for part in parts):
        return None
    return tuple(int(part) for part in parts)


def _parse_uses_tail(tail: str) -> UsesRef | None:
    """Parse the text after a ``uses:`` token into its ref and optional comment."""
    index = 0
    length = len(tail)
    while index < length and tail[index].isspace():
        index += 1
    if index >= length:
        return None
    ref_start = index
    while index < length and not tail[index].isspace():
        index += 1
    ref = tail[ref_start:index]
    rest = tail[index:]
    probe = 0
    while probe < len(rest) and rest[probe].isspace():
        probe += 1
    if probe >= len(rest):
        return UsesRef(ref, None)
    if rest[probe] != "#":
        return None
    probe += 1
    while probe < len(rest) and rest[probe].isspace():
        probe += 1
    comment_start = probe
    while probe < len(rest) and not rest[probe].isspace():
        probe += 1
    comment = rest[comment_start:probe]
    if not comment or any(not char.isspace() for char in rest[probe:]):
        return None
    return UsesRef(ref, comment)


def parse_uses_line(line: str) -> UsesRef | None:
    """The first parseable ``uses:`` declaration on a line, or None when none fits."""
    cursor = 0
    while True:
        hit = line.find("uses:", cursor)
        if hit < 0:
            return None
        parsed = _parse_uses_tail(line[hit + len("uses:") :])
        if parsed is not None:
            return parsed
        cursor = hit + 1


def object_table(value: object, key: str) -> dict[str, object] | None:
    """The mapping under ``key``, or None when it is absent or not a mapping."""
    nested = value.get(key) if isinstance(value, dict) else None
    return nested if isinstance(nested, dict) else None


def dependency_name(action: str) -> str:
    """The `owner/repo` a possibly sub-action ref belongs to."""
    parts = action.split("/")
    if len(parts) < 2:
        raise ValueError(f"unqualified action {action!r}")
    return "/".join(parts[:2])


def action_subpath(action: str) -> str:
    """The composite sub-path of an action ref; empty for a repository root action."""
    return "/".join(action.split("/")[2:])


def parse_version(value: str) -> tuple[int, ...] | None:
    """Numeric dotted version; pre-releases and bundle-style tags are not stable."""
    return parse_dotted_version(value.removeprefix("v"))


def latest_stable_tag(tags: Sequence[str]) -> str | None:
    """The greatest numeric tag; prereleases and non-version tags are ignored."""
    stable = [(version, tag) for tag in tags if (version := parse_version(tag)) is not None]
    if not stable:
        return None
    return max(stable, key=lambda item: item[0])[1]
