"""Rotation generates the caller secret at the storage door."""

from __future__ import annotations

import inspect

from crawlutron.storage.caller_key_store import CallerKeyStore


def test_rotation_returns_a_generated_secret_that_verifies(tmp_path):
    """The store generates a fresh secret under the same key id and hands it once."""
    store = CallerKeyStore(tmp_path / "keys.db")
    issued = store.issue_key("agent-a")
    try:
        rotated = store.rotate_key(issued.key_id)
        assert rotated is not None
        assert rotated != issued.secret
        assert rotated.startswith(f"ck_{issued.key_id[4:]}.")
        assert store.verify_key(rotated) is not None
        assert store.verify_key(issued.secret) is not None
    finally:
        store.close()


def test_rotation_exposes_no_external_key_parameter(tmp_path):
    """Caller-chosen key material has no parameter at the rotation door."""
    store = CallerKeyStore(tmp_path / "keys.db")
    try:
        assert list(inspect.signature(store.rotate_key).parameters) == ["key_id"]
    finally:
        store.close()
