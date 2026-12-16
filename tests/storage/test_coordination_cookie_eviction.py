"""Cookie-slot retention evicts the oldest host, never the just-written one."""

from __future__ import annotations

import base64
import itertools
import json
import logging
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from crawlutron.storage import coordination_cookies
from crawlutron.storage.coordination_cookies import CookiePersistenceRefused, SharedCookieStore


def test_merge_keeps_newest_host_at_capacity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With identical clocks, the lexically smallest host is the eviction victim."""
    monkeypatch.setattr(coordination_cookies.time, "time", lambda: 1000.0)
    with closing(
        SharedCookieStore(tmp_path / "cookies.db", encryption_key="test-cookie-key", max_hosts=2)
    ) as store:
        for host in ("a.example", "b.example"):
            store.merge("", host, {"sid": host})

        store.merge("", "c.example", {"sid": "c.example"})

        assert set(store.slots_for_namespace("")) == {"b.example", "c.example"}


def test_merge_evicts_the_least_recently_used_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Touching an old slot moves it past the retention boundary, not into it."""
    clocks = itertools.count(1000.0, 1.0)
    monkeypatch.setattr(coordination_cookies.time, "time", lambda: next(clocks))
    with closing(
        SharedCookieStore(tmp_path / "cookies.db", encryption_key="test-cookie-key", max_hosts=2)
    ) as store:
        store.merge("", "a.example", {"sid": "a"})
        store.merge("", "b.example", {"sid": "b"})
        store.merge("", "a.example", {"sid": "a2"})

        store.merge("", "c.example", {"sid": "c"})

        assert set(store.slots_for_namespace("")) == {"a.example", "c.example"}


def _slot_bytes(store: SharedCookieStore, namespace: str, host: str) -> int:
    """One slot's stored JSON size in bytes, read back through the store."""
    return len(json.dumps(store.load(namespace, host)).encode("utf-8"))


def test_merge_bounds_one_slot_to_the_byte_cap(tmp_path: Path) -> None:
    """Hostile Set-Cookie output cannot grow a slot past its byte cap (#1026).

    The newest cookie wins the budget: the older oversized slot is evicted.
    """
    with closing(
        SharedCookieStore(tmp_path / "cookies.db", encryption_key="test-cookie-key", max_slot_bytes=400)
    ) as store:
        store.merge("", "example.com", {"old": "x" * 200})

        store.merge("", "example.com", {"new": "y" * 200})

        assert _slot_bytes(store, "", "example.com") <= 400
        assert "new" in store.load("", "example.com")


def test_merge_refuses_a_cookie_larger_than_the_slot_cap(tmp_path: Path) -> None:
    """An oversized single cookie is refused; the live slot is not wiped for it."""
    with closing(
        SharedCookieStore(tmp_path / "cookies.db", encryption_key="test-cookie-key", max_slot_bytes=64)
    ) as store:
        store.merge("", "example.com", {"ok": "1"})

        store.merge("", "example.com", {"huge": "z" * 1024})

        assert store.load("", "example.com") == {"ok": "1"}


def test_load_bounds_an_oversized_directly_inserted_slot_and_reports_it(tmp_path: Path) -> None:
    """A row planted directly in SQLite (bypassing merge/put) is bounded on load (#1026 P2-2).

    load() must never return more than the slot byte cap, and it must surface
    that bounding happened rather than silently truncating.
    """
    with closing(
        SharedCookieStore(tmp_path / "cookies.db", encryption_key="test-cookie-key", max_slot_bytes=10000)
    ) as writer:
        writer.merge("", "example.com", {"huge": "z" * 1000})

    with closing(
        SharedCookieStore(tmp_path / "cookies.db", encryption_key="test-cookie-key", max_slot_bytes=100)
    ) as store:
        result = store.load("", "example.com")

        assert len(json.dumps(result).encode("utf-8")) <= 100
        assert store.last_load_bounded is True


