"""The robots arm of POST /v1/admit is metered egress: it spends the caller's slot.

The pure arm (check_robots=false) stays off the meter; the metered arm resolves
the same admission seams the crawl doors use and hands the slot back.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from crawlutron.config.settings import CrawlerSettings

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from httpx import AsyncClient, Response

    from crawlutron.service.caller_concurrency import CallerConcurrencyTracker
    from crawlutron.storage.caller_key_store import IssuedKey

from tests._app_harnesses import admit_app


@asynccontextmanager
async def _keyed_admit_app(
    tmp_path: Path, *, max_concurrency: int = 1
) -> AsyncGenerator[tuple[AsyncClient, CallerConcurrencyTracker, IssuedKey]]:
    """A keyed admit app: one live key, one sync register, one job store."""
    from crawlutron.service.caller_concurrency import CallerConcurrencyTracker
    from crawlutron.storage.caller_key_store import CallerKeyStore
    from tests._async_harnesses import serve
    from tests._policy_factories import job_store as make_store

    app = admit_app(CrawlerSettings.from_mapping({}))
    keys = CallerKeyStore(tmp_path / "keys.db")
    store = make_store(tmp_path / "jobs.db")
    tracker = CallerConcurrencyTracker()
    app.state.caller_key_store = keys
    app.state.job_store = store
    app.state.concurrency_tracker = tracker
    issued = await keys.aissue_key("agent-a", max_concurrency=max_concurrency)
    try:
        async with serve(app) as client:
            yield client, tracker, issued
    finally:
        store.close()
        keys.close()


@asynccontextmanager
async def _anonymous_admit_app(
    tmp_path: Path,
) -> AsyncGenerator[tuple[AsyncClient, CallerConcurrencyTracker]]:
    """An anonymous admit app wired with the production-shaped tracking seams."""
    from crawlutron.service.caller_concurrency import CallerConcurrencyTracker
    from tests._async_harnesses import serve
    from tests._policy_factories import job_store as make_store

    app = admit_app(CrawlerSettings.from_mapping({}))
    store = make_store(tmp_path / "jobs.db")
    tracker = CallerConcurrencyTracker()
    app.state.job_store = store
    app.state.concurrency_tracker = tracker
    try:
        async with serve(app) as client:
            yield client, tracker
    finally:
        store.close()


def _refusing_loader(monkeypatch: pytest.MonkeyPatch, message: str) -> list[object]:
    """Install a robots loader that records and fails if egress ever starts."""
    from crawlutron.service import admit_endpoint

    fetched: list[object] = []

    async def _loader(*args, **kwargs):
        fetched.append(args)
        raise AssertionError(message)

    monkeypatch.setattr(admit_endpoint, "load_robots_rules", _loader)
    return fetched


def _allowing_loader(
    monkeypatch: pytest.MonkeyPatch,
    fetched: list[object],
    on_fetch: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """Install a robots loader that answers an empty policy and optionally observes."""
    from crawlutron.service import admit_endpoint
    from crawlutron.transport.robots import RobotsRules
    from crawlutron.vocabulary.robots import RobotsSource

    async def _loader(target, fetcher, timeout_seconds, *, fetch_and_decode=None, policy=None):
        fetched.append(target)
        if on_fetch is not None:
            await on_fetch()
        return RobotsRules([], [], None, RobotsSource.policy)

    monkeypatch.setattr(admit_endpoint, "load_robots_rules", _loader)


def _assert_quota_refused(response: Response, fetched: list[object]) -> None:
    """A quota refusal is 429 with no robots egress."""
    assert response.status_code == 429, response.text
    assert response.json()["code"] == "quota_exceeded"
    assert fetched == []


def _assert_mcp_quota_refused(result, fetched: list[object]) -> None:
    """An MCP quota refusal is a tool error carrying the shared message and no egress."""
    from crawlutron.service.errors import QUOTA_EXCEEDED_MESSAGE

    assert result.is_error is True, result
    assert result.text == QUOTA_EXCEEDED_MESSAGE, result.text
    assert fetched == []


def _assert_robots_admitted(response: Response, fetched: list[object]) -> None:
    """A metered robots check fetched exactly once and admitted."""
    assert response.status_code == 200, response.text
    assert response.json()["admitted"] is True
    assert len(fetched) == 1


class TestTheRobotsArmIsMetered:
    """The robots fetch is outbound egress: it spends the caller's admission slot."""

    async def _post_keyed(self, client: AsyncClient, issued: IssuedKey, *, check_robots: bool = True):
        return await client.post(
            "/v1/admit",
            headers={"X-API-Key": issued.secret},
            json={"url": "https://example.com/x", "check_robots": check_robots},
        )

    async def _keyed_post(
        self, tmp_path, monkeypatch, loader, *, check_robots: bool = True, reserve: bool = False
    ):
        """Install the robots loader, post through a keyed app, and read in-flight."""
        from crawlutron.service import admit_endpoint

        monkeypatch.setattr(admit_endpoint, "load_robots_rules", loader)
        async with _keyed_admit_app(tmp_path) as (client, tracker, issued):
            if reserve:
                await tracker.reserve(issued.key_id, max_concurrency=1)
            response = await self._post_keyed(client, issued, check_robots=check_robots)
            in_flight = await tracker.sync_in_flight(issued.key_id)
        return response, in_flight

    async def test_a_keyed_caller_over_budget_refuses_before_any_egress(self, tmp_path, monkeypatch):
        """A caller holding its only slot is refused 429 and no robots fetch runs."""
        fetched: list[object] = []

        async def _loader(*args, **kwargs):
            fetched.append(args)
            raise AssertionError("the robots arm fetched past an exhausted admission gate")

        response, _in_flight = await self._keyed_post(tmp_path, monkeypatch, _loader, reserve=True)
        assert response.status_code == 429, response.text
        assert response.json()["code"] == "quota_exceeded"
        assert fetched == []

    async def test_a_keyed_caller_under_budget_fetches_and_releases(self, tmp_path, monkeypatch):
        """Under budget the arm fetches once and hands its slot back."""
        from crawlutron.transport.robots import RobotsRules
        from crawlutron.vocabulary.robots import RobotsSource

        fetched: list[object] = []

        async def _loader(target, fetcher, timeout_seconds, *, fetch_and_decode=None, policy=None):
            fetched.append(target)
            return RobotsRules([], [], None, RobotsSource.policy)

        response, in_flight = await self._keyed_post(tmp_path, monkeypatch, _loader)
        assert response.status_code == 200, response.text
        assert response.json()["admitted"] is True
        assert len(fetched) == 1
        assert in_flight == 0, "the metered arm leaked its slot"

    async def test_check_robots_false_spends_nothing(self, tmp_path, monkeypatch):
        """The pure arm stays off the meter: no slot taken, no egress."""

        async def _loader(*args, **kwargs):
            raise AssertionError("the pure arm fired the robots loader")

        response, in_flight = await self._keyed_post(tmp_path, monkeypatch, _loader, check_robots=False)
        assert response.status_code == 200, response.text
        assert response.json()["admitted"] is True
        assert in_flight == 0


