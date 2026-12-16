"""Cookie-cipher decode under a generative corpus: never raises, never forges a cookie.

The existing suite flips one known ciphertext byte; this corrupts every frame field
-- version, key id, nonce, tag, ciphertext -- at arbitrary lengths.
"""

from __future__ import annotations

import base64
import random
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from crawlutron.storage.coordination_cookies import SharedCookieStore
from tests._fuzz_corpus import BASE64_ALPHABET, TEXT_ALPHABET, corpus, is_kind, text_samples, walk
from tests.fuzz._edge_table import edges

pytestmark = pytest.mark.fuzz

SEED = 20260503
KEY = "fuzz-cookie-key"
ROTATED_KEY = "fuzz-cookie-key-rotated"
VALID = {"session": "SECRET123", "theme": "dark"}
#: The receiver-facing vocabulary a rejection is named with; a silent {} carries no name.
REASONS = frozenset({"legacy", "corrupt", "tampered", "wrong_key", "no_key"})


def _plant(conn: sqlite3.Connection, payload: str) -> None:
    """One stored row, written behind the store's back: this is the attacker's column."""
    conn.execute("DELETE FROM coordination_cookies")
    conn.execute(
        "INSERT INTO coordination_cookies (namespace, host, payload, touched_at) VALUES (?, ?, ?, ?)",
        ("", "example.com", payload, 1000.0),
    )
    conn.commit()


def _rejection(store: SharedCookieStore) -> str | None:
    """Read the named cause of the last empty read, written beside the reset below."""
    return store.last_read_rejection


def _check_corrupt(store: SharedCookieStore, conn: sqlite3.Connection, payload: str) -> str | None:
    """A hostile column: named rejection, empty jar, never a raise, never a forged cookie."""
    _plant(conn, payload)
    store.last_read_rejection = None
    try:
        loaded = store.load("", "example.com")
    except Exception as error:
        return f"{type(error).__name__} escaped load(): {error!r}"
    if not is_kind(loaded, dict):
        return f"load returned {type(loaded).__name__}, not a mapping"
    if _rejection(store) not in REASONS:
        return f"emptied the jar without naming a reason: {_rejection(store)!r}"
    if loaded and not payload.lstrip().startswith("{"):
        return f"a corrupted frame forged cookies: {loaded!r}"
    return None


def _corrupt_payloads(store: SharedCookieStore, conn: sqlite3.Connection) -> Iterator[str]:
    """Seeded corruption of a real frame plus the checked-in hostile column values."""
    yield from edges("cookie")
    yield from corpus(SEED, 30, _random_column)
    frame = _real_frame(store, conn)
    yield from _frame_corruptions(random.Random(SEED + 1), frame)


def _random_column(rng: random.Random) -> str:
    """A column value drawn from the text and base64 alphabets, at any length."""
    alphabet = rng.choice([TEXT_ALPHABET, BASE64_ALPHABET])
    length = rng.choice([0, 1, 4, 8, 16, 53, 54, 120])
    return "".join(rng.choice(alphabet) for _ in range(length))


def _real_frame(store: SharedCookieStore, conn: sqlite3.Connection) -> bytes:
    """Write one real slot, then read its sealed frame back: the mutation seed."""
    store.merge("", "example.com", VALID)
    row = conn.execute("SELECT payload FROM coordination_cookies WHERE host = ?", ("example.com",)).fetchone()
    return base64.b64decode(str(row[0]))


def _frame_corruptions(rng: random.Random, frame: bytes) -> Iterator[str]:
    """Every field of the frame, corrupted at arbitrary lengths and offsets."""
    for _ in range(30):
        mutated = bytearray(frame)
        offset = rng.randrange(0, max(1, len(mutated) + 8))
        kind = rng.randrange(5)
        if kind == 0 and offset < len(mutated):
            mutated[offset] ^= 1 << rng.randrange(0, 8)
        elif kind == 1:
            del mutated[offset : offset + rng.randrange(1, 6)]
        elif kind == 2:
            mutated[offset:offset] = bytes(rng.randrange(0, 0x100) for _ in range(rng.randrange(1, 4)))
        elif kind == 3:
            del mutated[rng.randrange(0, max(1, len(mutated))) :]
        else:
            mutated.extend(bytes(rng.randrange(0, 0x100) for _ in range(rng.randrange(1, 5))))
        yield base64.b64encode(bytes(mutated)).decode("ascii")


def _check_rotated_key(store: SharedCookieStore, conn: sqlite3.Connection, payload: str) -> str | None:
    """A re-keyed reader must name every rejection, never read as a silent empty jar."""
    _plant(conn, payload)
    store.last_read_rejection = None
    try:
        loaded = store.load("", "example.com")
    except Exception as error:
        return f"{type(error).__name__} escaped load() under a rotated key: {error!r}"
    if loaded:
        return f"a rotated key decrypted a foreign frame: {loaded!r}"
    if _rejection(store) not in REASONS:
        return f"a rotation was not named: {_rejection(store)!r}"
    return None


def _check_legacy_row(
    store: SharedCookieStore, conn: sqlite3.Connection, row: tuple[str, dict[str, str]]
) -> str | None:
    """A pre-encryption row reads through exactly, named legacy the whole time."""
    payload, expected = row
    _plant(conn, payload)
    store.last_read_rejection = None
    try:
        loaded = store.load("", "example.com")
    except Exception as error:
        return f"{type(error).__name__} escaped a legacy read: {error!r}"
    if _rejection(store) != "legacy":
        return f"a plaintext row was not named legacy: {_rejection(store)!r}"
    if loaded != expected:
        return f"a plaintext row read as {loaded!r}, not {expected!r}"
    return None


