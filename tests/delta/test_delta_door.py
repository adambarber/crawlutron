"""Door-level delta tests: the sync ``/v1/crawl`` door classifies per result and rolls ``delta_summary`` up,
with caller-isolated baselines loaded from the store. No network, no async job runner: ``execute_crawl``
is swapped for a scripted stand-in so every engine result is exact.
"""

from __future__ import annotations

import ast
import asyncio
import pathlib

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.delta import CHANGED, NEW, UNCHANGED, extract_baseline
from crawlutron.models.caller_identity import CallerIdentity
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.models.unified_crawl_response import UnifiedCrawlResponse
from crawlutron.service.errors import DomainError
from crawlutron.storage.result_store import CrawlResultStore
from crawlutron_rest.api import crawl_endpoint as _crawl_endpoint_mod
from crawlutron_rest.api.crawl_endpoint import crawl
from tests._job_harnesses import ScriptedExecute, make_job_store, scripted_engine
from tests._result_builders import engine_result
from tests._walk_primitives import discovered_files
from tests.delta._door_harness import (
    assert_removed_summary,
    baseline_row,
    delta_result_store,
    delta_spill_store,
    delta_stores,
    seed_baseline_row,
)

URL = "http://example.com/"
ETAG_V1 = '"v1"'
ALIAS_URL = "HTTP://EXAMPLE.COM/page"
ALIAS_NORMALIZED = "http://example.com/page"
_ALIAS_RAW = "HTTP://EXAMPLE.COM/"


def _delta_suite_sources() -> dict[pathlib.Path, str]:
    """Text of every delta module sharing the harness, read through the git-tracked door."""
    harness = "tests.delta._door_harness"
    sources = discovered_files(pathlib.Path(__file__).parent, "*.py", include_content=True)
    sharing = {
        path: text for path, text in sources.items() if path.name != "_door_harness.py" and harness in text
    }
    assert sharing, f"no delta module imports {harness}: the scan found nothing to guard"
    return sharing


def _harness_source() -> str:
    """The harness text alone, read through the git-tracked door."""
    sources = discovered_files(pathlib.Path(__file__).parent, "_door_harness.py", include_content=True)
    assert len(sources) == 1, f"harness discovery found {sorted(path.name for path in sources)}"
    return next(iter(sources.values()))


def _string_keys(node: ast.Dict) -> set[str]:
    keys: set[str] = set()
    for key in node.keys:
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            keys.add(key.value)
    return keys


def _store_pair_forwarders(tree: ast.Module) -> list[str]:
    """Functions whose whole body returns ``delta_stores(...)``: an alias, not a store."""
    names: list[str] = []
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or len(node.body) != 1:
            continue
        statement = node.body[0]
        if not isinstance(statement, ast.Return) or not isinstance(statement.value, ast.Call):
            continue
        called = statement.value.func
        if isinstance(called, ast.Name) and called.id == "delta_stores":
            names.append(node.name)
    return names


_STORE_CLASSES = frozenset({"CrawlResultStore", "CrawlSpillStore"})


def _store_builders(tree: ast.Module) -> list[str]:
    """Functions that construct a store object themselves."""
    names: list[str] = []
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        constructed = {
            call.func.id
            for call in ast.walk(node)
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
        }
        if constructed & _STORE_CLASSES:
            names.append(node.name)
    return names


def test_baseline_row_carries_every_key_the_reader_consumes():
    """baseline_row feeds the real extractor: a dropped key would silently seed a fieldless row."""
    stored: dict[str, object] = {"results": [baseline_row((_ALIAS_RAW, URL), markdown="body")]}
    evidence = extract_baseline(stored)
    assert set(evidence) == {_ALIAS_RAW, URL}
    row = evidence[URL]
    assert (row.etag, row.last_modified) == (ETAG_V1, None)
    assert row.fingerprint is not None and row.fingerprint_fields == ("markdown",)


