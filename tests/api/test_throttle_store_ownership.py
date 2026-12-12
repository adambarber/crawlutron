"""Shared-store ownership survives a failing close: nothing is dropped before it closes (#1135)."""

from __future__ import annotations

from pathlib import Path

import pytest

from crawlutron.runtime import process_state
from crawlutron.storage.coordination_throttle_store import CoordinationThrottleStore
from crawlutron_rest.api.throttle import Throttle

#: The process-state owner the throttle's shared-store registry registers under.
_OWNER = "crawlutron_rest.api.throttle-shared-db"


class _RecordingThrottle(Throttle):
    """A real Throttle that records every unbind attempt and may raise one armed failure."""

    def __init__(
        self,
        db_path: Path,
        label: str,
        attempts: list[str],
        failure: BaseException | None = None,
    ) -> None:
        super().__init__(shared_db_path=db_path)
        self.label = label
        self.unbind_attempts = 0
        self._attempts = attempts
        self._failure = failure

    def unbind_shared_db(self) -> None:
        self.unbind_attempts += 1
        self._attempts.append(self.label)
        failure, self._failure = self._failure, None
        if failure is not None:
            raise failure
        super().unbind_shared_db()


def _leave_none_bound(*throttles: _RecordingThrottle) -> None:
    """Release every still-bound store so a failed assertion cannot pollute the registry."""
    for throttle in throttles:
        throttle._failure = None
        if throttle.shared:
            throttle.unbind_shared_db()


def test_one_failing_close_cannot_orphan_the_rest(tmp_path: Path) -> None:
    """Kills the clear-then-sweep and break-on-error mutants: every bound store is attempted."""
    attempts: list[str] = []
    throttles = [
        _RecordingThrottle(tmp_path / f"{label}.db", label, attempts, RuntimeError(f"{label}-close"))
        for label in ("first", "second", "third")
    ]
    try:
        with pytest.raises(RuntimeError):
            process_state.reset_all_process_state()
        assert sorted(attempts) == ["first", "second", "third"], (
            "a raising close abandoned the stores after it"
        )
        assert all(throttle.shared for throttle in throttles), "a failed store was detached before its close"
        assert process_state.owner_has_state(_OWNER), "the probe certified a reset that failed"
        process_state.reset_all_process_state()
        assert not any(throttle.shared for throttle in throttles)
        assert not process_state.owner_has_state(_OWNER)
    finally:
        _leave_none_bound(*throttles)


def test_a_failed_store_close_leaves_it_attached_and_owned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills the close-after-drop mutant: the store is owned until its close returns."""
    throttle = Throttle(shared_db_path=tmp_path / "bound.db")
    real_close = CoordinationThrottleStore.close
    closes: list[int] = []

    def _flaky_close(store: CoordinationThrottleStore) -> None:
        closes.append(1)
        if len(closes) == 1:
            raise RuntimeError("planted store-close failure")
        real_close(store)

    monkeypatch.setattr(CoordinationThrottleStore, "close", _flaky_close)
    try:
        with pytest.raises(RuntimeError):
            throttle.unbind_shared_db()
        assert throttle.shared, "the store was detached before its close succeeded"
        assert process_state.owner_has_state(_OWNER), "ownership was dropped before the close succeeded"
        throttle.unbind_shared_db()
        assert len(closes) == 2, "the retry never reached the store's close"
        assert not throttle.shared
    finally:
        monkeypatch.undo()
        throttle.unbind_shared_db()


def test_the_first_failure_is_the_one_reported(tmp_path: Path) -> None:
    """Kills the last-error-wins mutant: the FIRST failure encountered is the one re-raised."""
    attempts: list[str] = []
    first = _RecordingThrottle(tmp_path / "first.db", "first", attempts, RuntimeError("first-close"))
    second = _RecordingThrottle(tmp_path / "second.db", "second", attempts, RuntimeError("second-close"))
    try:
        with pytest.raises(RuntimeError) as raised:
            process_state.reset_all_process_state()
        assert set(attempts) == {"first", "second"}, (
            "a second failure stopped the sweep before it closed both"
        )
        first_seen = next(label for label in attempts if label in {"first", "second"})
        assert str(raised.value.__cause__) == f"{first_seen}-close", (
            f"the sweep reported {raised.value.__cause__!r}, not the first failure it met"
        )
    finally:
        _leave_none_bound(first, second)


def test_a_base_exception_close_cannot_strand_the_rest(tmp_path: Path) -> None:
    """A non-Exception close is reported, yet every store is attempted and stays owned."""
    attempts: list[str] = []
    interrupted = [
        _RecordingThrottle(tmp_path / f"{label}.db", label, attempts, KeyboardInterrupt())
        for label in ("first", "second", "third")
    ]
    try:
        with pytest.raises(KeyboardInterrupt):
            process_state.reset_all_process_state()
        assert sorted(attempts) == ["first", "second", "third"], "the interrupt abandoned a later store"
        assert all(throttle.shared for throttle in interrupted), "a failed close was detached"
        assert process_state.owner_has_state(_OWNER)
        process_state.reset_all_process_state()
        assert not any(throttle.shared for throttle in interrupted)
    finally:
        _leave_none_bound(*interrupted)


def test_a_single_bound_store_closes_on_the_sweep(tmp_path: Path) -> None:
    """The one-element boundary: the loop's only (and last) element is closed too."""
    attempts: list[str] = []
    only = _RecordingThrottle(tmp_path / "only.db", "only", attempts)
    try:
        process_state.reset_all_process_state()
        assert attempts == ["only"]
        assert not only.shared
        assert not process_state.owner_has_state(_OWNER)
    finally:
        _leave_none_bound(only)


def test_a_failed_rebind_keeps_the_original_store_and_closes_the_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills the swap-before-close and abandon-the-replacement mutants."""
    original = tmp_path / "original.db"
    other = tmp_path / "other.db"
    throttle = Throttle(shared_db_path=original)
    real_close = CoordinationThrottleStore.close
    closes: list[int] = []

    def _flaky_close(store: CoordinationThrottleStore) -> None:
        closes.append(1)
        if len(closes) == 1:
            raise RuntimeError("planted store-close failure")
        real_close(store)

    monkeypatch.setattr(CoordinationThrottleStore, "close", _flaky_close)
    try:
        with pytest.raises(RuntimeError):
            throttle.bind_shared_db(other)
        assert len(closes) == 2, "the aborted replacement store was abandoned unclosed"
        throttle.bind_shared_db(original)  # already attached: must be a no-op
        assert len(closes) == 2, "the failed rebind had already swapped the store"
        assert throttle.shared
    finally:
        monkeypatch.undo()
        throttle.unbind_shared_db()


def test_a_failed_rebind_reports_the_first_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills the cleanup-masks-original mutant: the prior store's error wins over the replacement's."""
    throttle = Throttle(shared_db_path=tmp_path / "original.db")
    attempts: list[CoordinationThrottleStore] = []

    def _double_failure(store: CoordinationThrottleStore) -> None:
        attempts.append(store)
        raise RuntimeError(f"close-{len(attempts)}")

    monkeypatch.setattr(CoordinationThrottleStore, "close", _double_failure)
    try:
        with pytest.raises(RuntimeError) as raised:
            throttle.bind_shared_db(tmp_path / "other.db")
        assert str(raised.value) == "close-1", f"the cleanup error masked the first: {raised.value}"
        assert raised.value.__cause__ is not None
        assert str(raised.value.__cause__) == "close-2"
    finally:
        monkeypatch.undo()
        for store in attempts:
            store.close()
        throttle.unbind_shared_db()
