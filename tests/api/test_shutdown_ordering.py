"""The shutdown event is set before anything that cancels runners runs (#1673)."""

from __future__ import annotations

from tests._app_factory import wired_app


async def test_a_registered_runner_observes_shutdown_before_teardown_cancels_it(monkeypatch, tmp_path):
    """Teardown sets the event first, so a runner reaches its pause point, not a cancel.

    Mutation: append the event step before the runner/sweep steps (the old order)
    -> the runner is cancelled before it observes the event and this test reds.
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
