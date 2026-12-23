"""MCP explain_url / explain_run: REST parity, route anchors, metering, bounds, running state."""

from __future__ import annotations

import copy
from dataclasses import replace
from typing import TYPE_CHECKING, cast

import pytest
from pydantic import ValidationError

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.explain_request import ExplainRequest
from crawlutron.models.explain_run_request import ExplainRunRequest
from crawlutron.models.json_value import JsonValue
from crawlutron_mcp.handlers import DoorBinding, DoorKind
from crawlutron_mcp.handlers import dispatch as tool_dispatch
from crawlutron_mcp.registry import TOOLS_BY_NAME
from tests._app_factory import serve_fresh_app
from tests._explain_fixtures import ADMITTED_URL, install_robots_loader, page_record, seed_job
from tests.mcp._tool_calls import handle_mcp_call

if TYPE_CHECKING:
    from crawlutron.service.caller_auth import CallerQuotaAdmission


def _mcp_door_kwargs(app) -> dict[str, object]:
    """The shared door kwargs every MCP call passes through."""
    return {
        "settings": app.state.crawler_settings,
        "shutdown_event": None,
        "job_store": app.state.job_store,
        "result_store": getattr(app.state, "result_store", None),
    }


async def _dispatch(app, name: str, payload, **door):
    return await tool_dispatch(
        TOOLS_BY_NAME[name],
        payload,
        settings=app.state.crawler_settings,
        shutdown_event=None,
        job_store=app.state.job_store,
        result_store=getattr(app.state, "result_store", None),
        caller=None,
        **door,
    )


async def _raw_mcp_call(app, name: str, arguments: dict[str, JsonValue]):
    """One raw JSON-RPC tools/call through the public MCP request door."""
    return await handle_mcp_call(name, arguments, **_mcp_door_kwargs(app))


async def test_tool_registry_anchors_the_rest_routes():
    """Kills omitting the rest_route anchors the parity gate walks."""
    explain_route = TOOLS_BY_NAME["explain_url"].rest_route
    run_route = TOOLS_BY_NAME["explain_run"].rest_route
    assert explain_route is not None and run_route is not None
    assert explain_route.method == "GET"
    assert explain_route.path == "/v1/explain"
    assert run_route.method == "GET"
    assert run_route.path == "/v1/explain/{request_id}"


async def test_explain_url_success_and_refusal_match_rest_exactly():
    """Kills the MCP door diverging from the REST explain verdict shape."""
    for url in (ADMITTED_URL, "ftp://example.com/x"):
        async with serve_fresh_app() as (app, client):
            rest = (await client.get("/v1/explain", params={"url": url})).json()
            result = await _dispatch(app, "explain_url", ExplainRequest(url=url))
        assert result.is_error is False, result
        assert result.structured == rest


async def test_explain_run_returns_rest_parity_and_running_state():
    """Kills a success-only schema or a running crawl answered as an error."""
    async with serve_fresh_app() as (app, client):
        await seed_job(app.state.job_store, "crawl_parity", [page_record(ADMITTED_URL)])
        rest = await client.get("/v1/explain/crawl_parity")
        assert rest.status_code == 200, rest.text
        result = await _dispatch(app, "explain_run", ExplainRunRequest(request_id="crawl_parity"))
        assert result.is_error is False, result
        assert result.structured == rest.json()
        await app.state.job_store.acreate_single_shot("crawl_running", "https://example.com/", {})
        running = await _dispatch(app, "explain_run", ExplainRunRequest(request_id="crawl_running"))
        assert running.is_error is False, running
        assert running.structured == {
            "status": "running",
            "request_id": "crawl_running",
            "crawl_status": "pending",
        }
        missing = await client.get("/v1/explain/crawl_missing")
        assert missing.status_code == 404
        missing_result = await _dispatch(app, "explain_run", ExplainRunRequest(request_id="crawl_missing"))
    assert missing_result.is_error is True
    assert missing_result.structured == missing.json()


def _explain_run_schema() -> dict[str, object]:
    """Return explain_run's outputSchema dict, asserting its anyOf shape."""
    schema = TOOLS_BY_NAME["explain_run"].output_schema
    assert schema is not None
    any_of = schema.get("anyOf")
    assert isinstance(any_of, list) and len(any_of) == 2, any_of
    return cast("dict[str, object]", schema)


