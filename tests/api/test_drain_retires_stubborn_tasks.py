"""The crawl_api drain retires the task, not just the job's status row."""

import asyncio
import contextlib
import gc
import inspect
import io

import pytest

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.service import job_lifecycle
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.safe_db import allow_on_loop
from tests._app_factory import service_app
from tests._clocks import HANG_GUARD_SECONDS, await_signalled

#: The cancellations the stubborn crawl swallows (the arrangement), stated once.
_STUBBORN_CANCELS = 2

#: Wrapper refusals before the real door runs: the arrangement that proves the
#: retry loop yields, because the tick callback reads an INTERMEDIATE count.
_REFUSALS_BEFORE_SETTLE = 2


def _stubborn_factory(started: asyncio.Event):
    """A crawl that parks on an Event and swallows two cancellations before exiting.

    The hold is an Event, never a duration: the drain's grace can only be outlived
    because the task refuses a cancellation, and the second cancellation ends it.
    """

    async def stubborn_crawl():
        started.set()
        hold = asyncio.Event()
        ignored = 0
        while ignored < _STUBBORN_CANCELS:
            try:
                await hold.wait()
            except asyncio.CancelledError:
                ignored += 1
        return None

    return stubborn_crawl


def _hanging_row(url: str) -> str:
    """Plant a RUNNING job row in the singleton store for the drain to find."""
    job_store = service_app().state.job_store
    with allow_on_loop():
        job = job_store.create(url, CrawlPolicy())
        job_store.set_status(job.job_id, JobStatus.RUNNING, expected=JobStatus.PENDING)
    return job.job_id


async def _plant_task(job_id: str) -> asyncio.Event:
    """Register the stuck crawl as the job's live runner task; return its start signal."""
    started = asyncio.Event()
    job_lifecycle.start_tracked_task(job_id, _stubborn_factory(started))
    await await_signalled(started, "the stubborn crawl to start running")
    return started


async def _drain_bounded() -> None:
    """Run the fixture's drain with a hang guard: a drain that never returns is a
    FAILURE naming what it left running, never a test that sits until the global timeout."""
    from tests._async_harnesses import _drain_running_crawls

    try:
        await asyncio.wait_for(_drain_running_crawls(), timeout=HANG_GUARD_SECONDS)
    except TimeoutError as exc:
        raise AssertionError(
            f"the drain never returned within {HANG_GUARD_SECONDS}s: it is not cancelling"
            " the stubborn crawl, so nothing can be awaited to completion"
        ) from exc


async def _retire(job_id: str, task: asyncio.Task[object]) -> None:
    """Retire the crawl through the tracked-task door, then join it by name.

    Teardown runs after the row is terminal, so an assertion the task died of is
    reported by name instead of vanishing into a suppressed join (#1492 review).
    """
    from tests._async_harnesses import settle_reporting

    for _ in range(_STUBBORN_CANCELS):
        if task.done():
            break
        job_lifecycle.cancel_job_task(job_id)
        await asyncio.sleep(0)
    joined = await settle_reporting(task, f"crawl task for {job_id}", timeout=HANG_GUARD_SECONDS)
    if joined is not None:
        raise AssertionError(joined)


def _retire_on_loop(loop: asyncio.AbstractEventLoop, job_id: str, live: asyncio.Task[object] | None) -> None:
    """Teardown for the foreign-loop test: deliver the swallowed cancellations, then
    join under the hang guard so a red run releases its task."""
    if live is None:
        return
    from tests._async_harnesses import settle_reporting

    for _ in range(_STUBBORN_CANCELS):
        if live.done():
            break
        job_lifecycle.cancel_job_task(job_id)
        loop.run_until_complete(asyncio.sleep(0))
    joined = loop.run_until_complete(
        settle_reporting(live, f"crawl task for {job_id}", timeout=HANG_GUARD_SECONDS)
    )
    if joined is not None:
        raise AssertionError(joined)


