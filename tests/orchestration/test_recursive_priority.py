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


def _tasks() -> list[CrawlTask]:
    """Four plain crawl tasks for the default-order rows."""
    return [make_crawl_task(i, f"h{i}") for i in range(4)]


def _priority_from_scores(
    scores: dict[int, float],
) -> Callable[[tuple[int, CrawlTask]], float]:
    """Priority callable reading each task index's score from a mapping."""
    return lambda item: scores.get(item[1].index, 0.0)


def _indices(selected: list[tuple[int, CrawlTask]]) -> list[int]:
    return [task.index for _depth, task in selected]


async def _select(
    tasks: list[CrawlTask],
    *,
    batch_pages: int = 0,
    browser_domains: tuple[str, ...] | None = None,
    priority: Callable[[tuple[int, CrawlTask]], float] | None = None,
) -> tuple[list[tuple[int, CrawlTask]], _AdmissionState]:
    """Admit one recursive batch and return the selection beside its state."""
    kwargs = {} if browser_domains is None else {"browser_domains": browser_domains}
    run, state, _ = minimum_admission_run(
        tasks, batch_pages=batch_pages, http_quota=10, browser_quota=10, **kwargs
    )
    if priority is not None:
        state.priority = priority
    return await admit_recursive_batch(run, state, get_metrics()), state


async def _assert_selected(tasks, expected, **kwargs):
    """Admit one batch and assert its selected indices, returning state."""
    selected, state = await _select(tasks, **kwargs)
    assert _indices(selected) == expected
    return state


async def test_without_priority_the_batch_keeps_the_frontier_order() -> None:
    await _assert_selected(_tasks(), [0, 1, 2, 3])


async def test_a_later_inserted_higher_score_task_is_taken_first() -> None:
    scores = {0: 0.1, 1: 0.2, 2: 0.3, 3: 0.9}
    await _assert_selected(_tasks(), [3, 2, 1, 0], priority=_priority_from_scores(scores))


async def test_equal_scores_keep_the_frontier_order() -> None:
    await _assert_selected(_tasks(), [0, 1, 2, 3], priority=lambda item: 0.0)


async def test_priority_selects_within_the_page_budget_and_leaves_the_rest_in_order() -> None:
    scores = {0: 0.0, 1: 0.5, 2: 0.1, 3: 0.9}
    state = await _assert_selected(_tasks(), [3, 1], batch_pages=2, priority=_priority_from_scores(scores))
    assert [task.index for _depth, task in state.frontier] == [0, 2]


async def test_priority_orders_each_tier_bucket_separately() -> None:
    scores = {0: 0.9, 1: 0.1, 2: 0.5, 3: 0.7}
    await _assert_selected(
        _tasks(), [0, 2, 3, 1], priority=_priority_from_scores(scores), browser_domains=("h1", "h3")
    )
