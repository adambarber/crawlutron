"""The search endpoint enters the caller-quota admission before the paid
provider: a caller at its concurrency budget is refused before the provider
resolves, through every wiring that reaches the endpoint.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
from pathlib import Path

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.search import endpoint
from crawlutron.service.caller_auth import CALLER_QUOTA_ADMISSION, Tracking
from crawlutron.service.caller_concurrency import CallerConcurrencyTracker
from crawlutron.service.errors import QuotaRefusal
from tests._timing_harnesses import await_until
from tests.chokepoint_walks import discovered_files


def _settings() -> CrawlerSettings:
    return CrawlerSettings.from_mapping(
        {"CRAWLUTRON_SEARCH_PROVIDER": "tavily", "CRAWLUTRON_TAVILY_API_KEY": "test-key"}
    )


def _caller(caller_id: str, max_concurrency: int):
    from crawlutron.models.caller_identity import CallerIdentity

    return CallerIdentity(caller_id=caller_id, authenticated=True, max_concurrency=max_concurrency)


def _search_request(query: str):
    from crawlutron.models.search_request import SearchRequest

    return SearchRequest(query=query)


def _result_item(url: str, title: str, description: str):
    from crawlutron.models.search_result_item import SearchResultItem

    return SearchResultItem(url=url, title=title, description=description)


def _tracking(tracker: CallerConcurrencyTracker) -> Tracking:
    return Tracking(job_store=None, concurrency_tracker=tracker)


async def _admitted_search(tracker: CallerConcurrencyTracker, caller, *, query: str = "x"):
    """One endpoint-direct search under the given caller's tracking."""
    return await endpoint.search(
        _search_request(query), settings=_settings(), caller=caller, tracking=_tracking(tracker)
    )


async def _spend(tracker: CallerConcurrencyTracker, caller_id: str, slots: int) -> None:
    for _ in range(slots):
        await tracker.reserve(caller_id)


class _CountingProvider:
    """The provider stand-in: records entries, optionally parks until released."""

    name = "tavily"

    def __init__(
        self,
        calls: list[tuple[str, int]],
        release: asyncio.Event | None = None,
    ) -> None:
        self._calls = calls
        self._release = release

    async def search(self, query: str, limit: int, timeout: float) -> list[object]:
        self._calls.append((query, limit))
        if self._release is not None:
            await self._release.wait()
        return [_result_item("https://example.gov/a", "A", "d")]


def _stub_provider(
    monkeypatch: pytest.MonkeyPatch,
    calls: list[tuple[str, int]],
    resolved: list[int],
    *,
    release: asyncio.Event | None = None,
) -> None:
    """Point the endpoint's provider getter at the stand-in, counting resolutions."""

    def _getter(settings: object) -> _CountingProvider:
        resolved.append(1)
        return _CountingProvider(calls, release)

    monkeypatch.setattr(endpoint, "get_search_provider", _getter)


def _tracked_provider(
    monkeypatch: pytest.MonkeyPatch,
    *,
    release: asyncio.Event | None = None,
) -> tuple[CallerConcurrencyTracker, list[int], list[tuple[str, int]]]:
    """One caller tracker and the provider stand-in wired to counting lists."""
    tracker = CallerConcurrencyTracker()
    resolved: list[int] = []
    calls: list[tuple[str, int]] = []
    _stub_provider(monkeypatch, calls, resolved, release=release)
    return tracker, resolved, calls


async def _refused_at_quota(tracker) -> None:
    with pytest.raises(QuotaRefusal):
        await _admitted_search(tracker, _caller("k1", 1))


async def test_a_caller_at_quota_never_reaches_the_provider(monkeypatch: pytest.MonkeyPatch):
    """At the concurrency budget the search is refused before the provider resolves."""
    tracker, resolved, calls = _tracked_provider(monkeypatch)
    await _spend(tracker, "k1", 1)
    await _refused_at_quota(tracker)
    assert resolved == []
    assert calls == []


async def test_one_under_quota_calls_the_provider_exactly_once(monkeypatch: pytest.MonkeyPatch):
    """A caller with budget to spare is admitted once, and the slot releases after."""
    tracker, resolved, calls = _tracked_provider(monkeypatch)
    response = await _admitted_search(tracker, _caller("k1", 2))
    assert response.success is True, response
    assert resolved == [1]
    assert len(calls) == 1
    assert await tracker.sync_in_flight("k1") == 0


async def test_a_refused_search_consumes_no_budget(monkeypatch: pytest.MonkeyPatch):
    """The refusal spends nothing: with the spent slot returned, the caller is admitted."""
    tracker, resolved, calls = _tracked_provider(monkeypatch)
    await _spend(tracker, "k1", 1)
    await _refused_at_quota(tracker)
    await tracker.release("k1")
    response = await _admitted_search(tracker, _caller("k1", 1))
    assert response.success is True, response
    assert len(calls) == 1