def _explain_run_schema_offenders(schema: dict[str, object]) -> list[str]:
    """Every required branch or field missing from explain_run's outputSchema."""
    offenders: list[str] = []
    any_of = schema.get("anyOf")
    refs = (
        {branch.get("$ref") for branch in any_of if isinstance(branch, dict)}
        if isinstance(any_of, list)
        else set()
    )
    for branch_name in ("RunningCrawlState", "ExplainRunResponse"):
        if f"#/$defs/{branch_name}" not in refs:
            offenders.append(f"outputSchema must declare the {branch_name} branch")
    defs = schema.get("$defs")
    if not isinstance(defs, dict):
        return offenders + ["outputSchema must declare $defs"]
    required_fields = {
        "RunningCrawlState": ("crawl_status",),
        "ExplainRunResponse": ("request_id", "total_pages", "offset", "limit", "pages", "caps"),
    }
    for def_name, fields in required_fields.items():
        definition = defs.get(def_name)
        if not isinstance(definition, dict):
            offenders.append(f"{def_name} def must be declared")
            continue
        required = definition.get("required", [])
        required_set = set(required) if isinstance(required, list) else set()
        offenders.extend(f"{def_name} must require {field}" for field in fields if field not in required_set)
    return offenders


def test_explain_run_output_schema_declares_running_branch():
    """Kills a replay tool whose outputSchema omits a branch or required field."""
    assert _explain_run_schema_offenders(_explain_run_schema()) == []


def _schema_without_branch(schema: dict[str, object], branch_name: str) -> dict[str, object]:
    mutated = copy.deepcopy(schema)
    any_of = mutated.get("anyOf")
    assert isinstance(any_of, list)
    mutated["anyOf"] = [
        branch
        for branch in any_of
        if not (isinstance(branch, dict) and branch.get("$ref") == f"#/$defs/{branch_name}")
    ]
    return mutated


def _schema_without_required(schema: dict[str, object], def_name: str, field: str) -> dict[str, object]:
    mutated = copy.deepcopy(schema)
    defs = mutated.get("$defs")
    assert isinstance(defs, dict)
    definition = defs.get(def_name)
    assert isinstance(definition, dict)
    required = definition.get("required")
    assert isinstance(required, list)
    definition["required"] = [name for name in required if name != field]
    return mutated


def test_explain_run_schema_detector_bites_each_planted_mutation():
    """Four planted schema mutations each red the pure detector exactly."""
    original = _explain_run_schema()
    assert _explain_run_schema_offenders(original) == []
    for branch_name in ("ExplainRunResponse", "RunningCrawlState"):
        assert _explain_run_schema_offenders(_schema_without_branch(original, branch_name)) == [
            f"outputSchema must declare the {branch_name} branch"
        ]
    for def_name, field in (("RunningCrawlState", "crawl_status"), ("ExplainRunResponse", "request_id")):
        assert _explain_run_schema_offenders(_schema_without_required(original, def_name, field)) == [
            f"{def_name} must require {field}"
        ]


async def test_mcp_explain_url_pure_arm_spends_no_quota(monkeypatch):
    """Kills routing the MCP pure arm through the admission port."""
    from crawlutron.admission import explain_core

    class _ExplodingPort:
        def admit(self, *args, **kwargs):
            raise AssertionError("the pure explain arm touched the admission port")

    async def _loader(*args, **kwargs):
        raise AssertionError("robots loaded without opt-in")

    monkeypatch.setattr(explain_core, "load_robots_rules", _loader)
    result = await tool_dispatch(
        TOOLS_BY_NAME["explain_url"],
        ExplainRequest(url="https://example.com/"),
        settings=None,
        shutdown_event=None,
        job_store=None,
        result_store=None,
        caller=None,
        caller_auth=cast("CallerQuotaAdmission", _ExplodingPort()),
    )
    assert result.is_error is False, result
    structured = result.structured
    assert isinstance(structured, dict)
    assert structured["would_fetch"] is True


async def _dispatch_with_tracker(caller, tracker):
    return await tool_dispatch(
        TOOLS_BY_NAME["explain_url"],
        ExplainRequest(url=ADMITTED_URL, check_robots=True),
        settings=CrawlerSettings.from_mapping({}),
        shutdown_event=None,
        job_store=None,
        result_store=None,
        caller=caller,
        concurrency_tracker=tracker,
    )


