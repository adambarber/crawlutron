"""The shutdown event is set before anything that cancels runners runs (#1673)."""

from __future__ import annotations

import pytest

from tests._app_factory import wired_app


async def test_a_registered_runner_observes_shutdown_before_teardown_cancels_it(monkeypatch, tmp_path):
    """Teardown sets the event first, so a runner reaches its pause point, not a cancel.

    Mutation: set the event only after the runner step (the old order) -> the
    runner is cancelled before it observes the event and this test reds.
    """
    from crawlutron.service import job_lifecycle

    app = wired_app(monkeypatch, tmp_path)
    observed: list[str] = []

    async def _runner() -> None:
        await app.state.shutdown_event.wait()
        observed.append("observed")

    async with app.router.lifespan_context(app):
        job_lifecycle.start_tracked_task("ordering-probe", _runner)

    assert observed == ["observed"]


async def test_a_startup_failure_after_job_recovery_still_signals_shutdown(monkeypatch, tmp_path):
    """A failed startup unwinds with the event set: recovered runners pause, not strand.

    Mutation: set the event only as a startup step appended after start_sweeps ->
    a raise there leaves the event unset and this test reds.
    """
    from crawlutron_rest import main as main_mod

    app = wired_app(monkeypatch, tmp_path)

    async def _explode(*args, **kwargs):
        raise RuntimeError("sweeps failed")

    monkeypatch.setattr(main_mod, "start_sweeps", _explode)
    with pytest.raises(RuntimeError, match="sweeps failed"):
        async with app.router.lifespan_context(app):
            pass

    assert app.state.shutdown_event.is_set()