def test_load_within_budget_does_not_set_bounded_flag(tmp_path: Path) -> None:
    """A slot that fits the budget is returned unchanged, flag unset."""
    with closing(
        SharedCookieStore(tmp_path / "cookies.db", encryption_key="test-cookie-key", max_slot_bytes=1000)
    ) as store:
        store.merge("", "example.com", {"small": "v"})

        result = store.load("", "example.com")

        assert result == {"small": "v"}
        assert store.last_load_bounded is False


def test_encrypted_slot_keeps_the_secret_out_of_db_bytes(tmp_path: Path) -> None:
    """A Set-Cookie secret must never appear verbatim in the DB file bytes (#1531).
    Grepping the raw bytes is the assertion; SQLite stages writes in its WAL, so
    the WAL is checkpointed into the main db before scanning.
    """
    with closing(SharedCookieStore(tmp_path / "cookies.db", encryption_key="test-cookie-key")) as store:
        store.merge("", "example.com", {"session": "SECRET123"})
    conn = sqlite3.connect(tmp_path / "cookies.db")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()

    for suffix in ("", "-wal", "-shm"):
        candidate = tmp_path / f"cookies.db{suffix}"
        if candidate.exists():
            with open(candidate, "rb") as fh:
                assert b"SECRET123" not in fh.read()


def test_write_then_read_same_key_round_trips_exactly(tmp_path: Path) -> None:
    """The write door encrypts and the read door decrypts; same key round-trips."""
    with closing(SharedCookieStore(tmp_path / "cookies.db", encryption_key="test-cookie-key")) as store:
        store.merge("", "example.com", {"session": "SECRET123", "theme": "dark"})

        assert store.load("", "example.com") == {"session": "SECRET123", "theme": "dark"}


def test_write_then_read_different_key_fails_closed(tmp_path: Path) -> None:
    """A rotated key empties the jar AND names the cause, instead of a silent {}."""
    with closing(SharedCookieStore(tmp_path / "cookies.db", encryption_key="key-a")) as store:
        store.merge("", "example.com", {"session": "SECRET123"})

    with closing(SharedCookieStore(tmp_path / "cookies.db", encryption_key="key-b")) as other:
        assert other.load("", "example.com") == {}
        assert other.last_read_rejection == "wrong_key"
        assert other.rejected_reads["wrong_key"] == 1
        assert other.rejected_reads["tampered"] == 0, "a rotation is not tampering"


def test_a_corrupt_row_is_named_and_counted_without_raising(tmp_path: Path) -> None:
    """Garbage in the column is a counted rejection, not a crash in a request."""
    path = tmp_path / "cookies.db"
    _plant_raw_row(path, "not base64 at all!")

    with closing(SharedCookieStore(path, encryption_key="test-cookie-key")) as store:
        assert store.load("", "example.com") == {}
        assert store.last_read_rejection == "corrupt"
        assert store.rejected_reads["corrupt"] == 1


def test_tampered_ciphertext_byte_fails_closed(tmp_path: Path) -> None:
    """A flipped ciphertext byte fails closed: emptied jar, no crash escaping as a 500."""
    path = tmp_path / "cookies.db"
    with closing(SharedCookieStore(path, encryption_key="test-cookie-key")) as store:
        store.merge("", "example.com", {"session": "SECRET123"})

    conn = sqlite3.connect(path)
    row = conn.execute("SELECT payload FROM coordination_cookies WHERE host = ?", ("example.com",)).fetchone()
    frame = bytearray(base64.b64decode(row[0]))
    # The header is version 1 + key id 4 + nonce 16 + tag 32 = 53 bytes.
    frame[53] ^= 0xFF
    conn.execute(
        "UPDATE coordination_cookies SET payload = ? WHERE host = ?",
        (base64.b64encode(bytes(frame)).decode("ascii"), "example.com"),
    )
    conn.commit()
    conn.close()

    with closing(SharedCookieStore(path, encryption_key="test-cookie-key")) as reader:
        assert reader.load("", "example.com") == {}
        assert reader.last_read_rejection == "tampered"
        assert reader.rejected_reads["tampered"] == 1


