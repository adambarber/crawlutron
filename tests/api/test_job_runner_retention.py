"""The live whole-site runner must not retain every page for the job's lifetime."""

from __future__ import annotations

from crawlutron.service import job_batch, job_runner
from crawlutron.service.job_frontier import BATCH_SIZE
from crawlutron.storage.job_store import JobStatus
from tests._job_drivers import _seed_job, drive_job, job_limits, run_to_terminal
from tests._job_harnesses import ScriptedExecute
from tests._result_builders import engine_result

_PAGE_COUNT = 32
_HOST = "https://retention.test/page/"


def _pages() -> list[str]:
    return [f"{_HOST}{index}" for index in range(_PAGE_COUNT)]


def _linked_engine() -> ScriptedExecute:
    pages = _pages()
    scripts = {
        url: [
            engine_result(
                url,
                "rendered",
                links=[pages[index + 1]] if index + 1 < len(pages) else [],
            )
        ]
        for index, url in enumerate(pages)
    }
    return ScriptedExecute(scripts=scripts)


def _spy_admit(real_admit, known_sizes):
    async def spying_admit(job_state, links, *, source_depth, context, known=None, decisions=None):
        if known is not None:
            known_sizes.append(len(known))
        return await real_admit(
            job_state,
            links,
            source_depth=source_depth,
            context=context,
            known=known,
            decisions=decisions,
        )

    return spying_admit


async def test_live_runner_record_never_retains_page_history(job_store, monkeypatch):
    """RED on the retained full lists: every save sees cumulative results/visited."""
    pages = _pages()
    job = _seed_job(
        job_store,
        pages[0],
        job_limits(max_depth=0, max_pages=0, respect_robots=False),
        frontier=list(pages),
    )
    save_results: list[int] = []
    save_visited: list[int] = []
    real_asave = job_store.asave

    async def spying_asave(job_state):
        save_results.append(len(job_state.results))
        save_visited.append(len(job_state.visited))
        return await real_asave(job_state)

    monkeypatch.setattr(job_store, "asave", spying_asave)
    known_sizes: list[int] = []
    real_admit = job_batch.admit_job_links

    monkeypatch.setattr(job_batch, "admit_job_links", _spy_admit(real_admit, known_sizes))
    job_runner.reset_job_runner()
    job_runner.install_execute_crawl(_linked_engine())
    try:
        drive_job(job.job_id, job_store)
        finished = await run_to_terminal(job_store, job.job_id)
    finally:
        job_runner.reset_job_runner()

    assert save_results and max(save_results) <= BATCH_SIZE, (
        f"the live runner record retained {max(save_results)} results across {_PAGE_COUNT} pages: "
        f"{save_results}"
    )
    assert save_visited and max(save_visited) <= BATCH_SIZE, (
        f"the live runner record retained {max(save_visited)} visited URLs across {_PAGE_COUNT} "
        f"pages: {save_visited}"
    )
    assert known_sizes and max(known_sizes) <= 2 * BATCH_SIZE + 4, (
        f"the runner's occupied set grew with the job: max {max(known_sizes)} over {_PAGE_COUNT} "
        f"pages: {known_sizes}"
    )

    assert finished is not None and finished.status is JobStatus.COMPLETED
    assert len(finished.results) == _PAGE_COUNT, (
        f"the store lost pages while the runner retained none: {len(finished.results)} of {_PAGE_COUNT}"
    )
    ordered = [row["original_url"] for row in finished.results]
    assert ordered == pages, f"persisted results are out of order: {ordered}"
    assert len(finished.visited) == _PAGE_COUNT, f"visited lost pages: {len(finished.visited)}"
    assert finished.stats["total_crawled"] == _PAGE_COUNT
    view = await job_store.astatus(job.job_id)
    assert view is not None and view["results_count"] == _PAGE_COUNT
    assert view["visited_size"] == _PAGE_COUNT
