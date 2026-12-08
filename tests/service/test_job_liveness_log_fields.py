"""A caller-supplied job id cannot forge a line in the liveness logs."""

from __future__ import annotations

import asyncio

from crawlutron.service.job_liveness import return_claim, revert_to_paused
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.safe_db import allow_on_loop
from tests._job_harnesses import make_job_store
from tests._log_sink import ESCAPED_FIELD, HOSTILE_FIELD

ROOT = "http://example.test/root"
_LIVENESS_LOGGER = "crawlutron.service.job_liveness"
HOSTILE_JOB_ID = HOSTILE_FIELD
ESCAPED_JOB_ID = ESCAPED_FIELD
LEGITIMATE_JOB_ID = "0123456789abcdef0123456789abcdef"


def _job_id_of(caplog, message: str) -> str:
    records = [r for r in caplog.records if r.getMessage() == message]
    assert len(records) == 1, caplog.text
    return records[0].__dict__["job_id"]


def _assert_not_forged(logged: str) -> None:
    for control in ("\r", "\n", "\t", "\x1b", "\x00"):
        assert control not in logged, f"raw {control!r} reached the log field: {logged!r}"
    assert logged == ESCAPED_JOB_ID


async def test_a_cancelled_hand_back_escapes_a_forged_job_id(caplog):
    """Kills the mutant that logs job_id raw on the absorbed second cancel."""

    async def hand_back() -> bool:
        raise asyncio.CancelledError

    with caplog.at_level("WARNING", logger=_LIVENESS_LOGGER):
        await return_claim(hand_back, HOSTILE_JOB_ID)

    _assert_not_forged(_job_id_of(caplog, "claim_hand_back_await_cancelled"))


async def test_a_failed_hand_back_escapes_a_forged_job_id(caplog):
    """Kills the mutant that logs job_id raw when the hand-back raises."""

    async def hand_back() -> bool:
        raise RuntimeError("boom")

    with caplog.at_level("WARNING", logger=_LIVENESS_LOGGER):
        await return_claim(hand_back, HOSTILE_JOB_ID)

    record = next(r for r in caplog.records if r.getMessage() == "claim_hand_back_failed")
    assert record.__dict__["error"] == "RuntimeError"
    _assert_not_forged(record.__dict__["job_id"])


async def test_an_incomplete_hand_back_escapes_a_forged_job_id(tmp_path, caplog):
    """Kills the mutant that logs job_id raw when the claim is still ours."""
    store = make_job_store(tmp_path)
    try:
        with allow_on_loop():
            job = store.create(ROOT, {}, job_id=HOSTILE_JOB_ID)
            assert store.set_status(
                job.job_id,
                JobStatus.RUNNING,
                expected=JobStatus.PENDING,
                claimed_by="owner",
                claim_now=1000.0,
            )
            assert store.delete(job.job_id)
        with caplog.at_level("WARNING", logger=_LIVENESS_LOGGER):
            reverted = await revert_to_paused(store, HOSTILE_JOB_ID, "owner")
        assert reverted is False
        _assert_not_forged(_job_id_of(caplog, "claim_hand_back_incomplete"))
    finally:
        store.close()


async def test_a_minted_job_id_reaches_the_log_unchanged(caplog):
    """Kills the mutant that mangles a legitimate id on its way to the log."""

    async def hand_back() -> bool:
        raise asyncio.CancelledError

    with caplog.at_level("WARNING", logger=_LIVENESS_LOGGER):
        await return_claim(hand_back, LEGITIMATE_JOB_ID)

    assert _job_id_of(caplog, "claim_hand_back_await_cancelled") == LEGITIMATE_JOB_ID