async def test_mcp_explain_url_metered_arm_refuses_over_budget(monkeypatch):
    """Kills the MCP robots arm bypassing the caller and anonymous admission slots."""
    from crawlutron.models.caller_identity import (
        DEFAULT_ANONYMOUS_MAX_CONCURRENCY,
        CallerIdentity,
    )
    from crawlutron.service.caller_concurrency import CallerConcurrencyTracker
    from crawlutron.service.errors import QUOTA_EXCEEDED_MESSAGE

    fetched: list[tuple[str, int, object]] = []
    install_robots_loader(monkeypatch, fetched)
    tracker = CallerConcurrencyTracker()
    keyed = CallerIdentity(caller_id="key_a", authenticated=True, max_concurrency=1)
    await tracker.reserve("key_a", max_concurrency=1)
    keyed_result = await _dispatch_with_tracker(keyed, tracker)
    assert keyed_result.is_error is True, keyed_result
    assert keyed_result.text == QUOTA_EXCEEDED_MESSAGE
    assert fetched == []
    anonymous_tracker = CallerConcurrencyTracker()
    for _ in range(DEFAULT_ANONYMOUS_MAX_CONCURRENCY):
        await anonymous_tracker.reserve("", max_concurrency=DEFAULT_ANONYMOUS_MAX_CONCURRENCY)
    anonymous_result = await _dispatch_with_tracker(None, anonymous_tracker)
    assert anonymous_result.is_error is True, anonymous_result
    assert anonymous_result.text == QUOTA_EXCEEDED_MESSAGE
    assert fetched == []


@pytest.mark.parametrize("field", ["max_pages", "occupied_pages"])
@pytest.mark.parametrize(
    ("value", "accepted"),
    [(0, True), (1999, True), (2000, True), (2001, False), (-1, False), (True, False)],
)
async def test_explain_url_page_bounds_match_rest_exactly(field, value, accepted):
    """Kills REST/MCP divergence at the forecast page bound and boolean coercion."""
    raw_value = str(value).lower() if isinstance(value, bool) else str(value)
    async with serve_fresh_app() as (app, client):
        rest = await client.get("/v1/explain", params={"url": ADMITTED_URL, field: raw_value})
        try:
            payload = ExplainRequest(url=ADMITTED_URL, **{field: value})
            mcp_accepted = True
        except ValidationError:
            payload = None
            mcp_accepted = False
        assert (rest.status_code == 200) == accepted, rest.text
        assert mcp_accepted == accepted
        if payload is not None:
            result = await _dispatch(app, "explain_url", payload)
            assert result.is_error is False, result
            assert result.structured == rest.json()
        else:
            assert rest.status_code == 422
            assert rest.json()["code"] == "validation_error"


def _assert_both_doors_refused(rest, result, error_text: str) -> None:
    assert rest.status_code == 422, rest.text
    assert rest.json()["code"] == "validation_error"
    assert rest.json()["message"] == "Request validation failed"
    assert set(result) == {"_meta", "resultType", "content", "isError"}, result
    assert result["resultType"] == "complete"
    assert result["isError"] is True
    assert result["content"] == [{"type": "text", "text": error_text}]


_SCOPE_ERROR_TEXT = {
    "": (
        "Request validation failed: at 'scope': "
        "Value error, scope must not be empty: omit it for an unscoped forecast"
    ),
    "not://bad": (
        "Request validation failed: at 'scope': Value error, "
        "scope must be an absolute http(s) URL: unsupported_scheme"
    ),
    "ftp://example.com/": (
        "Request validation failed: at 'scope': Value error, "
        "scope must be an absolute http(s) URL: unsupported_scheme"
    ),
}


@pytest.mark.parametrize("scope", ["", "not://bad", "ftp://example.com/"])
async def test_explain_url_scope_boundaries_match_rest_exactly(scope):
    """Kills MCP accepting an empty or malformed scope that REST rejects (exact errors)."""
    async with serve_fresh_app() as (app, client):
        rest = await client.get("/v1/explain", params={"url": ADMITTED_URL, "scope": scope})
        result = await _raw_mcp_call(app, "explain_url", {"url": ADMITTED_URL, "scope": scope})
    _assert_both_doors_refused(rest, result, _SCOPE_ERROR_TEXT[scope])


