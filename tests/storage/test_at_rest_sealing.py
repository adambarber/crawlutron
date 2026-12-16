"""The cookie cipher's row binding and the one-time seal over its plaintext era.

The slot context is authenticated, so a frame moved to another slot is refused;
after the seal, a plaintext row is refused by name instead of read.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from crawlutron.storage.coordination_cookies import SharedCookieStore

KEY = "test-cookie-key"
OLD_VERSION = b"\x02"


def _table(path: Path) -> None:
    """Create the schema without keeping a store open."""
    with closing(SharedCookieStore(path)):
        pass


def _plant(path: Path, namespace: str, host: str, payload: str) -> None:
    """One stored row, written behind the store's back: this is the attacker's column."""
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO coordination_cookies (namespace, host, payload, touched_at)"
            " VALUES (?, ?, ?, ?)",
            (namespace, host, payload, 1000.0),
        )
        conn.commit()


def _stored(path: Path, namespace: str, host: str) -> str:
    with closing(sqlite3.connect(path)) as conn:
        row = conn.execute(
            "SELECT payload FROM coordination_cookies WHERE namespace = ? AND host = ?",
            (namespace, host),
        ).fetchone()
    assert row is not None
    return str(row[0])


def _pre_aad_frame(key: str, payload: str) -> str:
    """One frame exactly as the pre-binding cipher wrote it: the compatibility seed."""
    material = hashlib.pbkdf2_hmac("sha256", key.encode(), b"crawlutron-cookie-v1", 100_000, dklen=64)
    enc_key, mac_key = material[:32], material[32:]
    nonce = os.urandom(16)
    plaintext = payload.encode()
    keystream = b"".join(
        hmac.new(enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        for counter in range((len(plaintext) + 31) // 32)
    )[: len(plaintext)]
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, keystream, strict=True))
    kid = hmac.new(mac_key, b"crawlutron-cookie-kid", hashlib.sha256).digest()[:4]
    tag = hmac.new(mac_key, OLD_VERSION + kid + nonce + ciphertext, hashlib.sha256).digest()
    return base64.b64encode(OLD_VERSION + kid + nonce + tag + ciphertext).decode("ascii")


def test_a_transplanted_ciphertext_is_refused_under_its_new_slot(tmp_path: Path) -> None:
    """A payload authenticated for one slot must not decrypt under another."""
    path = tmp_path / "cookies.db"
    with closing(SharedCookieStore(path, encryption_key=KEY)) as store:
        store.merge("tenant-a", "example.com", {"session": "SECRET123"})
        _plant(path, "tenant-b", "example.com", _stored(path, "tenant-a", "example.com"))

        assert store.load("tenant-a", "example.com") == {"session": "SECRET123"}
        assert store.load("tenant-b", "example.com") == {}
        assert store.last_read_rejection == "tampered", "a moved row was not named tampered"


def _sealed_store(path: Path) -> SharedCookieStore:
    """A store whose one-time seal has run: the plaintext era is over for it."""
    store = SharedCookieStore(path, encryption_key=KEY)
    assert store.migrate_legacy_slots() == 0
    return store


def test_a_plaintext_row_is_refused_once_the_seal_has_run(tmp_path: Path) -> None:
    """After the seal an injected plaintext row is refused by name, never read."""
    path = tmp_path / "cookies.db"
    _table(path)
    with closing(_sealed_store(path)) as store:
        _plant(path, "", "example.com", '{"session": "INJECTED"}')

        assert store.load("", "example.com") == {}
        assert store.last_read_rejection == "sealed", "a post-seal plaintext row was re-admitted"


def test_the_seal_persists_across_store_instances(tmp_path: Path) -> None:
    """The stored seal keeps the pass one-shot: a fresh process migrates nothing and refuses plaintext."""
    path = tmp_path / "cookies.db"
    with closing(SharedCookieStore(path, encryption_key=KEY)) as store:
        assert store.migrate_legacy_slots() == 0
    _plant(path, "", "example.com", '{"session": "INJECTED"}')

    with closing(SharedCookieStore(path, encryption_key=KEY)) as reopened:
        assert reopened.migrate_legacy_slots() == 0, "a sealed store must not re-run the pass"
        assert reopened.load("", "example.com") == {}
        assert reopened.last_read_rejection == "sealed"


def test_a_valid_slot_still_decrypts_after_the_seal(tmp_path: Path) -> None:
    """The quiet half: sealing retires plaintext, not the live encrypted rows."""
    with closing(SharedCookieStore(tmp_path / "cookies.db", encryption_key=KEY)) as store:
        store.merge("", "example.com", {"session": "SECRET123"})
        assert store.migrate_legacy_slots() == 0

        assert store.load("", "example.com") == {"session": "SECRET123"}
        assert store.last_read_rejection is None


def test_a_pre_binding_frame_reads_once_and_is_then_sealed(tmp_path: Path) -> None:
    """A frame from before the context binding is one more pre-seal shape."""
    path = tmp_path / "cookies.db"
    _table(path)
    _plant(path, "", "example.com", _pre_aad_frame(KEY, '{"session": "SECRET123"}'))
    with closing(SharedCookieStore(path, encryption_key=KEY)) as store:
        assert store.load("", "example.com") == {"session": "SECRET123"}
        assert store.last_read_rejection == "unbound"
        assert store.migrate_legacy_slots() == 1
        assert not _stored(path, "", "example.com").startswith("{")

    _plant(path, "", "example.com", _pre_aad_frame(KEY, '{"session": "INJECTED"}'))
    with closing(SharedCookieStore(path, encryption_key=KEY)) as reader:
        assert reader.migrate_legacy_slots() == 0, "a sealed store must not re-run the pass"
        assert reader.load("", "example.com") == {}
        assert reader.last_read_rejection == "sealed"


def _sealed_database(path: Path) -> None:
    """A store that has run its seal, so the marker exists on disk."""
    with closing(SharedCookieStore(path, encryption_key=KEY)) as store:
        assert store.migrate_legacy_slots() == 0


def _sealed_with_planted_row(path: Path) -> None:
    """The sealed store on disk, plus one plaintext row injected behind its back."""
    _sealed_database(path)
    _plant(path, "", "example.com", '{"session": "INJECTED"}')


def test_a_fresh_store_refuses_an_injected_row_once_a_seal_exists(tmp_path: Path) -> None:
    """F1: the seal is adopted from the store, not only remembered by the process that wrote it."""
    path = tmp_path / "cookies.db"
    _sealed_with_planted_row(path)

    with closing(SharedCookieStore(path, encryption_key=KEY)) as fresh:
        assert fresh.load("", "example.com") == {}
        assert fresh.last_read_rejection == "sealed"


def test_a_fresh_store_does_not_merge_an_injected_row(tmp_path: Path) -> None:
    """F1: the write path adopts the seal inside its own transaction."""
    path = tmp_path / "cookies.db"
    _sealed_with_planted_row(path)

    with closing(SharedCookieStore(path, encryption_key=KEY)) as fresh:
        fresh.merge("", "example.com", {"theme": "dark"})

        assert fresh.load("", "example.com") == {"theme": "dark"}


def test_a_fresh_store_keeps_has_cookies_quiet_for_an_injected_row(tmp_path: Path) -> None:
    """F1: the read-transaction context adopts the seal inside its snapshot."""
    path = tmp_path / "cookies.db"
    _sealed_with_planted_row(path)

    with closing(SharedCookieStore(path, encryption_key=KEY)) as fresh:
        assert fresh.has_cookies() is False


def test_a_deleted_seal_never_re_admits_a_planted_row(tmp_path: Path) -> None:
    """F2: the marker's absence under encrypted rows closes the era, never re-opens it."""
    path = tmp_path / "cookies.db"
    with closing(SharedCookieStore(path, encryption_key=KEY)) as store:
        store.merge("tenant-live", "example.com", {"session": "LIVE"})
        store.merge("tenant-planted", "example.com", {"session": "LIVE"})
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("DELETE FROM cookie_seal")
        conn.execute(
            "UPDATE coordination_cookies SET payload = ? WHERE namespace = ?",
            ('{"session": "INJECTED"}', "tenant-planted"),
        )
        conn.commit()

    with closing(SharedCookieStore(path, encryption_key=KEY)) as reopened:
        assert reopened.migrate_legacy_slots() == 0, "a missing seal under encrypted rows must not re-seal"

        assert reopened.load("tenant-planted", "example.com") == {}
        assert reopened.last_read_rejection == "sealed"
