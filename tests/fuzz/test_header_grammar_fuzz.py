"""Header grammar under a generative corpus: a ValueError or a legal pair, nothing else (#2225).

The oracle restates the RFC 7230 law independently, so it catches both directions:
a control byte that got through, and a legal header the door refused.
"""

from __future__ import annotations

import random
import re

import pytest

from crawlutron.safety import header_values
from crawlutron.safety.header_values import (
    reject_injectable_header_name,
    reject_injectable_header_value,
    reject_injectable_header_values,
)
from tests._fuzz_corpus import TEXT_ALPHABET, corpus, mutations, text_samples, walk
from tests.fuzz._edge_table import edges

pytestmark = pytest.mark.fuzz

SEED = 20260502
#: RFC 7230 tchar: the independent restatement of what a header NAME may contain.
_TOKEN = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
_LEGAL_NAMES = ("X-Test", "Accept", "Content-Type", "If-None-Match", "x-ratelimit-remaining")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _sample(rng: random.Random) -> tuple[str, str]:
    """A legal name with a junk value, or a junk name, or a corrupted legal value."""
    kind = rng.randrange(3)
    if kind == 0:
        return rng.choice(_LEGAL_NAMES), text_samples(rng, max_len=24)
    if kind == 1:
        return text_samples(rng, max_len=10), "safe-value-1"
    return rng.choice(_LEGAL_NAMES), mutations(rng, "safe-value-1", TEXT_ALPHABET, count=1)[0]


def _is_legal(pair: tuple[str, str]) -> bool:
    """The RFC 7230 law, written here so the door is checked against a second source."""
    name, value = pair
    return _TOKEN.fullmatch(name) is not None and _CONTROL.search(value) is None


def _check_header(pair: tuple[str, str]) -> str | None:
    """Refuse exactly the illegal pairs, and refuse them as ValueError."""
    name, value = pair
    try:
        reject_injectable_header_values({name: value})
    except ValueError:
        if _is_legal(pair):
            return f"a legal header was refused: name={name!r} value={value!r}"
        return None
    except Exception as error:
        return f"{type(error).__name__} escaped the header door: {error!r}"
    if not _is_legal(pair):
        return f"an illegal header was admitted: name={name!r} value={value!r}"
    return None


def _refused_by_parts(pair: tuple[str, str]) -> bool:
    """The same verdict via the two single-law doors, for the equivalence check."""
    name, value = pair
    try:
        reject_injectable_header_name(name)
        reject_injectable_header_value(name, value)
    except ValueError:
        return True
    return False


def test_the_edge_table_meets_the_header_grammar() -> None:
    """Every checked-in hostile value is refused, and only with a ValueError."""
    pairs = [(name, value) for name in _LEGAL_NAMES for value in edges("header_value")]
    walk("header/edges", pairs, _check_header)


def test_the_seeded_corpus_meets_the_header_grammar() -> None:
    """Forty seeded name/value draws, same corpus on every machine."""
    walk("header/seeded", corpus(SEED, 40, _sample), _check_header)


def test_the_whole_map_door_agrees_with_its_two_single_law_doors() -> None:
    """One fact, two doors: the map door refuses exactly what either law refuses."""
    pairs = corpus(SEED + 1, 60, _sample) + [
        (name, value) for name in _LEGAL_NAMES for value in edges("header_value")
    ]
    map_refused = [_refused_by_map(pair) for pair in pairs]
    part_refused = [_refused_by_parts(pair) for pair in pairs]
    assert map_refused == part_refused, [
        pair for pair, left, right in zip(pairs, map_refused, part_refused, strict=True) if left != right
    ]


def _refused_by_map(pair: tuple[str, str]) -> bool:
    try:
        reject_injectable_header_values({pair[0]: pair[1]})
    except ValueError:
        return True
    return False


def test_a_non_valueerror_escaping_the_door_is_reported(monkeypatch) -> None:
    """The escape arm bites: a door raising TypeError is a violation, not a refusal."""
    monkeypatch.setattr(header_values, "match_bounded", _raise_type_error)
    assert _check_header(("X-Test", "ok")) is not None


def test_an_admitted_control_byte_is_reported(monkeypatch) -> None:
    """The under-refusal arm bites: a value law that never matches admits CRLF."""
    monkeypatch.setattr(header_values, "match_bounded", _value_law_off)
    assert _check_header(("X-Test", "a\r\nX-Injected: 1")) is not None


def test_a_legal_header_the_door_refused_is_reported(monkeypatch) -> None:
    """The over-refusal arm bites: a name law that never matches refuses X-Test."""
    monkeypatch.setattr(header_values, "match_bounded", lambda *args, **kwargs: None)
    assert _check_header(("X-Test", "ok")) is not None


def _value_law_off(*args: object, **kwargs: object) -> str | None:
    """A legal name still matches; an injectable value never does."""
    return "match" if kwargs.get("op") == "fullmatch" else None


def test_legal_headers_stay_quiet() -> None:
    """The two-sided control: real headers draw no verdict at all."""
    for pair in (
        ("X-Test", "ok"),
        ("Accept", "text/html,application/xhtml+xml"),
        ("If-None-Match", 'W/"abc"'),
    ):
        assert _check_header(pair) is None, pair


def _raise_type_error(*args: object, **kwargs: object) -> None:
    raise TypeError("a door that leaks its own bug")
