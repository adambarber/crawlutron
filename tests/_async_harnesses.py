"""Async harnesses: what an API test is handed, and the pooled-client rebind.

The ``crawl_api`` fixture answers the per-test questions (client, origin,
webhook sink); the sink is process-global, so clearing and draining are its."""

import asyncio
import contextlib
from collections.abc import AsyncGenerator, Callable, Generator, Sequence
from dataclasses import dataclass

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from crawlutron.models.json_value import JsonValue
from crawlutron.storage.safe_db import allow_on_loop
from crawlutron_admit.task_scope import Grace
from tests._timing_harnesses import await_until


@dataclass(frozen=True)
class CrawlApi:
    """The client, the origin, and the request payloads rooted at that origin."""

    client: AsyncClient
    base: str

    def payload(self, *, async_mode: bool = False, webhook_url: str | None = None) -> dict[str, JsonValue]:
        """A crawl request for the helper server's root, with the async keys applied.

        ``make_crawl_payload`` owns the payload's shape, so this adds only the
        origin and the two async keys; a test varies the one key it is about."""
        from tests._fetcher_factories import make_crawl_payload

        return make_crawl_payload(f"{self.base}/", async_mode=async_mode, webhook_url=webhook_url)

    def batch_payload(
        self, paths: Sequence[str], *, async_mode: bool = False, webhook_url: str | None = None
    ) -> dict[str, JsonValue]:
        """A batch crawl request: ``urls``, and no ``url`` beside it.

        The request model takes exactly one of the two, so a batch payload is a
        different shape, stated once instead of rediscovered via a 422."""
        payload = self.payload(async_mode=async_mode, webhook_url=webhook_url)
        payload["urls"] = [f"{self.base}{path}" for path in paths]
        payload.pop("url")
        return payload


@pytest.fixture
async def crawl_api(async_client, base_url) -> AsyncGenerator[CrawlApi]:
    """An ASGI client, the origin, and a cleared webhook sink.

    A crawl still standing on entry belongs to an earlier test, which must retire its own;
    draining it here would hide that leak rather than report it.
    """
    from tests.helpers.server import WEBHOOK_RECEIVED

    WEBHOOK_RECEIVED.clear()
    leaked = await _running_crawl_ids()
    assert not leaked, (
        "crawls from an earlier test were still running, so that test never retired them; "
        "the fixture that starts an async crawl owns draining it: " + ", ".join(leaked)
    )
    api = CrawlApi(client=async_client, base=base_url)
    try:
        yield api
    finally:
        await _drain_running_crawls()


#: The window the whole drain spends retiring the tasks its row writes cannot stop.
DRAIN_RETIRE_SECONDS = 2.0

#: The most one governed stop may take out of the retire window, and the least that
#: may be spent once it is nearly gone: a refusal arriving sooner does not empty it.
_MAX_STOP_SECONDS = 0.25
_MIN_STOP_SECONDS = 0.05

#: The part of the retire window held back for the fallthrough, so a door that refuses
#: everything cannot spend the whole window and leave no cancel for the task itself.
_SETTLE_RESERVE_SECONDS = 0.5


async def _running_crawl_ids() -> list[str]:
    """Every crawl row the shared job store still holds in a non-terminal state.

    ``list_jobs`` is the status view, so this reads the row dicts rather than
    materialising every result payload to ask a question about the status column.
    """
    from crawlutron.storage.job_store import TERMINAL_STATUSES
    from tests._app_factory import service_app

    terminal_codes = {status.value for status in TERMINAL_STATUSES}
    rows = await service_app().state.job_store.alist_jobs()
    return [row["job_id"] for row in rows if row["status"] not in terminal_codes]


async def retire_non_terminal_rows() -> None:
    """Mark every non-terminal row CANCELLED on the shared store's own file."""
    import os
    import sqlite3
    import time

    from crawlutron.storage.job_store import JobStatus
    from tests._app_factory import service_app

    # Its own connection, never a store worker: a test may have poisoned
    # ``ThreadPoolExecutor.submit``, and a teardown queued behind it would error.
    db_path = service_app().state.job_store.db_path
    if not os.path.exists(db_path):
        return
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "UPDATE crawl_jobs SET status = ?, deleted_at = ? WHERE status IN (?, ?) AND deleted_at IS NULL",
            (JobStatus.CANCELLED.value, time.time(), JobStatus.PENDING.value, JobStatus.RUNNING.value),
        )
        conn.commit()


async def _drain_running_crawls() -> None:
    """Write every terminal row for the crawls still standing, then retire their tasks.

    The failure is aggregated over the whole drain and raised only after every backstop
    write, so one stuck crawl cannot strand its siblings in the next test's quota.
    """
    import asyncio

    from crawlutron.storage.job_store import JobStatus
    from tests._app_factory import service_app

    job_store = service_app().state.job_store
    pending = frozenset({JobStatus.PENDING, JobStatus.RUNNING})
    clock = asyncio.get_running_loop().time
    deadline = clock() + DRAIN_RETIRE_SECONDS
    outlived: list[str] = []
    for job_id in await _running_crawl_ids():
        failure = await _retire_tracked_task(job_id, clock=clock, deadline=deadline)
        if failure is not None:
            outlived.append(failure)
        with allow_on_loop():
            job_store.set_status(job_id, JobStatus.CANCELLED, expected=pending)
    if outlived:
        raise AssertionError(
            f"crawl task(s) outlived the drain's {DRAIN_RETIRE_SECONDS}s retire window: {', '.join(outlived)}"
        )


