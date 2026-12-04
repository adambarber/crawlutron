"""#328/#344: before the gate every MCP fetch ran ungated, so /ready missed the work.

Every tool whose door funnels through ``_admit_tool`` holds one readiness slot while it
runs; the matrix below is DERIVED from the door graph, never hand-listed.
"""

from __future__ import annotations

import ast
import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest
from pydantic import BaseModel

from crawlutron.config.settings import CrawlerSettings
from crawlutron.health.readiness import ReadinessState
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.models.crawl_result_request import CrawlResultRequest
from crawlutron.models.map_request import MapRequest
from crawlutron.models.render_request import RenderRequest
from crawlutron.models.search_request import SearchRequest
from crawlutron.service import main_helpers
from crawlutron_mcp import handlers
from crawlutron_mcp.handlers import dispatch as tool_dispatch
from crawlutron_mcp.registry import TOOL_SPECS, TOOLS_BY_NAME, ToolSpec
from tests._walk_primitives import read_file_text

_ADMIT_FUNNEL = "_admit_tool"

_Active = Callable[[], int]
_Stub = Callable[..., Awaitable[object]]
_StubFactory = Callable[[_Active, list[int]], _Stub]


def _map_stub(active: _Active, held: list[int]) -> _Stub:
    """A map executor that records the readiness count alive during its run."""

    async def _run(*args: object, **kwargs: object) -> object:
        del args, kwargs
        held.append(active())
        return {"all_urls": []}

    return _run


def _crawl_stub(active: _Active, held: list[int]) -> _Stub:
    """A crawl executor that records the readiness count alive during its run."""

    async def _run(*args: object, **kwargs: object) -> object:
        del args, kwargs
        held.append(active())
        envelope: dict[str, object] = {"results": [], "request_id": "req-1", "submitted_count": 0}
        envelope["policy_schema_version"] = ""
        return envelope

    return _run


def _render_stub(active: _Active, held: list[int]) -> _Stub:
    """A render executor that records the readiness count alive during its run."""

    async def _run(*args: object, **kwargs: object) -> object:
        del args, kwargs
        held.append(active())
        return {"results": [], "request_id": "req-1", "submitted_count": 0}

    return _run


def _search_stub(active: _Active, held: list[int]) -> _Stub:
    """A search executor that records the readiness count alive during its run."""

    async def _run(*args: object, **kwargs: object) -> object:
        del args, kwargs
        held.append(active())
        return {"success": True, "data": []}

    return _run


def _read_stub(active: _Active, held: list[int]) -> _Stub:
    """A read core that records the readiness count alive during its run."""

    async def _run(request_id: str, job_store: object, result_store: object, *, caller_id: str) -> object:
        del job_store, result_store, caller_id
        held.append(active())
        return {"request_id": request_id, "results": [], "status": "completed"}

    return _run


@dataclass(frozen=True)
class _DoorCase:
    """One admitted tool: its payload, its recording stub, and the executor it stubs.

    ``executor`` is the ``crawlutron_mcp.handlers`` attribute a fetch door calls; a
    read door declares its core on the binding instead, so it names no executor."""

    tool: str
    payload: BaseModel
    stub: _StubFactory
    executor: str = ""
    extra: dict[str, object] = field(default_factory=dict)


_DOOR_CASES = (
    _DoorCase("map", MapRequest(url="http://example.com/"), _map_stub, "map_site"),
    _DoorCase(
        "render",
        RenderRequest(url="http://example.com/"),
        _render_stub,
        "render_endpoint_handler",
        {"get_browser_pool": lambda: object()},
    ),
    _DoorCase("search", SearchRequest(query="x"), _search_stub, "search_endpoint_handler"),
    _DoorCase("crawl", CrawlRequest(url="http://example.com/"), _crawl_stub, "execute_crawl"),
    _DoorCase("crawl_and_extract", CrawlRequest(url="http://example.com/"), _crawl_stub, "execute_crawl"),
    _DoorCase("read_crawl_result", CrawlResultRequest(request_id="crawl-1"), _read_stub),
    _DoorCase("read_crawl_trace", CrawlResultRequest(request_id="crawl-1"), _read_stub),
)

_TOOL_IDS = [case.tool for case in _DOOR_CASES]


def _handler_bodies() -> dict[str, ast.AST]:
    """Every module-level function body in ``crawlutron_mcp.handlers``, by name."""
    source = handlers.__file__
    assert source is not None, "crawlutron_mcp.handlers carries no source path"
    tree = ast.parse(read_file_text(Path(source).resolve()))
    return {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)}


