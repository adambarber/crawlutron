"""What the read edge does with a stored policy the door cannot honor.

A row can carry a policy an older build accepted; the edge repairs it per field, and a
restriction must never be repaired by deleting it."""

from __future__ import annotations

from crawlutron.storage.job_store import JobStatus
from tests._job_harnesses import ScriptedExecute, run_seeded_scripted_job, write_row_policy
from tests._result_builders import engine_result

ROOT = "https://example.test/root"


async def test_a_stored_scope_the_door_cannot_run_fails_the_job_unscoped_never(job_store):
    """The read edge used to drop the row's unusable scope, so the job ran with no
    scope at all -- an unrestricted crawl the caller never asked for. The door is
    handed the row's scope as stated and refuses it, so the job stops."""

    def _corrupt_scope(job, store):
        write_row_policy(store, job.job_id, '{"scope":"ftp://example.com/"}')

    finished = await run_seeded_scripted_job(
        job_store,
        ROOT,
        {},
        ScriptedExecute(results=[engine_result(ROOT, "rendered")]),
        on_seeded=_corrupt_scope,
    )

    assert finished.status == JobStatus.FAILED
    assert finished.error == "unsupported_scheme"
    assert finished.visited == set()