def test_a_frame_from_another_layout_is_named_corrupt(tmp_path: Path) -> None:
    """The version byte is inside the tag, so a foreign frame fails the MAC.

    Nothing compares the version in front of the tag: flipping it can only make
    the MAC disagree, which is named ``corrupt`` (a foreign layout).
    """
    path = tmp_path / "cookies.db"
    with closing(SharedCookieStore(path, encryption_key="test-cookie-key")) as store:
        store.merge("", "example.com", {"session": "SECRET123"})

    conn = sqlite3.connect(path)
    row = conn.execute("SELECT payload FROM coordination_cookies WHERE host = ?", ("example.com",)).fetchone()
    frame = bytearray(base64.b64decode(row[0]))
    frame[0] = 0x7F
    conn.execute(
        "UPDATE coordination_cookies SET payload = ? WHERE host = ?",
        (base64.b64encode(bytes(frame)).decode("ascii"), "example.com"),
    )
    conn.commit()
    conn.close()

    with closing(SharedCookieStore(path, encryption_key="test-cookie-key")) as reader:
        assert reader.load("", "example.com") == {}
        assert reader.last_read_rejection == "corrupt"
        assert reader.rejected_reads["corrupt"] == 1


def test_the_stored_frame_carries_no_unused_bytes(tmp_path: Path) -> None:
    """Frame length is header + exactly the serialized slot: no decoration (#1531).

    The removed per-row salt was 16 bytes that nothing read; this pins the
    arithmetic so a field that only looks like a defence cannot creep back.
    """
    slot = {"session": "SECRET123"}
    path = tmp_path / "cookies.db"
    with closing(SharedCookieStore(path, encryption_key="test-cookie-key")) as store:
        store.merge("", "example.com", slot)

    conn = sqlite3.connect(path)
    row = conn.execute("SELECT payload FROM coordination_cookies WHERE host = ?", ("example.com",)).fetchone()
    conn.close()

    plaintext_len = len(json.dumps(slot).encode("utf-8"))
    assert len(base64.b64decode(row[0])) == 53 + plaintext_len