def test_baseline_rows_have_exactly_one_derivation():
    """No harness-sharing delta suite re-types the stored row: baseline_row is the only source.

    A parser test feeding raw wire payloads is a different subject and imports no harness helper.
    """
    offenders = [
        f"{path.name}:{node.lineno}"
        for path, text in _delta_suite_sources().items()
        for node in ast.walk(ast.parse(text))
        if isinstance(node, ast.Dict) and {"normalized_url", "markdown"} <= _string_keys(node)
    ]
    assert offenders == []


def test_the_delta_store_pair_is_built_in_one_place():
    """The store objects are constructed by the harness alone; a per-suite copy would drift."""
    harness = ast.parse(_harness_source())
    built_by = set(_store_builders(harness))
    assert built_by == {"delta_result_store", "delta_spill_store"}
    offenders = [
        f"{path.name}:{name}"
        for path, text in _delta_suite_sources().items()
        for name in _store_pair_forwarders(ast.parse(text)) + _store_builders(ast.parse(text))
    ]
    assert offenders == []


async def _run(
    monkeypatch,
    payload: CrawlRequest,
    tmpdir: str,
    *,
    results=None,
    caller_id: str = "caller-a",
    result_store: CrawlResultStore | None = None,
    request_id: str | None = None,
) -> UnifiedCrawlResponse:
    """Run the sync crawl() door over real stores with a scripted engine."""
    if result_store is None:
        result_store, spill_store = delta_stores(tmpdir)
    else:
        spill_store = delta_spill_store(tmpdir)
    scripted = ScriptedExecute(results=results or [], request_id=request_id)
    scripted_engine(monkeypatch, _crawl_endpoint_mod, scripted)
    response = await crawl(
        payload,
        CrawlerSettings.from_mapping(),
        make_job_store(tmpdir),
        result_store,
        spill_store,
        asyncio.Event(),
        caller=CallerIdentity(caller_id=caller_id),
    )
    assert isinstance(response, UnifiedCrawlResponse)
    return response


def _result(
    classification: str = "rendered",
    *,
    http_status: int = 200,
    markdown: str | None = None,
    html: str | None = None,
    headers: dict[str, str] | None = None,
    validators: dict[str, str] | None = None,
    url: str = URL,
):
    return engine_result(
        url,
        classification,
        http_status=http_status,
        markdown=markdown,
        html=html,
        headers=headers or {},
        validators=validators or {},
    )


async def test_no_behavior_change_when_knobs_unset(monkeypatch, tmp_path):
    response = await _run(
        monkeypatch, CrawlRequest(url=URL), str(tmp_path), results=[_result(markdown="body")]
    )
    result = response.results[0]
    assert result.delta_classification is None
    assert result.delta_evidence is None
    assert response.delta_summary is None


async def test_304_against_baseline_is_unchanged(monkeypatch, tmp_path):
    tmpdir = str(tmp_path)
    payload = _seeded_request(tmpdir)
    result = _result(classification="not_modified", http_status=304, markdown="one")
    response = await _run(monkeypatch, payload, tmpdir, results=[result])
    assert response.results[0].delta_classification == UNCHANGED
    evidence = response.results[0].delta_evidence
    assert evidence is not None
    assert evidence["why"] == "304_not_modified"
    assert evidence["matched_validators"] is True
    summary = response.delta_summary
    assert summary is not None and summary["unchanged"] == 1 and summary["new"] == 0


async def test_changed_fingerprint_is_changed(monkeypatch, tmp_path):
    response = await _seeded_run(monkeypatch, tmp_path, markdown="two")
    assert response.results[0].delta_classification == CHANGED
    evidence = response.results[0].delta_evidence
    assert evidence is not None and evidence["why"] == "fingerprint_diff"
    summary = response.delta_summary
    assert summary is not None and summary["changed"] == 1