async def test_drain_cancels_and_awaits_the_live_task():
    job_id = _hanging_row("https://drain-task.test/")
    await _plant_task(job_id)
    task = job_lifecycle.tracked_task(job_id)
    assert task is not None, "precondition: the stuck crawl is registered"
    try:
        await _drain_bounded()

        assert task.done(), "the drain changed the row but left the crawl task running"
        assert not job_lifecycle.is_running(job_id)
        job_store = service_app().state.job_store
        assert (await job_store.aload(job_id)).status is JobStatus.CANCELLED
    finally:
        if not task.done():
            job_lifecycle.cancel_job_task(job_id)
            await _retire(job_id, task)


def _refusing_door(monkeypatch) -> None:
    """Make every door stop refuse: the shape of a crawl that outlives the drain's budget."""
    from crawlutron_admit import task_scope

    def refuse(_self, _handle, _grace):
        raise task_scope.ScopeRefused(
            reason=task_scope.RefusalReason.RESOURCE_PRESSURE,
            limit=task_scope.Count(1),
            retry_after=task_scope.Duration(0.25),
        )

    monkeypatch.setattr(task_scope.TaskScope, "stop", refuse)


def _unsettling_factory(started: asyncio.Event, held: asyncio.Event, release: asyncio.Event):
    """A crawl that swallows every cancel until the test's OWN release is set.

    A bounded count would eventually settle inside the drain's window; holding until
    release is what makes the drain's window, not the task, decide the outcome.
    """

    async def unsettleable_crawl():
        started.set()
        while not release.is_set():
            try:
                await held.wait()
            except asyncio.CancelledError:
                continue
        return None

    return unsettleable_crawl


async def _plant_unsettling(job_id: str) -> asyncio.Event:
    """Plant an unsettleable crawl; returns the release that lets the test clean it up."""
    started = asyncio.Event()
    held = asyncio.Event()
    release = asyncio.Event()
    job_lifecycle.start_tracked_task(job_id, _unsettling_factory(started, held, release))
    await await_signalled(started, "the unsettleable crawl to start running")
    return release


async def test_drain_retires_the_task_when_the_door_keeps_refusing(monkeypatch):
    job_id = _hanging_row("https://drain-refused.test/")
    await _plant_task(job_id)
    task = job_lifecycle.tracked_task(job_id)
    assert task is not None, "precondition: the stuck crawl is registered"
    _refusing_door(monkeypatch)
    try:
        await _drain_bounded()

        assert task.done(), "the drain changed the row but left the crawl task running"
        assert not job_lifecycle.is_running(job_id)
    finally:
        if not task.done():
            job_lifecycle.cancel_job_task(job_id)
            await _retire(job_id, task)


def test_loop_teardown_has_no_pending_task_after_drain():
    job_id = _hanging_row("https://drain-loop.test/")

    async def scenario():
        await _plant_task(job_id)
        await _drain_bounded()
        return job_lifecycle.tracked_task(job_id)

    loop = asyncio.new_event_loop()
    err = io.StringIO()
    live = None
    with contextlib.redirect_stderr(err):
        try:
            live = loop.run_until_complete(asyncio.wait_for(scenario(), timeout=3.0))
            left_pending = live is not None and not live.done()
        finally:
            _retire_on_loop(loop, job_id, live)
            loop.close()
            # Drop the last reference first: a pending task is then destroyed
            # and named inside this redirect, not whenever GC next runs.
            live = None
            gc.collect()
    assert "Task was destroyed but it is pending" not in err.getvalue()
    assert not left_pending, "the drain left the crawl task pending at loop teardown"


async def _drain_reports_outlived() -> AssertionError:
    """The failure the drain raises for a task it cannot stop, under the hang guard.

    A hang-guard timeout is a DIFFERENT outcome and is never accepted here: accepting
    it would collapse the two failure modes into one unreadable message.
    """
    from tests._async_harnesses import _drain_running_crawls

    try:
        await asyncio.wait_for(_drain_running_crawls(), timeout=HANG_GUARD_SECONDS)
    except TimeoutError as exc:
        raise AssertionError("the drain hit the hang guard, so the outlived report is unreachable") from exc
    except AssertionError as exc:
        return exc
    raise AssertionError("the drain returned normally and reported nothing")