async def _retire_tracked_task(job_id: str, *, clock: Callable[[], float], deadline: float) -> str | None:
    """Retire one tracked crawl task; name it instead when it outlives the window.

    A governed stop is retried while the window allows it; once the window closes, the
    tracked-task door drops the task, bounded by the time left (#1492 review).
    """
    import asyncio

    from crawlutron.service import job_lifecycle
    from crawlutron_admit import Count, Duration
    from crawlutron_admit.task_scope import NamedRegistry, ScopeRefused, TaskScope

    what = f"crawl task for {job_id}"
    while clock() < deadline - _SETTLE_RESERVE_SECONDS:
        owned = job_lifecycle.tracked_task(job_id)
        if owned is None:
            return None
        stop_budget = min(_MAX_STOP_SECONDS, max(_MIN_STOP_SECONDS, deadline - clock()))
        stop_grace = Grace(stop_budget)
        scope = TaskScope.process(
            registry=NamedRegistry("test:crawl-drain", Count(1), Duration(stop_budget)),
            grace=stop_grace,
        )
        try:
            await scope.stop(scope.adopt(owned), stop_grace)
        except ScopeRefused:
            # A refused stop must not become a synchronous spin: the retry re-enters the
            # loop, and this yield is what keeps every other coroutine on the loop alive.
            await asyncio.sleep(0)
            continue
        return await settle_reporting(owned, what, timeout=0.0)
    owned = job_lifecycle.tracked_task(job_id)
    if owned is None:
        return None
    # The window closed with the task still live, so the tracked-task door drops it by id;
    # each cancel is bounded by the time left rather than by a fresh grace.
    settle = min(_MIN_STOP_SECONDS, max(0.0, deadline - clock()))
    while not owned.done() and clock() < deadline:
        job_lifecycle.cancel_job_task(job_id)
        await asyncio.wait({owned}, timeout=settle)
    return await settle_reporting(owned, what, timeout=max(0.0, deadline - clock()))


async def settle_reporting(task: asyncio.Task[object], what: str, *, timeout: float) -> str | None:
    """Join ``task`` for ``timeout`` seconds and report its outcome by name.

    A crawl's own error and a cancellation are teardown noise, a failing assertion is the
    test's verdict, and a ``BaseException`` is re-raised so it can never be swallowed.
    """
    if not task.done() and timeout > 0:
        await asyncio.wait({task}, timeout=timeout)
    if not task.done():
        return f"{what} was still running"
    if task.cancelled():
        return None
    outcome = task.exception()
    if outcome is None or (isinstance(outcome, Exception) and not isinstance(outcome, AssertionError)):
        return None
    if isinstance(outcome, Exception):
        return f"{what} died of {type(outcome).__name__}: {outcome}"
    raise outcome


async def run_loop_rebind_scenario(get_client, *, guard: float | None = None):
    """Rebind a pooled client onto a foreign loop and let its eager close run.

    The scenario used to end in ``asyncio.sleep`` -- a bet. Every pooled shape
    publishes ``closed``, so the scenario waits for the close it scheduled."""
    first = get_client()
    foreign = asyncio.new_event_loop()
    try:
        first._bound_loop = foreign
        second = get_client()
        kwargs = {} if guard is None else {"guard": guard}
        await await_until(
            lambda: first.closed,
            "the superseded client's eager close never ran",
            **kwargs,
        )
    finally:
        foreign.close()
    return first, second


@contextlib.contextmanager
def collected_loop_failures() -> Generator[list[object], None, None]:
    """Hold the loop's unhandled-exception reports for the caller to judge.

    ``asyncio`` logs a callback's escape and continues; collecting it here trades
    that stderr noise for an assertion the test owns.
    """
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()
    captured: list[object] = []

    def capture(_loop: object, context: object) -> None:
        captured.append(context)

    loop.set_exception_handler(capture)
    try:
        yield captured
    finally:
        loop.set_exception_handler(previous)


@contextlib.asynccontextmanager
async def serve(app: FastAPI) -> AsyncGenerator[AsyncClient]:
    """The one ASGI test-client bootstrap: mount the app and speak HTTP to it."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        try:
            yield client
        finally:
            # One close for the register a harness wired on app.state: its own
            # coordination connection would outlive the client otherwise (#2258).
            tracker = getattr(app.state, "concurrency_tracker", None)
            if tracker is not None:
                tracker.close()


async def issue_key(client: AsyncClient, *, max_pages: int = 0, max_concurrency: int = 0) -> str:
    """Issue one keyed caller through the public keys door; returns its secret."""
    body: dict[str, JsonValue] = {"label": "agent-a"}
    if max_pages:
        body["max_pages"] = max_pages
    if max_concurrency:
        body["max_concurrency"] = max_concurrency
    response = await client.post("/v1/keys", json=body, headers={"X-API-Key": "test-admin-token"})
    assert response.status_code == 201, response.text
    return response.json()["secret"]


def expect_quota_refused(response) -> None:
    """The 429 quota_exceeded refusal in the production error envelope."""
    assert response.status_code == 429, response.text
    assert response.json()["code"] == "quota_exceeded"


__all__ = [
    "CrawlApi",
    "collected_loop_failures",
    "crawl_api",
    "expect_quota_refused",
    "issue_key",
    "run_loop_rebind_scenario",
    "serve",
]