async def test_shape_change_between_baseline_and_recrawl_is_not_fingerprint_changed(monkeypatch, tmp_path):
    """A baseline stored at shape A (html stripped) compared against a re-crawl at
    shape B (include_html) must not classify changed via fingerprint_diff."""
    result_store, tmpdir = _seeded_single_row(tmp_path, URL, URL)
    payload = CrawlRequest(url=URL, baseline_request_id="baseline-1")
    response = await _run(
        monkeypatch,
        payload,
        tmpdir,
        results=[_result(markdown="one", html="one", validators={"etag": ETAG_V1})],
    )
    result = response.results[0]
    evidence = result.delta_evidence
    assert evidence is not None
    assert (result.delta_classification, evidence["why"]) == (UNCHANGED, "same_fingerprint")


def _seeded_request(tmpdir: str) -> CrawlRequest:
    """Seed the shared baseline-1 row for caller-a and return its reuse request."""
    seed_baseline_row(
        delta_stores(tmpdir)[0],
        "baseline-1",
        owner="caller-a",
        results=[baseline_row((URL, URL), markdown="one")],
    )
    return CrawlRequest(url=URL, baseline_request_id="baseline-1")


async def _seeded_run(monkeypatch, tmp_path, *, markdown: str):
    """Run one seeded baseline request against a scripted result."""
    tmpdir = str(tmp_path)
    payload = _seeded_request(tmpdir)
    return await _run(monkeypatch, payload, tmpdir, results=[_result(markdown=markdown)])


def _seeded_single_row(tmp_path, url: str, resolved: str) -> tuple[CrawlResultStore, str]:
    """Seed one baseline-1 row over the given current+resolved URLs and return
    the store plus the directory: the single-row seed shape these tests reuse."""
    tmpdir = str(tmp_path)
    result_store, _ = delta_stores(tmpdir)
    seed_baseline_row(
        result_store,
        "baseline-1",
        results=[baseline_row((url, resolved), markdown="one")],
    )
    return result_store, tmpdir


async def test_older_last_modified_is_unchanged(monkeypatch, tmp_path):
    payload = CrawlRequest(url=URL, changed_since=1_735_689_600.0)  # 2025-01-01T00:00:00Z
    result = _result(headers={"last-modified": "Wed, 01 Jan 2025 00:00:00 GMT"}, markdown="body")
    response = await _run(monkeypatch, payload, str(tmp_path), results=[result])
    assert response.results[0].delta_classification == UNCHANGED
    summary = response.delta_summary
    assert summary is not None and summary["unchanged"] == 1 and summary["considered"] == 1


async def test_missing_baseline_degrades_to_baseline_expired_new(monkeypatch, tmp_path):
    payload = CrawlRequest(url=URL, baseline_request_id="does-not-exist")
    response = await _run(monkeypatch, payload, str(tmp_path), results=[_result(markdown="body")])
    assert response.results[0].delta_classification == NEW
    evidence = response.results[0].delta_evidence
    assert evidence is not None and evidence["why"] == "baseline_expired"
    summary = response.delta_summary
    assert summary is not None and summary["new"] == 1


async def test_expired_baseline_freshness_survives_on_wire(monkeypatch, tmp_path):
    """A missing baseline no longer masks changed_since: a Last-Modified after
    changed_since classifies changed, and the summary carries degraded_baseline."""
    payload = CrawlRequest(url=URL, baseline_request_id="does-not-exist", changed_since=1_735_689_600.0)
    newer = _result(headers={"last-modified": "Thu, 02 Jan 2025 00:00:00 GMT"}, markdown="body")
    response = await _run(monkeypatch, payload, str(tmp_path), results=[newer])
    assert response.results[0].delta_classification == CHANGED
    summary = response.delta_summary
    assert summary is not None and summary["changed"] == 1 and summary["degraded_baseline"] is True


async def test_degraded_marker_absent_on_healthy_baseline(monkeypatch, tmp_path):
    """A fresh baseline never marks the summary degraded: the field is additive."""
    response = await _seeded_run(monkeypatch, tmp_path, markdown="one")
    summary = response.delta_summary
    assert summary is not None and "degraded_baseline" not in summary