async def test_explain_url_valid_scope_parity_matches_rest_exactly():
    """Kills a valid scope being accepted by one door and refused or shifted by the other."""
    url = "https://example.com/keep/page"
    scope = "https://example.com/keep/"
    async with serve_fresh_app() as (app, client):
        rest = await client.get("/v1/explain", params={"url": url, "scope": scope})
        result = await _raw_mcp_call(app, "explain_url", {"url": url, "scope": scope})
    assert rest.status_code == 200, rest.text
    body = rest.json()
    assert {check["check"]: check["verdict"] for check in body["checks"]}["scope"] == "pass"
    assert result["isError"] is False
    assert result["structuredContent"] == body


async def test_explain_run_door_without_core_refuses():
    """Kills a core-less explain_run binding failing late instead of the declared ValueError."""
    coreless = replace(TOOLS_BY_NAME["explain_run"], door=DoorBinding(kind=DoorKind.explain_run))
    with pytest.raises(ValueError) as caught:
        await tool_dispatch(
            coreless,
            ExplainRunRequest(request_id="x"),
            settings=None,
            shutdown_event=None,
            job_store=None,
            result_store=None,
            caller=None,
        )
    assert str(caught.value) == "an explain_run door declares its core"


@pytest.mark.parametrize(("limit", "offset"), [(1, 0), (100, 0)], ids=["lower", "upper"])
async def test_explain_run_bounds_valid_mcp_rest_parity(limit, offset):
    """Kills an accepted ExplainRunRequest bound diverging between REST and MCP."""
    request_id = f"crawl_parity_{limit}_{offset}"
    async with serve_fresh_app() as (app, client):
        await seed_job(app.state.job_store, request_id, [page_record(ADMITTED_URL)])
        rest = await client.get(f"/v1/explain/{request_id}", params={"limit": limit, "offset": offset})
        result = await _raw_mcp_call(
            app,
            "explain_run",
            {"request_id": request_id, "limit": limit, "offset": offset},
        )
    assert rest.status_code == 200, rest.text
    assert result["isError"] is False
    assert result["structuredContent"] == rest.json()


@pytest.mark.parametrize(
    ("limit", "offset", "error_text"),
    [
        (0, 0, "Request validation failed: at 'limit': Input should be greater than or equal to 1"),
        (101, 0, "Request validation failed: at 'limit': Input should be less than or equal to 100"),
        (
            0,
            -1,
            "Request validation failed: at 'limit': Input should be greater than or equal to 1; "
            "at 'offset': Input should be greater than or equal to 0",
        ),
        (
            True,
            0,
            "Request validation failed: at 'limit': Value error, must be a number, not a boolean, got True",
        ),
        (
            0,
            True,
            "Request validation failed: at 'limit': Input should be greater than or equal to 1; "
            "at 'offset': Value error, must be a number, not a boolean, got True",
        ),
    ],
    ids=["limit-zero", "limit-over", "offset-negative", "limit-bool", "offset-bool"],
)
async def test_explain_run_bounds_refused_mcp_rest_parity(limit, offset, error_text):
    """Kills an out-of-bounds ExplainRunRequest bound diverging between REST and MCP."""
    async with serve_fresh_app() as (app, client):
        rest = await client.get("/v1/explain/crawl_boundary", params={"limit": limit, "offset": offset})
        result = await _raw_mcp_call(
            app,
            "explain_run",
            {"request_id": "crawl_boundary", "limit": limit, "offset": offset},
        )
    _assert_both_doors_refused(rest, result, error_text)


@pytest.mark.parametrize("tool", ["explain_url", "explain_run"])
def test_mcp_discovery_lists_explain_tools_and_feature(tool):
    """Kills leaving discovery/capabilities out of sync with the new surface."""
    from crawlutron_mcp.server import tools_list_result
    from crawlutron_rest.discovery.capabilities import capabilities_payload
    from crawlutron_rest.discovery.well_known import discovery_payload

    listed = tools_list_result()["tools"]
    assert isinstance(listed, list)
    names = [entry["name"] for entry in listed if isinstance(entry, dict)]
    assert tool in names
    features = capabilities_payload(CrawlerSettings.from_mapping({}))["features"]
    assert features["explain"] is True
    links = discovery_payload(CrawlerSettings.from_mapping({}))["links"]
    assert links["explain"] == "/v1/explain"
    assert links["explain_run"] == "/v1/explain/{request_id}"