def test_corrupted_columns_never_raise_and_never_forge(tmp_path: Path) -> None:
    """Every corruption of the frame's fields empties the jar and names the cause."""
    path = tmp_path / "cookies.db"
    with (
        closing(SharedCookieStore(path, encryption_key=KEY)) as store,
        closing(sqlite3.connect(path)) as conn,
    ):
        walk(
            "cookie/corrupt",
            list(_corrupt_payloads(store, conn)),
            lambda row: _check_corrupt(store, conn, row),
        )


def test_the_valid_frame_round_trips_through_the_same_door(tmp_path: Path) -> None:
    """The control both arms rest on: an untampered frame still yields its cookies."""
    path = tmp_path / "cookies.db"
    with closing(SharedCookieStore(path, encryption_key=KEY)) as store:
        store.merge("", "example.com", VALID)
        store.last_read_rejection = None
        assert store.load("", "example.com") == VALID
        assert store.last_read_rejection is None


def test_a_rotated_key_names_every_rejection_never_a_silent_empty(tmp_path: Path) -> None:
    """Re-keying is a named rejection for hostile frames too, never a silent {}."""
    path = tmp_path / "cookies.db"
    with (
        closing(SharedCookieStore(path, encryption_key=KEY)) as writer,
        closing(sqlite3.connect(path)) as conn,
    ):
        frame = _real_frame(writer, conn)
        frames = [
            base64.b64encode(frame).decode("ascii"),
            *_frame_corruptions(random.Random(SEED + 3), frame),
        ]
    with (
        closing(SharedCookieStore(path, encryption_key=ROTATED_KEY)) as reader,
        closing(sqlite3.connect(path)) as conn,
    ):
        walk("cookie/rotated", frames, lambda row: _check_rotated_key(reader, conn, row))
        assert _leaf_reason(reader, conn, frames[0]) == "wrong_key", (
            "a whole foreign frame must read as a rotation"
        )


def _leaf_reason(store: SharedCookieStore, conn: sqlite3.Connection, payload: str) -> str | None:
    """The rejection an intact foreign frame earns: the key id, not the MAC, decides."""
    _plant(conn, payload)
    store.last_read_rejection = None
    store.load("", "example.com")
    return store.last_read_rejection


def test_the_rejection_names_distinguish_tamper_from_rotation(tmp_path: Path) -> None:
    """Two failure modes, two names: a flipped ciphertext byte reads apart from a foreign key id."""
    path = tmp_path / "cookies.db"
    with (
        closing(SharedCookieStore(path, encryption_key=KEY)) as store,
        closing(sqlite3.connect(path)) as conn,
    ):
        frame = bytearray(_real_frame(store, conn))
        encrypted = bytearray(frame)
        encrypted[-1] ^= 0xFF
        foreign = bytearray(frame)
        foreign[1] ^= 0xFF
        assert _leaf_reason(store, conn, base64.b64encode(bytes(encrypted)).decode("ascii")) == "tampered"
        assert _leaf_reason(store, conn, base64.b64encode(bytes(foreign)).decode("ascii")) == "wrong_key"


def test_plaintext_rows_read_through_named_legacy(tmp_path: Path) -> None:
    """The pre-encryption shape is readable AND named; it never reads as silent-empty."""
    rows = [
        ("{}", {}),
        ('{"a": "b"}', {"a": "b"}),
        (
            '{"session": "SECRET123", "nil": null, "num": 1}',
            {"session": "SECRET123", "nil": "None", "num": "1"},
        ),
        ('  {"a": "b"}', {"a": "b"}),
    ]
    path = tmp_path / "cookies.db"
    with (
        closing(SharedCookieStore(path, encryption_key=KEY)) as store,
        closing(sqlite3.connect(path)) as conn,
    ):
        walk("cookie/legacy", rows, lambda row: _check_legacy_row(store, conn, row))


def test_an_escaping_exception_is_reported(tmp_path: Path) -> None:
    """The escape arm bites: a decode that raises is a finding, not a refusal."""

    class _Raising(SharedCookieStore):
        def _decode(self, payload: str, *, aad: bytes, note: bool = True) -> dict[str, str]:
            raise RuntimeError("a decode that leaks its own bug")

    path = tmp_path / "cookies.db"
    with closing(_Raising(path, encryption_key=KEY)) as store, closing(sqlite3.connect(path)) as conn:
        assert _check_corrupt(store, conn, "not base64 at all!") is not None


def test_a_silently_emptied_jar_is_reported(tmp_path: Path) -> None:
    """The silence arm bites: an empty jar with no rejection named is the defect class."""

    class _Silent(SharedCookieStore):
        def _decode(self, payload: str, *, aad: bytes, note: bool = True) -> dict[str, str]:
            return {}

    path = tmp_path / "cookies.db"
    with closing(_Silent(path, encryption_key=KEY)) as store, closing(sqlite3.connect(path)) as conn:
        assert _check_corrupt(store, conn, "not base64 at all!") is not None


def test_text_samples_stay_inside_the_contract_too(tmp_path: Path) -> None:
    """Raw text columns at every length: the same no-raise, named-rejection contract."""
    path = tmp_path / "cookies.db"
    with (
        closing(SharedCookieStore(path, encryption_key=KEY)) as store,
        closing(sqlite3.connect(path)) as conn,
    ):
        rows = corpus(SEED + 2, 30, lambda rng: text_samples(rng, max_len=64))
        walk("cookie/text", rows, lambda row: _check_corrupt(store, conn, row))
