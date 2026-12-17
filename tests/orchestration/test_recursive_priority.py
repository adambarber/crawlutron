"""Priority selection inside the recursive frontier batch."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Protocol

from crawlutron.models.crawl_task import CrawlTask
from crawlutron.orchestration.recursive import admit_recursive_batch
from crawlutron.runtime.metrics import get_metrics
from tests._admission_runs import minimum_admission_run
from tests._recursive_harnesses import make_crawl_task


class _AdmissionState(Protocol):
    """The batch state fields these rows read from the admission harness."""

    frontier: Sequence[tuple[int, CrawlTask]]


def _indices(selected: list[tuple[int, CrawlTask]]) -> list[int]:
    return [task.index for _depth, task in selected]


async def _admit(
    priority: Callable[[tuple[int, CrawlTask]], float] | None = None,
    *,
    batch_pages: int = 0,
    browser_domains: tuple[str, ...] = (),
) -> tuple[_AdmissionState, list[tuple[int, CrawlTask]]]:
    tasks = [make_crawl_task(i, f"h{i}") for i in range(4)]
    run, state, _ = minimum_admission_run(
        tasks,
        batch_pages=batch_pages,
        http_quota=10,
        browser_quota=10,
        browser_domains=browser_domains,
    )
    state.priority = priority
    selected = await admit_recursive_batch(run, state, get_metrics())
    return state, selected


async def test_without_priority_the_batch_keeps_the_frontier_order() -> None:
    _state, selected = await _admit()
    assert _indices(selected) == [0, 1, 2, 3]


async def test_a_later_inserted_higher_score_task_is_taken_first() -> None:
    scores = {0: 0.1, 1: 0.2, 2: 0.3, 3: 0.9}
    _state, selected = await _admit(lambda item: scores.get(item[1].index, 0.0))
    assert _indices(selected) == [3, 2, 1, 0]


async def test_equal_scores_keep_the_frontier_order() -> None:
    _state, selected = await _admit(lambda item: 0.0)
    assert _indices(selected) == [0, 1, 2, 3]


async def test_priority_selects_within_the_page_budget_and_leaves_the_rest_in_order() -> None:
    scores = {0: 0.0, 1: 0.5, 2: 0.1, 3: 0.9}
    state, selected = await _admit(lambda item: scores.get(item[1].index, 0.0), batch_pages=2)
    assert _indices(selected) == [3, 1]
    assert [task.index for _depth, task in state.frontier] == [0, 2]


async def test_priority_orders_each_tier_bucket_separately() -> None:
    scores = {0: 0.9, 1: 0.1, 2: 0.5, 3: 0.7}
    _state, selected = await _admit(lambda item: scores.get(item[1].index, 0.0), browser_domains=("h1", "h3"))
    assert _indices(selected) == [0, 2, 3, 1]