async def test_baseline_is_caller_scoped(monkeypatch, tmp_path):
    """The same baseline_request_id read by a different caller is foreign: the
    caller-scoped read misses, the request degrades, and the result is new."""
    tmpdir = str(tmp_path)
    payload = _seeded_request(tmpdir)
    own = await _scoped_run(monkeypatch, payload, tmpdir, "caller-a")
    foreign = await _scoped_run(monkeypatch, payload, tmpdir, "caller-b")
    assert own.results[0].delta_classification == UNCHANGED
    assert foreign.results[0].delta_classification == NEW
    evidence = foreign.results[0].delta_evidence
    assert evidence is not None and evidence["why"] == "baseline_expired"


async def test_a_foreign_owner_collision_on_the_result_store_is_a_typed_507(monkeypatch, tmp_path):
    """A scripted crawl reusing a retained request_id across callers refuses 507."""
    tmpdir = str(tmp_path)
    result_store = delta_result_store(tmpdir)
    try:
        seed_baseline_row(result_store, "crawl_collision", owner="caller-a", results=[])
        with pytest.raises(DomainError) as raised:
            await _run(
                monkeypatch,
                CrawlRequest(url=URL),
                tmpdir,
                results=[_result(markdown="body")],
                caller_id="caller-b",
                result_store=result_store,
                request_id="crawl_collision",
            )
        assert (raised.value.status, raised.value.code) == (507, "result_store_refused")
        assert await result_store.aget_for_caller("crawl_collision", "caller-a") is not None
    finally:
        result_store.close()


async def _scoped_run(
    monkeypatch, payload: CrawlRequest, tmpdir: str, caller_id: str
) -> UnifiedCrawlResponse:
    """The baseline run under ``caller_id``'s isolation scope."""
    return await _run(
        monkeypatch,
        payload,
        tmpdir,
        results=[_result(classification="not_modified", http_status=304, markdown="one")],
        caller_id=caller_id,
    )


async def test_baseline_url_absent_from_run_is_removed(monkeypatch, tmp_path):
    """A baseline URL this run never answers is the removed verdict: the summary
    counts it and skipped carries why=not_in_admitted_set for it."""
    tmpdir = str(tmp_path)
    removed_url = "http://example.com/gone/"
    result_store, _ = delta_stores(tmpdir)
    seed_baseline_row(
        result_store,
        "baseline-1",
        results=[
            baseline_row((URL, URL), markdown="one"),
            baseline_row((removed_url, removed_url), markdown="two"),
        ],
    )
    response = await _run(
        monkeypatch,
        CrawlRequest(url=URL, baseline_request_id="baseline-1"),
        tmpdir,
        results=[_result(markdown="one")],
        result_store=result_store,
    )
    assert response.delta_summary is not None
    assert_removed_summary(response.delta_summary, removed_url)


async def test_baseline_alias_spelling_answered_is_not_removed(monkeypatch, tmp_path):
    """A baseline page whose ORIGINAL text differs from the resubmitted spelling is
    classified against its baseline when the run answers that identity, and is never
    listed as not_in_admitted_set."""
    result_store, tmpdir = _seeded_single_row(tmp_path, ALIAS_URL, ALIAS_NORMALIZED)
    response = await _run(
        monkeypatch,
        CrawlRequest(url=ALIAS_NORMALIZED, baseline_request_id="baseline-1"),
        tmpdir,
        results=[_result(markdown="one", url=ALIAS_NORMALIZED)],
        result_store=result_store,
    )
    summary = response.delta_summary
    assert summary is not None
    assert [str(row.normalized_url) for row in response.results] == [ALIAS_NORMALIZED]
    answered = response.results[0]
    assert (answered.delta_classification, (answered.delta_evidence or {}).get("why")) == (
        UNCHANGED,
        "same_fingerprint",
    )
    assert (summary["considered"], summary["unchanged"], summary["removed"]) == (1, 1, 0)
    assert summary["skipped"] == [{"url": str(ALIAS_NORMALIZED), "why": "same_fingerprint"}]
