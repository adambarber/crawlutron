"""Deterministic corpora for the trust-boundary fuzz harnesses.

A fixed seed makes every corpus reproducible, so a failure names the seed that
produced it; the checked-in edge table carries shapes a random draw never reaches.
"""

from __future__ import annotations

import random
from collections.abc import Awaitable, Callable, Iterable

__all__ = [
    "BASE64_ALPHABET",
    "TEXT_ALPHABET",
    "byte_samples",
    "corpus",
    "is_kind",
    "mutations",
    "seeded",
    "text_samples",
    "walk",
    "walk_async",
]

#: Text alphabet: printable ASCII, every C0 control, DEL, the Latin/Greek/Cyrillic
#: planes, and four invisible shapes that break naive parsers (BOM, ZWSP, RLO, LRI).
TEXT_ALPHABET = (
    "".join(chr(code) for code in range(0x20, 0x7F))
    + "".join(chr(code) for code in range(0x00, 0x20))
    + "\x7f"
    + "".join(chr(code) for code in range(0x80, 0x300))
    + "\ufeff\u200b\u202e\u2066"
)

BASE64_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/="

#: How many offending inputs one walk names before it stops listing.
_MAX_REPORTED = 5


def seeded(seed: int) -> random.Random:
    """The one generator: same seed, same corpus, on every machine and run."""
    return random.Random(seed)


def text_samples(rng: random.Random, *, max_len: int = 32) -> str:
    """A variable-length draw from the text alphabet (empty draws are allowed)."""
    length = rng.randrange(0, max_len + 1)
    return "".join(rng.choice(TEXT_ALPHABET) for _ in range(length))


def byte_samples(rng: random.Random, *, max_len: int = 64) -> bytes:
    """A variable-length draw of arbitrary bytes, including invalid UTF-8."""
    length = rng.randrange(0, max_len + 1)
    return bytes(rng.randrange(0, 0x100) for _ in range(length))


def is_kind(value: object, kind: type | tuple[type, ...]) -> bool:
    """A runtime kind check on an object-typed value: the type-drift guard.

    The parameter is ``object`` on purpose: a check against the caller's static type
    would be unreachable to a checker, and a guard the checker deletes checks nothing.
    """
    return isinstance(value, kind)


def corpus[T](seed: int, count: int, factory: Callable[[random.Random], T]) -> list[T]:
    """One boundary's corpus from a fixed seed and its own sample factory."""
    rng = seeded(seed)
    return [factory(rng) for _ in range(count)]


def mutations(rng: random.Random, text: str, alphabet: str, *, count: int) -> list[str]:
    """Corrupt one valid input five ways: flip, drop, insert, truncate, duplicate."""
    out: list[str] = []
    for _ in range(count):
        kind = rng.randrange(5)
        index = rng.randrange(0, max(1, len(text)))
        if kind == 0 and text:
            out.append(text[:index] + rng.choice(alphabet) + text[index + 1 :])
        elif kind == 1 and text:
            out.append(text[:index] + text[index + 1 :])
        elif kind == 2:
            out.append(text[:index] + rng.choice(alphabet) + text[index:])
        elif kind == 3 and text:
            out.append(text[:index])
        else:
            cut = rng.randrange(0, max(1, len(text)))
            out.append(text[:cut] + text[cut : cut + 8] + text[cut:])
    return out


def walk[T](boundary: str, samples: Iterable[T], check: Callable[[T], str | None]) -> None:
    """Run one boundary's oracle over a corpus; a violation names it and its input."""
    _report(boundary, [(index, sample, check(sample)) for index, sample in enumerate(samples)])


async def walk_async[T](
    boundary: str, samples: Iterable[T], check: Callable[[T], Awaitable[str | None]]
) -> None:
    """The same walk for a boundary whose door is a coroutine (delivery, HTTP in-process)."""
    pairs = [(index, sample, await check(sample)) for index, sample in enumerate(samples)]
    _report(boundary, pairs)


def _report[T](boundary: str, pairs: list[tuple[int, T, str | None]]) -> None:
    """One report site: silence when clean, the offending inputs when not."""
    failures = [(index, sample, verdict) for index, sample, verdict in pairs if verdict is not None]
    if not failures:
        return
    lines = [f"{boundary}: {len(failures)} corpus inputs violated the oracle"]
    lines.extend(
        f"  [#{index}] {sample!r} -> {verdict}" for index, sample, verdict in failures[:_MAX_REPORTED]
    )
    raise AssertionError("\n".join(lines))
