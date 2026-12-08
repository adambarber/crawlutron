"""Priority selection inside the recursive frontier batch."""

from __future__ import annotations

from crawlutron.models.crawl_task import CrawlTask
from crawlutron.orchestration.recursive import admit_recursive_batch
from crawlutron.runtime.metrics import get_metrics
from tests._admission_runs import minimum_admission_run
from tests._recursive_harnesses import make_crawl_task


def _scored(tasks: list[CrawlTask], scores: dict[int, float]) -> list[CrawlTask]:
    for task in tasks:
        task.score = scores.get(task.index, 0.0)
    return tasks


def _by_score(item: tuple[int, CrawlTask]) -> float:
    return item[1].score


def _indices(selected: list[tuple[int, CrawlTask]]) -> list[int]:
    return [task.index for _depth, task in selected]


async def test_without_priority_the_batch_keeps_the_frontier_order() -> None:
    tasks = [make_crawl_task(i, f"h{i}") for i in range(4)]
    run, state, _ = minimum_admission_run(tasks, batch_pages=0, http_quota=10, browser_quota=10)
    selected = await admit_recursive_batch(run, state, get_metrics())
    assert _indices(selected) == [0, 1, 2, 3]


async def test_a_later_inserted_higher_score_task_is_taken_first() -> None:
    tasks = _scored([make_crawl_task(i, f"h{i}") for i in range(4)], {0: 0.1, 1: 0.2, 2: 0.3, 3: 0.9})
    run, state, _ = minimum_admission_run(tasks, batch_pages=0, http_quota=10, browser_quota=10)
    state.priority = _by_score
    selected = await admit_recursive_batch(run, state, get_metrics())
    assert _indices(selected) == [3, 2, 1, 0]


async def test_equal_scores_keep_the_frontier_order() -> None:
    tasks = [make_crawl_task(i, f"h{i}") for i in range(4)]
    run, state, _ = minimum_admission_run(tasks, batch_pages=0, http_quota=10, browser_quota=10)
    state.priority = lambda item: 0.0
    selected = await admit_recursive_batch(run, state, get_metrics())
    assert _indices(selected) == [0, 1, 2, 3]


async def test_priority_selects_within_the_page_budget_and_leaves_the_rest_in_order() -> None:
    tasks = _scored([make_crawl_task(i, f"h{i}") for i in range(4)], {0: 0.0, 1: 0.5, 2: 0.1, 3: 0.9})
    run, state, _ = minimum_admission_run(tasks, batch_pages=2, http_quota=10, browser_quota=10)
    state.priority = _by_score
    selected = await admit_recursive_batch(run, state, get_metrics())
    assert _indices(selected) == [3, 1]
    assert [task.index for _depth, task in state.frontier] == [0, 2]


async def test_priority_orders_each_tier_bucket_separately() -> None:
    tasks = _scored([make_crawl_task(i, f"h{i}") for i in range(4)], {0: 0.9, 1: 0.1, 2: 0.5, 3: 0.7})
    run, state, _ = minimum_admission_run(
        tasks, batch_pages=0, http_quota=10, browser_quota=10, browser_domains=("h1", "h3")
    )
    state.priority = _by_score
    selected = await admit_recursive_batch(run, state, get_metrics())
    assert _indices(selected) == [0, 2, 3, 1]
