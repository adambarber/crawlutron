"""The pin grammar the offline check and the upstream resolver agree on.

SHA pins, release tags, action refs and registry tables each have one spelling; a
widened or narrowed form would let one side accept what the other refuses.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

SHA = re.compile(r"[0-9a-f]{40}\Z")
VERSION = re.compile(r"\d+(?:\.\d+)*\Z")
#: The one `uses:` grammar the extractor and the rewriter share.
USES = re.compile(r"uses:\s*(\S+?)(?:\s+#\s*(\S+))?\s*$")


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
    text = value.removeprefix("v")
    if not VERSION.fullmatch(text):
        return None
    return tuple(int(part) for part in text.split("."))


def latest_stable_tag(tags: Sequence[str]) -> str | None:
    """The greatest numeric tag; prereleases and non-version tags are ignored."""
    stable = [(version, tag) for tag in tags if (version := parse_version(tag)) is not None]
    if not stable:
        return None
    return max(stable, key=lambda item: item[0])[1]
