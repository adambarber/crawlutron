"""verify_key must refuse a credential whose stored salt$hash it cannot parse."""

import sqlite3
from contextlib import closing

import pytest
from pydantic import ValidationError

from crawlutron.storage.caller_key_store import CallerKeyStore

#: One row corruption per case: a value the wire model cannot build from. SQLite
#: column affinity rewrites a numeric text, so each case is chosen to survive it.
_CORRUPTIONS: tuple[tuple[str, str], ...] = (
    ("UPDATE caller_keys SET max_pages = 1.5 WHERE key_id = ?", "pages_real"),
    ("UPDATE caller_keys SET max_pages = x'05' WHERE key_id = ?", "pages_blob"),
    ("UPDATE caller_keys SET max_concurrency = 'many' WHERE key_id = ?", "concurrency_text"),
    ("UPDATE caller_keys SET created_at = 'not-a-stamp' WHERE key_id = ?", "created_at_text"),
    ("UPDATE caller_keys SET previous_rotated_at = 'x' WHERE key_id = ?", "rotated_at_text"),
)


def test_a_non_hex_salt_in_the_stored_hash_fails_closed(tmp_path):
    """A corrupted salt half cannot be derived: verify returns None, not ValueError."""
    store = CallerKeyStore(tmp_path / "keys.db")
    issued = store.issue_key("agent-alpha")
    record = store.get_for_id(issued.key_id)
    assert record is not None
    digest = record.key_hash.partition("$")[2]
    with closing(sqlite3.connect(tmp_path / "keys.db")) as conn:
        conn.execute(
            "UPDATE caller_keys SET key_hash = ? WHERE key_id = ?",
            (f"zz-top${digest}", issued.key_id),
        )
        conn.commit()
    assert store.verify_key(issued.secret) is None


def test_a_non_hex_digest_in_the_stored_hash_fails_closed(tmp_path):
    """The digest half is only compared: bad hex there is a plain miss, never a raise."""
    store = CallerKeyStore(tmp_path / "keys.db")
    issued = store.issue_key("agent-beta")
    record = store.get_for_id(issued.key_id)
    assert record is not None
    salt = record.key_hash.partition("$")[0]
    raw = sqlite3.connect(tmp_path / "keys.db")
    try:
        raw.execute("UPDATE caller_keys SET key_hash = ? WHERE key_id = ?", (f"{salt}$nope", issued.key_id))
        raw.commit()
    finally:
        raw.close()
    assert store.verify_key(issued.secret) is None


def test_a_stored_hash_without_a_separator_fails_closed(tmp_path):
    """No ``$`` means no digest half to compare against: fail closed."""
    store = CallerKeyStore(tmp_path / "keys.db")
    issued = store.issue_key("agent-gamma")
    record = store.get_for_id(issued.key_id)
    assert record is not None
    bare = record.key_hash.partition("$")[0]
    conn = sqlite3.connect(tmp_path / "keys.db")
    try:
        conn.execute("UPDATE caller_keys SET key_hash = ? WHERE key_id = ?", (bare, issued.key_id))
        conn.commit()
    finally:
        conn.close()
    assert store.verify_key(issued.secret) is None


def test_an_empty_stored_hash_fails_closed(tmp_path):
    """A blank column has no salt to derive with: the door stays shut."""
    store = CallerKeyStore(tmp_path / "keys.db")
    issued = store.issue_key("agent-delta")
    with closing(sqlite3.connect(tmp_path / "keys.db")) as conn:
        conn.execute("UPDATE caller_keys SET key_hash = '' WHERE key_id = ?", (issued.key_id,))
        conn.commit()
    assert store.verify_key(issued.secret) is None


def test_an_odd_length_salt_hex_fails_closed(tmp_path):
    """``abc`` is an odd number of hex digits: fromhex rejects it, verify refuses."""
    store = CallerKeyStore(tmp_path / "keys.db")
    issued = store.issue_key("agent-epsilon")
    with closing(sqlite3.connect(tmp_path / "keys.db")) as conn:
        row = conn.execute("SELECT key_hash FROM caller_keys WHERE key_id = ?", (issued.key_id,)).fetchone()
        assert row is not None
        digest = row[0].partition("$")[2]
        conn.execute("UPDATE caller_keys SET key_hash = ? WHERE key_id = ?", (f"abc${digest}", issued.key_id))
        conn.commit()
    assert store.verify_key(issued.secret) is None


