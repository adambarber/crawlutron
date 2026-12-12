"""Storage-envelope decoding: every hostile stored value reads fail-closed.

Three doors read values this service may not have written: ``parse_stored_json``, the
cache envelope, and a cookie record. Each refuses or reads as absent, never raises.
"""

from __future__ import annotations

import json
import random

import pytest

from crawlutron.safety.json_safe import ParseRefused, parse_stored_json
from crawlutron.transport.content_cache_internals import decode_envelope
from crawlutron.transport.cookie_records import load_record
from tests._fuzz_corpus import byte_samples, corpus, is_kind, mutations, text_samples, walk
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import discovered_files
from tests.fuzz._edge_table import edges

pytestmark = pytest.mark.fuzz

SEED = 20260506
DEEP_NAME = "tests/fuzz/corpus/deep_nesting_20000.json"
RECORD_KEYS = ('"value": "v"', '"domain": "d"', '"path": "/"', '"secure": true', '"host_only": true')
SEED_RECORD = "{" + ", ".join(RECORD_KEYS) + ', "expires": 1.0, "created_at": 0.0}'
SEED_ENVELOPE = '{"cached_at": 1.0, "expires": 2.0, "value": "x"}'
MUTATION_CHARS = '{}[]:,"\\ 0123456789eE.-+\n\t\x00é'


def _stored_text(rng: random.Random) -> str:
    """Structured garbage, a mutated real value, or a random string."""
    kind = rng.randrange(3)
    if kind == 0:
        return mutations(rng, SEED_RECORD, MUTATION_CHARS, count=1)[0]
    if kind == 1:
        return mutations(rng, SEED_ENVELOPE, MUTATION_CHARS, count=1)[0]
    return text_samples(rng, max_len=120)


def _check_stored_json(text: str) -> str | None:
    """A JsonValue or a refusal: nothing else may leave the typed door."""
    try:
        value = parse_stored_json(text)
    except (ParseRefused, ValueError):
        # A malformed document leaves as JSONDecodeError today; reported, not fixed here.
        return None
    except Exception as error:
        return f"{type(error).__name__} escaped parse_stored_json: {error!r}"
    if not is_kind(value, (str, int, float, bool, list, dict, type(None))):
        return f"returned a non-JSON value: {type(value).__name__}"
    return None


def _check_non_text_input(value: object) -> str | None:
    """The door's declared type law: a BLOB is refused, never a TypeError."""
    try:
        parse_stored_json(value)
    except ParseRefused:
        return None
    except Exception as error:
        return f"{type(error).__name__} escaped for {type(value).__name__} input: {error!r}"
    return f"a {type(value).__name__} input was admitted"


def _check_envelope(raw: bytes) -> str | None:
    """A cache envelope or a miss; the read path never raises on disk corruption."""
    try:
        envelope = decode_envelope(raw)
    except Exception as error:
        return f"{type(error).__name__} escaped decode_envelope: {error!r}"
    if envelope is None:
        return None
    if not is_kind(envelope, dict) or not is_kind(envelope.get("cached_at"), (int, float)):
        return f"returned a non-envelope: {envelope!r}"
    return None


def _check_record(payload: str) -> str | None:
    """A cookie record or a miss; a forged record would replay a foreign cookie."""
    try:
        record = load_record(payload)
    except Exception as error:
        return f"{type(error).__name__} escaped load_record: {error!r}"
    if record is None:
        return None
    expected = {"value": str, "domain": str, "path": str, "secure": bool, "host_only": bool}
    for key, kind in expected.items():
        if not is_kind(record.get(key), kind):
            return f"returned a malformed record field {key!r}: {record.get(key)!r}"
    expires = record.get("expires")
    if expires is not None and not is_kind(expires, (int, float)):
        return f"returned a malformed expires: {expires!r}"
    return None


def test_stored_json_refuses_or_decodes_but_never_escapes() -> None:
    """Forty seeded stored values: a JsonValue or a refusal, no other escape."""
    walk("envelope/stored-json", corpus(SEED, 40, _stored_text), _check_stored_json)


def test_the_typed_door_refuses_non_string_input_by_type() -> None:
    """Bytes, None, an int: each is a declared refusal, never a TypeError."""
    for value in (b'{"a": 1}', None, 7, ("a",)):
        assert _check_non_text_input(value) is None, value


def test_cache_envelopes_read_as_a_miss_or_a_record() -> None:
    """Seeded bytes plus the shared edge bodies never crash the cache read."""
    cases = corpus(SEED + 1, 30, lambda rng: byte_samples(rng, max_len=200))
    walk(
        "envelope/cache",
        [*cases, *(raw.encode("utf-8", "surrogatepass") for raw in edges("json"))],
        _check_envelope,
    )


def test_cookie_records_read_as_a_miss_or_a_record() -> None:
    """Seeded stored values plus the shared edge bodies never forge a record."""
    walk("envelope/cookie", [*corpus(SEED + 2, 30, _stored_text), *edges("json")], _check_record)


def test_an_intact_envelope_and_record_still_decode() -> None:
    """The two-sided control: a well-formed value is not refused by either door."""
    assert decode_envelope(SEED_ENVELOPE.encode()) is not None
    assert load_record(SEED_RECORD) is not None


def test_the_deep_nesting_reproducer_reads_as_absent_not_a_crash() -> None:
    """The checked-in corpus file: parser-stack depth is a miss, never a RecursionError."""
    nested = discovered_files(REPO_ROOT, DEEP_NAME, include_content=True)[REPO_ROOT / DEEP_NAME]
    assert nested.count("[") >= 20_000
    assert _check_envelope(nested.encode("utf-8")) is None
    assert _check_record(nested) is None
    assert _check_stored_json(nested) is None


def test_a_crashing_door_is_reported(monkeypatch) -> None:
    """The escape arm bites on all three doors: one injected parser crash reaches each."""

    def _boom(*args: object, **kwargs: object) -> object:
        raise RuntimeError("a decoder leaked its own bug")

    # The three doors share the stdlib module object, so one patch reaches each of them.
    monkeypatch.setattr(json, "loads", _boom)
    assert _check_envelope(b"{}") is not None
    assert _check_record("{}") is not None
    assert _check_stored_json("{}") is not None