def test_the_drain_declares_no_settle_window():
    """The drain owns ONE window: there is no wait-then-write phase to name.

    The retire window is the only window the drain spends, and it must stay inside the
    hang guard so a stuck crawl never hides behind a timeout instead of its report.
    """
    from tests._async_harnesses import DRAIN_RETIRE_SECONDS, _drain_running_crawls

    assert DRAIN_RETIRE_SECONDS < HANG_GUARD_SECONDS, (
        f"the drain's window must stay inside the hang guard: {DRAIN_RETIRE_SECONDS}s"
        f" >= {HANG_GUARD_SECONDS}s"
    )
    assert "guard" not in inspect.signature(_drain_running_crawls).parameters, (
        "the drain takes no settle window: a single-read guard implied a wait that never ran"
    )


async def test_a_door_that_never_accepts_backstops_every_row(monkeypatch):
    """One outlived task must not strand its siblings: every row gets its terminal write
    BEFORE the single aggregated failure is raised."""
    first = _hanging_row("https://drain-refused-a.test/")
    second = _hanging_row("https://drain-refused-b.test/")
    releases = [await _plant_unsettling(first), await _plant_unsettling(second)]
    planted = [job_lifecycle.tracked_task(job_id) for job_id in (first, second)]
    _refusing_door(monkeypatch)
    try:
        failure = await _drain_reports_outlived()
        assert "outlived" in str(failure), f"the failure must name the outlived task: {failure}"
        job_store = service_app().state.job_store
        for job_id in (first, second):
            assert job_id in str(failure), f"the aggregate must name {job_id}: {failure}"
            assert (await job_store.aload(job_id)).status is JobStatus.CANCELLED, (
                f"{job_id}'s terminal write never ran: the raise preempted it"
            )
    finally:
        for release in releases:
            release.set()
        for job_id, task in zip((first, second), planted, strict=True):
            if task is not None and not task.done():
                job_lifecycle.cancel_job_task(job_id)
                await asyncio.wait({task}, timeout=HANG_GUARD_SECONDS)


async def test_a_cancel_swallowing_task_settles_without_a_failure(monkeypatch):
    """The quiet half: the governed door stops it, so the ungoverned backstop never runs."""
    job_id = _hanging_row("https://drain-quiet.test/")
    await _plant_task(job_id)
    task = job_lifecycle.tracked_task(job_id)
    assert task is not None, "precondition: the stuck crawl is registered"
    backstops: list[str] = []
    real_backstop = job_lifecycle.cancel_job_task

    def counting_backstop(tracked_id: str) -> None:
        backstops.append(tracked_id)
        real_backstop(tracked_id)

    monkeypatch.setattr(job_lifecycle, "cancel_job_task", counting_backstop)
    try:
        await _drain_bounded()
        assert task.done(), "the door path left the crawl task running"
        assert backstops == [], f"a settled task must not reach the backstop: {backstops}"
    finally:
        if not task.done():
            real_backstop(job_id)
            await _retire(job_id, task)


