"""The watch store's webhook target at rest: sealed, bound, never verbatim.

The delivery URL is a credential, so the column holds ciphertext while every
projection stays redacted; the one-time seal retires the plaintext era.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Generator
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

from crawlutron.models.watch_state import WatchState
from crawlutron.models.webhook_target import WebhookTarget
from crawlutron.storage.watch_store import WatchStore
from crawlutron.storage.watch_webhook_vault import WebhookTargetRefused
from safe_url.host_policy import HostPolicy
from tests._policy_factories import canonical

KEY = "test-watch-key"
TARGET = "https://receiver.example/hook/SECRETPATHTOKEN"
NOW = 1_000_000.0
INTERVAL = 3600


def _target(url: str = TARGET) -> WebhookTarget:
    return WebhookTarget.admit(url, host_policy=HostPolicy.unrestricted())


def _create(store: WatchStore, *, url: str = "https://example.com/feed.xml", webhook: str | None = TARGET):
    return store.create(
        canonical(url),
        interval_seconds=INTERVAL,
        now=NOW,
        webhook_url=None if webhook is None else _target(webhook),
    )


def _state(store: WatchStore, watch_id: str) -> WatchState:
    """The row's state, asserted present: a missing row is the failure, not a skip."""
    state = store.get(watch_id)
    assert state is not None
    return state


def _stored(path: Path, watch_id: str) -> object:
    with closing(sqlite3.connect(path)) as conn:
        row = conn.execute("SELECT webhook_url FROM watches WHERE watch_id = ?", (watch_id,)).fetchone()
    assert row is not None
    return row[0]


def _seal_row(path: Path) -> tuple[object, ...] | None:
    """Read the one marker row so a pending or stamped watch seal can be asserted."""
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("SELECT sealed_at FROM watch_seal").fetchone()


def _assert_refused(path: Path, watch_id: str, *, migrate: bool = False, message: str = "") -> None:
    """Reopen the store and assert the target is withheld as sealed."""
    with _reopened(path) as fresh:
        if migrate:
            assert fresh.migrate_plaintext_webhooks() == 0, message
        assert _state(fresh, watch_id).webhook_url is None
        assert fresh.last_read_rejection == "sealed"


def _delete_seal_and_plant_target(path: Path, watch_id: str, value: str) -> None:
    """Delete the marker row and write one plaintext target behind the store's back."""
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("DELETE FROM watch_seal")
        conn.execute("UPDATE watches SET webhook_url = ? WHERE watch_id = ?", (value, watch_id))
        conn.commit()


def _poll_only_with_deleted_seal(path: Path) -> str:
    """A sealed poll-only store whose marker was deleted and plaintext target planted."""
    watch_id = _sealed_watch_store(path)
    _delete_seal_and_plant_target(path, watch_id, TARGET)
    return watch_id


def _live_and_poll_store(path: Path) -> str:
    """One encrypted target plus one poll-only row whose id names the planting slot."""
    with closing(WatchStore(path, encryption_key=KEY)) as store:
        _create(store, url="https://example.com/live")
        return _poll_watch(store)


def _plant(path: Path, watch_id: str, value: str) -> None:
    """Write the column behind the store's back: the database-writer threat."""
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("UPDATE watches SET webhook_url = ? WHERE watch_id = ?", (value, watch_id))
        conn.commit()


def test_the_stored_target_carries_no_plaintext_url(tmp_path: Path) -> None:
    """At rest the whole URL is ciphertext, path token included."""
    path = tmp_path / "watches.db"
    with closing(WatchStore(path, encryption_key=KEY)) as store:
        state = _create(store)

    stored = str(_stored(path, state.watch_id))
    assert stored != TARGET
    for fragment in (TARGET, "SECRETPATHTOKEN", "receiver.example"):
        assert fragment not in stored, f"the stored target still carries {fragment!r}"


def test_a_valid_target_round_trips_across_the_seal(tmp_path: Path) -> None:
    """The quiet half: sealing retires plaintext, not the live encrypted targets."""
    with closing(WatchStore(tmp_path / "watches.db", encryption_key=KEY)) as store:
        state = _create(store)
        assert store.migrate_plaintext_webhooks() == 0

        reloaded = store.get(state.watch_id)
        assert reloaded is not None
        assert reloaded.webhook_url == TARGET
        assert reloaded.delivery_url() == TARGET


def test_the_projection_stays_redacted(tmp_path: Path) -> None:
    """In memory the raw URL exists, but every projection of it masks the path."""
    with closing(WatchStore(tmp_path / "watches.db", encryption_key=KEY)) as store:
        state = _create(store)

        projected = state.model_dump()["webhook_url"]
        assert projected is not None
        assert "SECRETPATHTOKEN" not in projected
        assert state.delivery_url() == TARGET


def _poll_watch(store: WatchStore) -> str:
    """One poll-only watch row; its id names the row for out-of-band writes."""
    return _create(store, webhook=None).watch_id


def test_a_plaintext_row_from_the_old_code_reads_then_is_sealed(tmp_path: Path) -> None:
    """A pre-encryption row reads before the seal and is refused by name after it."""
    path = tmp_path / "watches.db"
    with closing(WatchStore(path, encryption_key=KEY)) as store:
        watch_id = _poll_watch(store)
        _plant(path, watch_id, TARGET)

        assert _state(store, watch_id).webhook_url == TARGET
        assert store.last_read_rejection == "legacy"
        assert store.migrate_plaintext_webhooks() == 1

        _plant(path, watch_id, "https://receiver.example/hook/INJECTED")
        assert _state(store, watch_id).webhook_url is None
        assert store.last_read_rejection == "sealed"