async def test_gathered_searches_cannot_exceed_the_caller_quota(monkeypatch: pytest.MonkeyPatch):
    """Concurrency 2 admits exactly two concurrent searches; the third is refused."""
    release = asyncio.Event()
    tracker, resolved, calls = _tracked_provider(monkeypatch, release=release)

    async def _run(query: str):
        return await _admitted_search(tracker, _caller("k1", 2), query=query)

    async def _third() -> bool:
        await await_until(lambda: len(calls) == 2, "the first two searches never reached the provider")
        refused = False
        try:
            await asyncio.wait_for(_run("q3"), timeout=1)
        except QuotaRefusal:
            refused = True
        except TimeoutError:
            pass
        release.set()
        return refused

    first, second, third_refused = await asyncio.gather(_run("q1"), _run("q2"), _third())
    assert third_refused is True
    assert len(calls) == 2
    assert first.success and second.success
    assert await tracker.sync_in_flight("k1") == 0


@pytest.mark.parametrize("caller_id", ["", "ключ-🔍", "k" * 300])
async def test_hostile_caller_ids_meter_their_own_budget(monkeypatch: pytest.MonkeyPatch, caller_id: str):
    """Unicode, empty, and oversized ids meter like any caller: same refusal."""
    tracker, resolved, calls = _tracked_provider(monkeypatch)
    await _spend(tracker, caller_id, 1)
    with pytest.raises(QuotaRefusal):
        await _admitted_search(tracker, _caller(caller_id, 1))
    assert resolved == []


async def test_a_spent_bucket_does_not_refuse_a_different_caller(
    monkeypatch: pytest.MonkeyPatch,
):
    """Keying is per caller id: one caller at quota never refuses another."""
    tracker, resolved, calls = _tracked_provider(monkeypatch)
    await _spend(tracker, "k1", 1)
    response = await _admitted_search(tracker, _caller("k2", 1))
    assert response.success is True, response


async def test_a_direct_search_without_tracking_still_enters_the_quota_door(monkeypatch):
    """Omitted caller_auth and tracking fall back to the real door, not a bypass."""
    entered: list[int] = []
    real_admit = CALLER_QUOTA_ADMISSION.admit

    @contextlib.asynccontextmanager
    async def _counted(caller, pages, tracking=None):
        entered.append(1)
        async with real_admit(caller, pages, tracking=tracking):
            yield

    monkeypatch.setattr(CALLER_QUOTA_ADMISSION, "admit", _counted)
    _tracked_provider(monkeypatch)
    response = await endpoint.search(_search_request("x"), settings=_settings())
    assert response.success is True, response
    assert entered == [1]


def _endpoint_source() -> str:
    directory = Path(endpoint.__file__).parent
    sources = discovered_files(directory, "endpoint.py", include_content=True)
    assert len(sources) == 1, "the admission guard must scope to exactly one endpoint"
    return next(iter(sources.values()))


#: The two calls that spend the paid provider: its resolution and its search.
_PROVIDER_CALLS = frozenset({"get_search_provider", "search"})


def _admit_block(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> ast.AsyncWith | None:
    """The endpoint's caller-quota admission block, when the function enters one."""
    for node in ast.walk(fn):
        if not isinstance(node, ast.AsyncWith):
            continue
        for item in node.items:
            if ".admit(" in ast.unparse(item.context_expr):
                return node
    return None


def _parents(fn: ast.AST) -> dict[int, ast.AST]:
    """Every node's parent, keyed by identity, so a call can be traced outward."""
    parents: dict[int, ast.AST] = {}
    for node in ast.walk(fn):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node
    return parents


def _callee_name(call: ast.Call) -> str | None:
    """The last name of a call's callee: the attribute, or the bare binding."""
    target = call.func
    if isinstance(target, ast.Attribute):
        return target.attr
    if isinstance(target, ast.Name):
        return target.id
    return None


def test_the_provider_is_reached_only_inside_the_admission_block():
    """Every provider call ANYWHERE in ``search`` sits inside the one admit block.

    Scanning the whole function, not only the block: a call added *outside* the
    block is the defect this gate exists for, and a block-only scan cannot see it.
    """
    tree = ast.parse(_endpoint_source())
    search_fn = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "search"
    )
    block = _admit_block(search_fn)
    assert block is not None, (
        "packages/core/src/crawlutron/search/endpoint.py: search must enter the caller-quota admission"
    )
    parents = _parents(search_fn)
    found: dict[str, list[str]] = {}
    unguarded: list[str] = []
    for node in ast.walk(search_fn):
        if not isinstance(node, ast.Call):
            continue
        name = _callee_name(node)
        if name not in _PROVIDER_CALLS:
            continue
        found.setdefault(name, []).append(f"line {node.lineno}: {ast.unparse(node)}")
        cursor = parents.get(id(node))
        inside = False
        while cursor is not None:
            inside = inside or cursor is block
            cursor = parents.get(id(cursor))
        if not inside:
            unguarded.append(f"line {node.lineno}: {ast.unparse(node)}")
    assert set(found) == _PROVIDER_CALLS, (
        "the endpoint walk stopped finding the provider calls, so the guard proves nothing: "
        f"found {sorted(found)}"
    )
    assert not unguarded, "provider calls reached outside the caller-quota admission block: " + "; ".join(
        unguarded
    )
