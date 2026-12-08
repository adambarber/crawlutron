"""Caller-shaped job ids in recovery messages are escaped like the extra fields."""

from __future__ import annotations

from crawlutron.service.job_recovery import pause_for_recovery
from crawlutron.storage.safe_db import StorageError
from tests._job_harnesses import make_job_store
from tests._log_sink import ESCAPED_FIELD, HOSTILE_FIELD

_RECOVERY_LOGGER = "crawlutron.service.job_recovery"


def _message_of(caplog, prefix: str) -> str:
    record = next(r for r in caplog.records if r.getMessage().startswith(prefix))
    return record.getMessage()


async def test_a_pause_failure_escapes_a_forged_job_id(tmp_path, monkeypatch, caplog):
    """Kills the mutant that interpolates job_id raw into the pause-failed message."""
    store = make_job_store(tmp_path)

    async def _refuse(*args, **kwargs):
        raise StorageError("boom")

    monkeypatch.setattr(store, "aset_status", _refuse)
    try:
        with caplog.at_level("ERROR", logger=_RECOVERY_LOGGER):
            await pause_for_recovery(store, HOSTILE_FIELD, "owner", "err")
    finally:
        store.close()
    message = _message_of(caplog, "job_runner_pause_failed")
    assert f"job_id={ESCAPED_FIELD}" in message
    assert "\n" not in message and "\r" not in message


async def test_a_claim_clear_failure_escapes_a_forged_job_id(tmp_path, monkeypatch, caplog):
    """Kills the mutant that interpolates job_id raw into the claim-clear message."""
    store = make_job_store(tmp_path)

    async def _refuse(*args, **kwargs):
        raise StorageError("boom")

    monkeypatch.setattr(store, "aset_status", _refuse)
    monkeypatch.setattr(store, "arelease_job_claim", _refuse)
    try:
        with caplog.at_level("ERROR", logger=_RECOVERY_LOGGER):
            await pause_for_recovery(store, HOSTILE_FIELD, "owner", "err")
    finally:
        store.close()
    message = _message_of(caplog, "job_runner_claim_clear_failed")
    assert f"job_id={ESCAPED_FIELD}" in message
    assert "\n" not in message and "\r" not in message