def test_a_negative_stored_quota_never_raises_at_the_read_edge(tmp_path):
    """The write edge refuses a negative quota, so a row carrying one is corruption:
    verify_key repairs it to the unbounded 0 instead of raising inside the auth edge."""
    with closing(CallerKeyStore(tmp_path / "keys.db")) as store:
        issued = store.issue_key("agent-iota")
        with closing(sqlite3.connect(tmp_path / "keys.db")) as conn:
            conn.execute(
                "UPDATE caller_keys SET max_pages = -5, max_concurrency = -2 WHERE key_id = ?",
                (issued.key_id,),
            )
            conn.commit()
        try:
            record = store.verify_key(issued.secret)
        except ValidationError as exc:  # the auth edge must never raise on a corrupt row
            raise AssertionError(f"a negative stored quota reached the wire model: {exc}") from None
        assert record is not None
        assert (record.max_pages, record.max_concurrency) == (0, 0)
        fetched = store.get_for_id(issued.key_id)
        assert fetched is not None
        assert (fetched.max_pages, fetched.max_concurrency) == (0, 0)


@pytest.mark.parametrize(("statement", "_case"), _CORRUPTIONS, ids=[case for _sql, case in _CORRUPTIONS])
def test_a_row_the_wire_model_cannot_build_is_refused_not_raised(tmp_path, statement, _case):
    """Corruption the hash parser cannot see must still fail closed, never 500."""
    with closing(CallerKeyStore(tmp_path / "keys.db")) as store:
        issued = store.issue_key("agent-kappa")
        with closing(sqlite3.connect(tmp_path / "keys.db")) as conn:
            conn.execute(statement, (issued.key_id,))
            conn.commit()
        assert store.verify_key(issued.secret) is None
        assert store.get_for_id(issued.key_id) is None
        assert store.list_keys() == []


def test_a_corrupt_row_does_not_hide_a_healthy_sibling(tmp_path):
    """list_keys skips the unbootable row only: inventory is never emptied by one."""
    with closing(CallerKeyStore(tmp_path / "keys.db")) as store:
        corrupt = store.issue_key("agent-corrupt")
        healthy = store.issue_key("agent-healthy")
        with closing(sqlite3.connect(tmp_path / "keys.db")) as conn:
            conn.execute(
                "UPDATE caller_keys SET created_at = 'not-a-stamp' WHERE key_id = ?", (corrupt.key_id,)
            )
            conn.commit()
        assert [record.key_id for record in store.list_keys()] == [healthy.key_id]
        assert store.verify_key(healthy.secret) is not None


def test_a_well_formed_row_still_verifies(tmp_path):
    """No regression: a clean salt$hash column round-trips through verify_key."""
    store = CallerKeyStore(tmp_path / "keys.db")
    issued = store.issue_key("agent-zeta")
    record = store.verify_key(issued.secret)
    assert record is not None
    assert record.key_id == issued.key_id


def test_a_corrupted_previous_hash_fails_closed_in_the_grace_window(tmp_path):
    """Rotation parked the old hash in previous_hash; corrupting it refuses the old secret."""
    store = CallerKeyStore(tmp_path / "keys.db")
    issued = store.issue_key("agent-eta")
    new_secret = store.rotate_key(issued.key_id)
    assert new_secret is not None
    conn = sqlite3.connect(tmp_path / "keys.db")
    try:
        conn.execute("UPDATE caller_keys SET previous_hash = ? WHERE key_id = ?", ("garbage", issued.key_id))
        conn.commit()
    finally:
        conn.close()
    assert store.verify_key(issued.secret) is None
    assert store.verify_key(new_secret) is not None


def test_a_corrupted_row_still_burns_exactly_one_derivation(tmp_path):
    """Timing stays locked: a malformed stored hash costs one PBKDF2, like any miss."""
    from crawlutron.storage import caller_key_store

    store = CallerKeyStore(tmp_path / "keys.db")
    issued = store.issue_key("agent-theta")
    with closing(sqlite3.connect(tmp_path / "keys.db")) as conn:
        conn.execute("UPDATE caller_keys SET key_hash = ? WHERE key_id = ?", ("zzz-not-hex$", issued.key_id))
        conn.commit()
    before = caller_key_store.pbkdf2_calls
    assert store.verify_key(issued.secret) is None
    assert caller_key_store.pbkdf2_calls - before == 1