def test_the_seal_persists_across_store_instances(tmp_path: Path) -> None:
    """The stored seal keeps the pass one-shot: a fresh process migrates nothing and refuses plaintext."""
    path = tmp_path / "watches.db"
    watch_id = _sealed_with_planted_target(path)

    with _reopened(path) as reopened:
        assert reopened.migrate_plaintext_webhooks() == 0, "a sealed store must not re-run the pass"
        assert _state(reopened, watch_id).webhook_url is None
        assert reopened.last_read_rejection == "sealed"


def test_an_unkeyed_store_refuses_a_webhook_by_name(tmp_path: Path) -> None:
    """No key means no target persisted: the credential is refused, the poll watch still works."""
    with closing(WatchStore(tmp_path / "watches.db")) as store:
        with pytest.raises(WebhookTargetRefused, match="CRAWLUTRON_COOKIE_ENCRYPTION_KEY"):
            _create(store)

        poll_only = _create(store, webhook=None)
        assert _state(store, poll_only.watch_id).webhook_url is None


def test_a_transplanted_target_is_refused_on_its_new_row(tmp_path: Path) -> None:
    """A target authenticated for one watch must not decrypt under another."""
    path = tmp_path / "watches.db"
    with closing(WatchStore(path, encryption_key=KEY)) as store:
        first = _create(store, url="https://example.com/a")
        second = _create(store, url="https://example.com/b")
        _plant(path, second.watch_id, str(_stored(path, first.watch_id)))

        assert _state(store, second.watch_id).webhook_url is None
        assert store.last_read_rejection == "tampered"
        assert _state(store, first.watch_id).webhook_url == TARGET


def _sealed_watch_store(path: Path) -> str:
    """A store that has run its seal, plus one poll-only row to plant on."""
    with closing(WatchStore(path, encryption_key=KEY)) as store:
        watch_id = _poll_watch(store)
        assert store.migrate_plaintext_webhooks() == 0
    return watch_id


def _sealed_with_planted_target(path: Path) -> str:
    """The sealed store on disk, plus one plaintext target injected behind its back."""
    watch_id = _sealed_watch_store(path)
    _plant(path, watch_id, TARGET)
    return watch_id


@contextmanager
def _reopened(path: Path) -> Generator[WatchStore, None, None]:
    """A second store over the same database, as a fresh process would build it."""
    with closing(WatchStore(path, encryption_key=KEY)) as store:
        yield store


def test_a_fresh_store_refuses_an_injected_target_once_a_seal_exists(tmp_path: Path) -> None:
    """F1: the seal is adopted from the store, not only remembered by the process that wrote it."""
    path = tmp_path / "watches.db"
    _sealed_with_planted_target(path)

    with _reopened(path) as fresh:
        assert fresh.list_watches()[0].webhook_url is None
        assert fresh.last_read_rejection == "sealed"


def test_a_deleted_seal_never_re_admits_a_planted_target(tmp_path: Path) -> None:
    """F2: the marker's absence under encrypted rows closes the era, never re-opens it."""
    path = tmp_path / "watches.db"
    with closing(WatchStore(path, encryption_key=KEY)) as store:
        _create(store, url="https://example.com/live")
        planted = _create(store, url="https://example.com/planted")
    _delete_seal_and_plant_target(path, planted.watch_id, TARGET)
    _assert_refused(
        path,
        planted.watch_id,
        migrate=True,
        message="a missing seal under encrypted rows must not re-seal",
    )


def test_a_first_migrate_over_encrypted_rows_records_the_seal(tmp_path: Path) -> None:
    """A fresh boot over rows current code already encrypted seals the era, not refuses it."""
    path = tmp_path / "watches.db"
    with closing(WatchStore(path, encryption_key=KEY)) as store:
        state = _create(store)

    with _reopened(path) as first:
        assert first.migrate_plaintext_webhooks() == 0
    seal = _seal_row(path)
    assert seal is not None and seal[0] is not None, (
        "watch first migrate over encrypted rows left no seal row"
    )

    _plant(path, state.watch_id, "https://receiver.example/hook/INJECTED")
    _assert_refused(path, state.watch_id)


def test_a_fresh_read_without_migrate_refuses_plaintext_after_seal_deletion(tmp_path: Path) -> None:
    """F2: a deleted marker closes the era for a non-migrating fresh reader too."""
    path = tmp_path / "watches.db"
    with closing(WatchStore(path, encryption_key=KEY)) as store:
        state = _create(store)
        assert store.migrate_plaintext_webhooks() == 0
    _delete_seal_and_plant_target(path, state.watch_id, "https://receiver.example/hook/INJECTED")

    _assert_refused(path, state.watch_id)


def test_a_poll_only_store_with_a_deleted_seal_never_re_adopts_an_injected_target(tmp_path: Path) -> None:
    """F2: a poll-only store's deleted marker is refused, never re-sealed over an injection."""
    path = tmp_path / "watches.db"
    watch_id = _poll_only_with_deleted_seal(path)

    _assert_refused(path, watch_id, migrate=True, message="a missing marker must not be re-adopted")


def test_a_poll_only_store_with_a_deleted_seal_refuses_plaintext_without_migrate(tmp_path: Path) -> None:
    """F2: a missing marker refuses plaintext even with no encrypted target and no migrate."""
    path = tmp_path / "watches.db"
    watch_id = _poll_only_with_deleted_seal(path)

    _assert_refused(path, watch_id)


def test_plaintext_is_refused_before_migrate_once_the_store_holds_encrypted_rows(tmp_path: Path) -> None:
    """No legacy fallback on a non-migrating read while the store holds encrypted targets."""
    path = tmp_path / "watches.db"
    planted = _live_and_poll_store(path)
    _plant(path, planted, "https://receiver.example/hook/INJECTED")

    _assert_refused(path, planted)