class TestAnAnonymousRobotsCheckIsMetered:
    """An anonymous robots check enters admission under the shared anonymous identity."""

    async def test_anonymous_exhausted_budget_refuses_before_any_egress(self, tmp_path, monkeypatch):
        """Mutant killed: restoring the caller.authenticated gate skips anonymous admission."""
        from crawlutron.models.caller_identity import DEFAULT_ANONYMOUS_MAX_CONCURRENCY

        fetched = _refusing_loader(
            monkeypatch, "the robots arm fetched past an exhausted anonymous admission gate"
        )
        async with _anonymous_admit_app(tmp_path) as (client, tracker):
            for _ in range(DEFAULT_ANONYMOUS_MAX_CONCURRENCY):
                await tracker.reserve("", max_concurrency=DEFAULT_ANONYMOUS_MAX_CONCURRENCY)
            response = await client.post(
                "/v1/admit", json={"url": "https://example.com/x", "check_robots": True}
            )
        _assert_quota_refused(response, fetched)

    async def test_anonymous_under_budget_spends_and_releases_its_slot(self, tmp_path, monkeypatch):
        """Mutant killed: dropping the anonymous admission release after the robots fetch."""
        fetched: list[object] = []
        held_during_fetch: list[int] = []
        tracker_box: dict[str, CallerConcurrencyTracker] = {}

        async def _observe() -> None:
            held_during_fetch.append(await tracker_box["tracker"].sync_in_flight(""))

        _allowing_loader(monkeypatch, fetched, _observe)
        async with _anonymous_admit_app(tmp_path) as (client, tracker):
            tracker_box["tracker"] = tracker
            response = await client.post(
                "/v1/admit", json={"url": "https://example.com/x", "check_robots": True}
            )
            in_flight = await tracker.sync_in_flight("")
        _assert_robots_admitted(response, fetched)
        assert held_during_fetch == [1], "the robots fetch ran without holding the anonymous slot"
        assert in_flight == 0, "the anonymous metered arm leaked its slot"


