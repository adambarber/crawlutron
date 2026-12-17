"""Shared injective digest projection and framed item encoding."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable

__all__ = ["digest_total", "frame_digest"]

_SEQUENCE_PREFIX = b'["l"'
_ITEM_SEPARATOR = b", "
_SEQUENCE_SUFFIX = b"]"


def digest_total(value: object) -> object:
    """The digest's input projection: every node carries its type, so it is injective.

    Stored bytes are parsed by the JSON door, which refuses non-finite numbers.
    Scalars render as one tagged text; a container as a tagged list.
    """
    if value is None:
        return "n"
    if isinstance(value, bool):
        return "b1" if value else "b0"
    if isinstance(value, int):
        return f"i{value}"
    if isinstance(value, float):
        return f"f{value!r}"
    if isinstance(value, str):
        return f"s{value}"
    if isinstance(value, dict):
        # Sort by repr: a total, deterministic order across mixed key types
        # (a str key beside a container key has no common comparison).
        pairs = [(digest_total(key), digest_total(item)) for key, item in value.items()]
        pairs.sort(key=repr)
        return ["d", *pairs]
    if isinstance(value, (list, tuple)):
        return ["l", *(digest_total(item) for item in value)]
    return f"s{value!r}"


def frame_digest(encoded_items: Iterable[bytes]) -> str:
    """Hash JSON-encoded items inside the same list frame ``digest_total`` emits."""
    hasher = hashlib.sha256()
    hasher.update(_SEQUENCE_PREFIX)
    for encoded in encoded_items:
        hasher.update(_ITEM_SEPARATOR)
        hasher.update(encoded)
    hasher.update(_SEQUENCE_SUFFIX)
    return hasher.hexdigest()