async def test_a_refused_stop_yields_to_the_loop(monkeypatch):
    """A refusal that re-arms synchronously starves every other callback on the loop.

    A self-rescheduling callback is the probe: it can only advance while the retry loop
    yields, so a growing count between two refusals proves the yield is there.
    """
    from crawlutron_admit import task_scope

    job_id = _hanging_row("https://drain-yield.test/")
    await _plant_task(job_id)
    task = job_lifecycle.tracked_task(job_id)
    assert task is not None, "precondition: the stuck crawl is registered"
    real_stop = task_scope.TaskScope.stop
    loop = asyncio.get_running_loop()
    refusals = 0
    ticks = 0
    ticking = True
    ticks_at_refusal: list[int] = []

    async def refuse_then_settle(self, handle, grace):
        nonlocal refusals
        refusals += 1
        ticks_at_refusal.append(ticks)
        if refusals <= _REFUSALS_BEFORE_SETTLE:
            raise task_scope.ScopeRefused(
                reason=task_scope.RefusalReason.RESOURCE_PRESSURE,
                limit=task_scope.Count(1),
                retry_after=task_scope.Duration(0.25),
            )
        await real_stop(self, handle, grace)

    def tick() -> None:
        nonlocal ticks
        ticks += 1
        if ticking:
            loop.call_soon(tick)

    monkeypatch.setattr(task_scope.TaskScope, "stop", refuse_then_settle)
    loop.call_soon(tick)
    try:
        await _drain_bounded()
        assert len(ticks_at_refusal) >= _REFUSALS_BEFORE_SETTLE, (
            f"the probe saw {len(ticks_at_refusal)} refusals and measured nothing"
        )
        assert ticks_at_refusal[1] > ticks_at_refusal[0], (
            "the retry loop never yielded between two refusals, so it spun the loop:"
            f" ticks at each refusal were {ticks_at_refusal}"
        )
    finally:
        ticking = False
        if not task.done():
            job_lifecycle.cancel_job_task(job_id)
            await _retire(job_id, task)


class _Fatal(BaseException):
    """A non-``Exception`` failure out of a task, standing in for ``SystemExit``.

    asyncio re-raises ``SystemExit`` into the runner itself, so a real one cannot
    distinguish the harness's ``suppress`` from the loop's own propagation.
    """


def _dying_factory(started: asyncio.Event, failure: BaseException):
    """A crawl that dies of ``failure`` when its cancel arrives."""

    async def dying_crawl():
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise failure from None

    return dying_crawl


async def _plant_dying(job_id: str, failure: BaseException) -> None:
    """Plant a crawl that dies of ``failure`` when the drain's cancel arrives."""
    started = asyncio.Event()
    job_lifecycle.start_tracked_task(job_id, _dying_factory(started, failure))
    await await_signalled(started, "the dying crawl to start running")


async def test_a_failing_crawl_assertion_surfaces_instead_of_a_timeout(monkeypatch):
    """A crawl that dies of an AssertionError is a verdict, never a silent settle.

    The fallthrough swallowed the retired task's outcome, so a failed assertion inside
    the crawl read as a clean retire; it must surface as the AssertionError it is.
    """
    job_id = _hanging_row("https://drain-assertion.test/")
    await _plant_dying(job_id, AssertionError("the crawl's own assertion"))
    _refusing_door(monkeypatch)
    try:
        with pytest.raises(AssertionError, match=r"died of AssertionError: the crawl's own assertion"):
            await _drain_bounded()
    finally:
        from tests._async_harnesses import _drain_running_crawls

        await _drain_running_crawls()


async def test_a_governed_stop_reports_the_crawls_own_failure():
    """The door suppresses the retired task's outcome, so the drain reads it itself.

    A door stop that swallowed an AssertionError would report a broken crawl as a
    clean retire; the assertion must still be the failure the test sees.
    """
    job_id = _hanging_row("https://drain-door-assertion.test/")
    await _plant_dying(job_id, AssertionError("the door retired a broken crawl"))
    try:
        with pytest.raises(AssertionError, match="the door retired a broken crawl"):
            await _drain_bounded()
    finally:
        from tests._async_harnesses import _drain_running_crawls

        await _drain_running_crawls()


async def test_a_base_exception_out_of_the_task_is_not_swallowed(monkeypatch):
    """A teardown that eats ``SystemExit``/``KeyboardInterrupt`` hides a dying process.

    The refusing door forces the tracked-task fallthrough, which is where the harness
    retrieves the task's outcome -- so this probes that exact retrieval.
    """
    job_id = _hanging_row("https://drain-fatal.test/")
    _refusing_door(monkeypatch)
    await _plant_dying(job_id, _Fatal("the crawl died while shutting down"))
    try:
        with pytest.raises(_Fatal):
            await _drain_bounded()
    finally:
        from tests._async_harnesses import _drain_running_crawls

        await _drain_running_crawls()