def _called_names(node: ast.AST) -> set[str]:
    """Every bare function name one subtree calls."""
    return {
        call.func.id
        for call in ast.walk(node)
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
    }


def _admitting_functions(bodies: dict[str, ast.AST]) -> set[str]:
    """The module functions that reach ``_admit_tool`` through their own calls."""
    reached = {name for name, body in bodies.items() if _ADMIT_FUNNEL in _called_names(body)}
    while True:
        newly = {
            name for name, body in bodies.items() if name not in reached and _called_names(body) & reached
        }
        if not newly:
            return reached
        reached |= newly


def _kind_tested(comparison: ast.Compare) -> str | None:
    """The ``DoorKind`` member a ``kind is DoorKind.X`` comparison names, if it is one."""
    right = comparison.comparators[0] if comparison.comparators else None
    if not (isinstance(comparison.left, ast.Name) and comparison.left.id == "kind"):
        return None
    if (
        isinstance(right, ast.Attribute)
        and isinstance(right.value, ast.Name)
        and right.value.id == "DoorKind"
    ):
        return right.attr
    return None


def _dispatch_arms(dispatch: ast.AST) -> dict[str, set[str]]:
    """Each ``if kind is DoorKind.X`` arm of ``dispatch`` and the names it calls."""
    arms: dict[str, set[str]] = {}
    for node in ast.walk(dispatch):
        if isinstance(node, ast.If) and isinstance(node.test, ast.Compare):
            kind = _kind_tested(node.test)
            if kind is not None:
                arms[kind] = set().union(*(_called_names(statement) for statement in node.body))
    return arms


def _admitted_tool_ids() -> set[str]:
    """The tool ids whose declared door kind funnels through ``_admit_tool``."""
    bodies = _handler_bodies()
    reached = _admitting_functions(bodies)
    admitted = {kind for kind, called in _dispatch_arms(bodies["dispatch"]).items() if called & reached}
    return {spec.name for spec in TOOL_SPECS if spec.door.kind.name in admitted}


def test_the_matrix_names_every_door_that_funnels_through_the_gate():
    """The matrix's tool set equals the tools whose door reaches ``_admit_tool``."""
    admitted = _admitted_tool_ids()

    assert admitted, "the door scan named no admitted tool: the derivation went blind"
    assert {case.tool for case in _DOOR_CASES} == admitted


async def _invoke(monkeypatch, *, cap: int | None, tool: str, prefill: int = 0):
    """Run one MCP tool under a controlled readiness state.

    Returns ``(result, recorded_slots, state)``; ``prefill`` takes readiness slots
    before the call runs so a ``cap`` is already reached.
    """
    case = next(c for c in _DOOR_CASES if c.tool == tool)
    spec = TOOLS_BY_NAME[case.tool]
    assert isinstance(spec, ToolSpec), "the case names a registered tool"
    state = ReadinessState(max_active_requests=cap)
    monkeypatch.setattr(main_helpers, "readiness_state", state)
    for _ in range(prefill):
        assert state.begin_request()

    def _active() -> int:
        return state.snapshot().active_requests

    held: list[int] = []
    stub = case.stub(_active, held)
    for name, value in case.extra.items():
        monkeypatch.setattr(f"crawlutron_mcp.handlers.{name}", value)
    if case.executor:
        monkeypatch.setattr(f"crawlutron_mcp.handlers.{case.executor}", stub)
    else:
        spec = replace(spec, door=replace(spec.door, core=stub))
    result = await tool_dispatch(
        spec, case.payload, settings=CrawlerSettings.from_mapping({}), shutdown_event=asyncio.Event()
    )
    return result, held, state


@pytest.mark.parametrize("tool", _TOOL_IDS)
async def test_every_admitted_tool_holds_one_readiness_slot_while_it_runs(monkeypatch, tool):
    """A running MCP tool is visible on /ready: it holds exactly one slot."""
    result, held, state = await _invoke(monkeypatch, cap=None, tool=tool)
    before = 0
    assert held == [before + 1], f"{tool} ran without a readiness slot: {held}"
    assert result.is_error is False, result.text
    assert state.snapshot().active_requests == before


@pytest.mark.parametrize("tool", _TOOL_IDS)
async def test_every_admitted_tool_refuses_over_the_cap(monkeypatch, tool):
    """At the cap an MCP call is refused with the capacity envelope and takes no slot."""
    result, _held, state = await _invoke(monkeypatch, cap=1, tool=tool, prefill=1)
    assert result.is_error is True, result
    assert "configured cap" in result.text
    assert state.snapshot().active_requests == 1  # the refused request never held a slot