class TestMcpAdmitSharesTheRobotsAdmissionGate:
    """The MCP admit tool's robots arm spends the same caller slot as REST."""

    async def _dispatch(self, caller, tracker, *, check_robots: bool = True, caller_auth=None):
        from crawlutron.models.admit_request import AdmitRequest
        from crawlutron_mcp.handlers import dispatch as tool_dispatch
        from crawlutron_mcp.registry import TOOLS_BY_NAME

        return await tool_dispatch(
            TOOLS_BY_NAME["admit"],
            AdmitRequest(url="https://example.com/x", check_robots=check_robots),
            settings=CrawlerSettings.from_mapping({}),
            shutdown_event=None,
            caller=caller,
            concurrency_tracker=tracker,
            job_store=None,
            caller_auth=caller_auth,
        )

    async def test_keyed_mcp_over_budget_refuses_before_any_egress(self, monkeypatch):
        """Mutant killed: restoring direct admit_url in MCP dispatch skips the keyed gate."""
        from crawlutron.models.caller_identity import CallerIdentity
        from crawlutron.service.caller_concurrency import CallerConcurrencyTracker

        fetched = _refusing_loader(monkeypatch, "the MCP robots arm fetched past an exhausted admission gate")
        tracker = CallerConcurrencyTracker()
        caller = CallerIdentity(caller_id="key_a", authenticated=True, max_concurrency=1)
        await tracker.reserve("key_a", max_concurrency=1)
        result = await self._dispatch(caller, tracker)
        _assert_mcp_quota_refused(result, fetched)

    async def test_anonymous_mcp_over_budget_refuses_before_any_egress(self, monkeypatch):
        """Mutant killed: restoring direct admit_url in MCP dispatch skips the anonymous gate."""
        from crawlutron.models.caller_identity import DEFAULT_ANONYMOUS_MAX_CONCURRENCY
        from crawlutron.service.caller_concurrency import CallerConcurrencyTracker

        fetched = _refusing_loader(monkeypatch, "the MCP anonymous robots arm fetched past an exhausted gate")
        tracker = CallerConcurrencyTracker()
        for _ in range(DEFAULT_ANONYMOUS_MAX_CONCURRENCY):
            await tracker.reserve("", max_concurrency=DEFAULT_ANONYMOUS_MAX_CONCURRENCY)
        result = await self._dispatch(None, tracker)
        _assert_mcp_quota_refused(result, fetched)

    async def test_keyed_mcp_under_budget_holds_and_releases_its_slot(self, monkeypatch):
        """The MCP robots fetch runs inside the shared admission context and hands the slot back."""
        from crawlutron.models.caller_identity import CallerIdentity
        from crawlutron.service.caller_concurrency import CallerConcurrencyTracker

        fetched: list[object] = []
        held: list[int] = []
        tracker = CallerConcurrencyTracker()

        async def _observe() -> None:
            held.append(await tracker.sync_in_flight("key_a"))

        _allowing_loader(monkeypatch, fetched, _observe)
        caller = CallerIdentity(caller_id="key_a", authenticated=True, max_concurrency=2)
        result = await self._dispatch(caller, tracker)
        assert result.is_error is False, result
        structured = result.structured
        assert isinstance(structured, dict) and structured["admitted"] is True
        assert len(fetched) == 1
        assert held == [1], "the MCP robots fetch ran without holding the caller slot"
        assert await tracker.sync_in_flight("key_a") == 0

    async def test_mcp_pure_arm_stays_store_free_and_port_free(self, monkeypatch):
        """check_robots=false must not resolve admission, stores, or the robots loader."""
        from crawlutron.service import admit_endpoint

        class _ExplodingPort:
            def admit(self, *args, **kwargs):
                raise AssertionError("the pure MCP arm touched the admission port")

        async def _loader(*args, **kwargs):
            raise AssertionError("the pure MCP arm fired the robots loader")

        monkeypatch.setattr(admit_endpoint, "load_robots_rules", _loader)
        result = await self._dispatch(None, None, check_robots=False, caller_auth=_ExplodingPort())
        assert result.is_error is False, result
        structured = result.structured
        assert isinstance(structured, dict) and structured["admitted"] is True