def test_merge_without_a_key_succeeds_unpersisted_and_counts_the_refusal(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """An unconfigured key costs the cookie, never the request: no raise, no row (#1531)."""
    with closing(SharedCookieStore(tmp_path / "cookies.db")) as store:
        with caplog.at_level(logging.WARNING):
            store.merge("", "example.com", {"session": "SECRET123"})
            store.merge("", "example.com", {"theme": "dark"})

        assert store.load("", "example.com") == {}
        assert store.refused_writes == 2
        assert type(store.last_refusal) is CookiePersistenceRefused

    warned = [record for record in caplog.records if "cookie persistence refused" in record.getMessage()]
    assert len(warned) == 1, "the refusal warns once per store, not once per merge"


def test_every_refused_write_reaches_the_observer_not_only_the_first(tmp_path: Path) -> None:
    """The callback is a per-write counter, not a once-per-store alarm.

    A store that only signalled the first loss would report 1 for two lost cookies,
    which is the same silently-undercounted shape the gauge exists to expose.
    """
    seen: list[int] = []
    with closing(
        SharedCookieStore(tmp_path / "cookies.db", on_refused_write=lambda: seen.append(1))
    ) as store:
        store.merge("", "example.com", {"session": "SECRET123"})
        store.merge("", "example.com", {"theme": "dark"})

        assert store.refused_writes == 2
        assert len(seen) == 2, seen


def test_a_keyed_store_never_calls_the_observer(tmp_path: Path) -> None:
    """The quiet half: a successful write must not signal a loss."""
    seen: list[int] = []
    with closing(
        SharedCookieStore(
            tmp_path / "cookies.db",
            encryption_key="test-cookie-key",
            on_refused_write=lambda: seen.append(1),
        )
    ) as store:
        store.merge("", "example.com", {"session": "SECRET123"})

        assert store.refused_writes == 0
        assert seen == []


def test_the_second_ingest_door_refuses_identically_and_a_keyed_store_does_not(
    tmp_path: Path,
) -> None:
    """``put`` refuses like ``merge``; a keyed store records no refusal at all.

    Both directions are pinned: the guard must name the refusal type exactly, and
    it must stay quiet on the healthy path (a guard that fires on success is hollow).
    """
    with closing(SharedCookieStore(tmp_path / "cookies.db")) as store:
        store.put("", "example.com", {"session": "SECRET123"})

        assert store.load("", "example.com") == {}
        assert store.refused_writes == 1
        assert type(store.last_refusal) is CookiePersistenceRefused

    with closing(SharedCookieStore(tmp_path / "cookies.db", encryption_key="test-cookie-key")) as keyed:
        keyed.put("", "example.com", {"session": "SECRET123"})

        assert keyed.load("", "example.com") == {"session": "SECRET123"}
        assert keyed.refused_writes == 0
        assert keyed.last_refusal is None


def _plant_raw_row(path: Path, payload: object, host: str = "example.com") -> None:
    """Build the schema with a real store, then write one row behind its back."""
    with closing(SharedCookieStore(path)):
        pass
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(
            "INSERT INTO coordination_cookies (namespace, host, payload, touched_at) VALUES (?, ?, ?, ?)",
            ("", host, payload, 1000.0),
        )
        conn.commit()


def test_legacy_plaintext_row_is_re_sealed_once_and_keeps_its_contents(tmp_path: Path) -> None:
    """A plaintext row from before encryption reads through, then is sealed exactly once."""
    path = tmp_path / "cookies.db"
    _plant_raw_row(path, '{"session": "SECRET123"}')

    with closing(SharedCookieStore(path, encryption_key="test-cookie-key")) as store:
        assert store.load("", "example.com") == {"session": "SECRET123"}
        assert store.last_read_rejection == "legacy"
        assert store.migrate_legacy_slots() == 1
        assert store.migrate_legacy_slots() == 0, "a second pass must find nothing to rewrite"
        assert store.load("", "example.com") == {"session": "SECRET123"}

    with closing(sqlite3.connect(path)) as conn:
        sealed = conn.execute(
            "SELECT payload FROM coordination_cookies WHERE host = ?", ("example.com",)
        ).fetchone()
    assert not sealed[0].startswith("{"), "the row must no longer be plaintext at rest"


def test_legacy_plaintext_row_without_a_key_reads_empty(tmp_path: Path) -> None:
    """With no key the plaintext row is unreadable by design; it is counted, not crashed."""
    path = tmp_path / "cookies.db"
    _plant_raw_row(path, '{"session": "SECRET123"}')

    with closing(SharedCookieStore(path)) as store:
        assert store.load("", "example.com") == {}
        assert store.last_read_rejection == "legacy"
        assert store.migrate_legacy_slots() == 0


def test_a_nonfinite_legacy_slot_is_counted_corrupt(tmp_path: Path) -> None:
    """Kills the mutant that reads the legacy payload without the JSON door:
    Infinity would surface as the string 'inf' instead of a counted corruption."""
    path = tmp_path / "cookies.db"
    _plant_raw_row(path, '{"session": Infinity}')

    with closing(SharedCookieStore(path, encryption_key="test-cookie-key")) as store:
        assert store.load("", "example.com") == {}
        assert store.last_read_rejection == "corrupt"
        assert store.rejected_reads["corrupt"] == 1


@pytest.mark.parametrize("payload", [42, b"\x00\xff"], ids=["number-text", "blob"])
def test_a_non_text_cookie_payload_costs_one_slot_not_the_namespace(tmp_path: Path, payload: object) -> None:
    """Kills the mutant that crashes on a blob payload instead of costing one slot."""
    path = tmp_path / "cookies.db"
    with closing(SharedCookieStore(path, encryption_key="test-cookie-key")) as writer:
        writer.merge("", "good.example", {"sid": "ok"})
    _plant_raw_row(path, payload, host="corrupt.example")

    with closing(SharedCookieStore(path, encryption_key="test-cookie-key")) as reader:
        slots = reader.slots_for_namespace("")
        assert slots == {"good.example": {"sid": "ok"}, "corrupt.example": {}}
        assert reader.rejected_reads["corrupt"] == 1
        assert reader.load("", "corrupt.example") == {}
