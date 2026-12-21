"""Unit tests for crawlutron.delta: pure classification and accounting.

Every record is built through the shared ``engine_result`` primitive, so the
classification reads the same shapes production hands it.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from crawlutron.delta import (
    CHANGED,
    NEW,
    UNCHANGED,
    BaselineEvidence,
    DeltaContext,
    classify_result,
    content_fingerprint,
    delta_summary_for,
    extract_baseline,
    removed_urls_for,
)
from crawlutron.models.crawl_result import EngineCrawlResult
from crawlutron.models.fetch_envelope import RetryDiagnostics
from crawlutron.models.unified_crawl_result import UnifiedCrawlResult
from tests._result_builders import engine_result

ETAG_V1 = '"v1"'
URL = "http://example.com/"


def _context(
    *,
    changed_since: float | None = None,
    baseline_request_id: str | None = None,
    baseline: dict[str, BaselineEvidence] | None = None,
    baseline_expired: bool = False,
) -> DeltaContext:
    return DeltaContext(
        changed_since=changed_since,
        baseline_request_id=baseline_request_id,
        baseline=baseline or {},
        baseline_expired=baseline_expired,
    )


def _classify(
    result: EngineCrawlResult, context: DeltaContext | None
) -> tuple[str | None, dict[str, object]]:
    """``classify_result`` with the evidence's None branch narrowed away."""
    classification, evidence = classify_result(result, context=context)
    assert evidence is not None, "a classified result always carries evidence"
    return classification, evidence


def _baseline_evidence(
    etag: str | None = ETAG_V1, last_modified: str | None = None, fingerprint: str | None = None
) -> dict[str, BaselineEvidence]:
    """One-URL baseline map; the usual overrides are ``etag``/``fingerprint``."""
    return {URL: BaselineEvidence(etag=etag, last_modified=last_modified, fingerprint=fingerprint)}


def test_no_knobs_mean_no_classification():
    assert classify_result(engine_result(URL, "rendered"), context=None) == (None, None)
    assert classify_result(
        engine_result(URL, "rendered"),
        context=_context(changed_since=None, baseline_request_id=None),
    ) == (None, None)


def test_missing_expired_foreign_baseline_degrades_to_new():
    expired = _context(baseline_request_id="req-1", baseline_expired=True)
    for status in (200, 404, 304):
        classification, evidence = _classify(engine_result(URL, "rendered", http_status=status), expired)
        assert classification == NEW
        assert evidence["why"] == "baseline_expired"


def test_expired_baseline_freshness_still_classifies():
    """Degradation kills the baseline ladder, not the caller-supplied freshness
    evidence: a Last-Modified after changed_since is changed, before it unchanged."""
    expired = _context(baseline_request_id="req-1", baseline_expired=True, changed_since=1_735_689_600.0)
    newer = engine_result(URL, "rendered", headers={"last-modified": "Thu, 02 Jan 2025 00:00:00 GMT"})
    older = engine_result(URL, "rendered", headers={"last-modified": "Wed, 01 Jan 2025 00:00:00 GMT"})
    assert _classify(newer, expired) == (CHANGED, {"why": "last_modified_newer", "http_status": None})
    classification, evidence = _classify(older, expired)
    assert (classification, evidence["why"]) == (UNCHANGED, "last_modified_not_newer")


def test_expired_baseline_304_still_classifies_new_by_dead_ladder():
    """A 304 proves nothing without the baseline it validates against: the dead
    ladder keeps its why even when the freshness knob is set."""
    expired = _context(baseline_request_id="req-1", baseline_expired=True, changed_since=1_735_689_600.0)
    classification, evidence = _classify(engine_result(URL, "not_modified", http_status=304), expired)
    assert (classification, evidence["why"]) == (NEW, "baseline_expired")


def test_delta_summary_marks_degraded_baseline_only_when_degraded():
    summary = delta_summary_for([_shaped()], delta_requested=True, degraded_baseline=True)
    assert summary is not None and summary["degraded_baseline"] is True
    healthy = delta_summary_for([_shaped()], delta_requested=True)
    assert healthy is not None and "degraded_baseline" not in healthy


def test_304_with_baseline_is_unchanged_without_is_new():
    result = engine_result(URL, "not_modified", http_status=304)
    classification, evidence = _classify(
        result, _context(baseline_request_id="req-1", baseline=_baseline_evidence())
    )
    assert (classification, evidence) == (
        UNCHANGED,
        {
            "why": "304_not_modified",
            "http_status": 304,
            "baseline_etag": ETAG_V1,
            "baseline_last_modified": None,
            "baseline_request_id": "req-1",
            "matched_validators": True,
        },
    )
    without = classify_result(result, context=_context(baseline_request_id="req-1"))
    assert without[0] == NEW


def _classified(
    result: EngineCrawlResult,
    *,
    baseline: dict[str, BaselineEvidence] | None = None,
    changed_since: float | None = None,
) -> tuple[str | None, dict[str, object]]:
    """Classify ``result`` under a per-caller baseline (or freshness-only) context."""
    context = _context(changed_since=changed_since, baseline_request_id="req-1", baseline=baseline or {})
    return _classify(result, context)


@pytest.mark.parametrize(
    ("validators", "expected", "why"),
    [
        pytest.param(
            {"etag": ETAG_V1, "last_modified": "Wed"},
            UNCHANGED,
            "validators_match",
            id="etag-and-last-modified-match",
        ),
        pytest.param({"etag": '"v2"'}, CHANGED, "validators_diff", id="etag-differs"),
        pytest.param({}, CHANGED, "validators_diff", id="no-validators"),
    ],
)
def test_200_against_validator_baseline_by_agreement(validators, expected, why):
    """Matching validators are unchanged, differing ones changed; no validators
    against a baseline that has one is a difference, never a silent unchanged."""
    result = engine_result(URL, "rendered", http_status=200, validators=validators)
    classification, evidence = _classified(result, baseline=_baseline_evidence(last_modified="Wed"))
    assert evidence["why"] == why
    assert classification == expected


@pytest.mark.parametrize(
    ("body", "expected", "why"),
    [("same page", UNCHANGED, "same_fingerprint"), ("other page", CHANGED, "fingerprint_diff")],
    ids=["same-fingerprint", "fingerprint-differs"],
)
def test_200_against_fingerprint_baseline_by_agreement(body, expected, why):
    """Fingerprints decide before validators: same body unchanged, other changed."""
    same = content_fingerprint(engine_result(URL, "rendered", markdown="same page"))
    baseline = _baseline_evidence(fingerprint=same)
    result = engine_result(URL, "rendered", http_status=200, markdown=body)
    classification, evidence = _classified(result, baseline=baseline)
    assert (classification, evidence["why"]) == (expected, why)


@pytest.mark.parametrize(
    ("headers", "why", "expected"),
    [
        ({"last-modified": "Wed, 01 Jan 2025 00:00:00 GMT"}, "last_modified_not_newer", UNCHANGED),
        ({"last-modified": "Thu, 02 Jan 2025 00:00:00 GMT"}, "last_modified_newer", CHANGED),
        (None, "freshness_undeterminable", CHANGED),
    ],
    ids=["older-not-newer", "newer-than-since", "no-freshness-header"],
)
def test_no_baseline_freshness_paths(headers, why, expected):
    """No baseline evidence: freshness decides, fail open toward change."""
    result = engine_result(URL, "rendered", headers=headers or {})
    classification, evidence = _classified(result, changed_since=1_735_689_600.0)
    assert (classification, evidence["why"]) == (expected, why)


def _assert_last_modified(last_modified_header: str, changed_since: float, expected: str, why: str) -> None:
    """Classify one last-modified header and assert its outcome and reason."""
    result = engine_result(URL, "rendered", headers={"last-modified": last_modified_header})
    classification, evidence = _classified(result, changed_since=changed_since)
    assert classification == expected
    assert evidence["why"] == why


@pytest.mark.usefixtures("non_utc_tz")
def test_http_date_epoch_minus_zero_zero_zero_zero_under_non_utc_tz():
    """Regression for #1197: HTTP date with -0000 offset must normalize to UTC."""
    # changed_since between naive EDT (1445426880) and UTC (1445412480) epochs
    changed_since = 1_445_420_000.0
    last_modified_header = "Wed, 21 Oct 2015 07:28:00 -0000"
    _assert_last_modified(last_modified_header, changed_since, UNCHANGED, "last_modified_not_newer")


@pytest.mark.usefixtures("non_utc_tz")
def test_http_date_epoch_plus_zero_zero_zero_zero_under_non_utc_tz():
    """HTTP date with +0000 offset must also normalize to UTC."""
    changed_since = 1_445_420_000.0
    last_modified_header = "Wed, 21 Oct 2015 07:28:00 +0000"
    _assert_last_modified(last_modified_header, changed_since, UNCHANGED, "last_modified_not_newer")


@pytest.mark.usefixtures("non_utc_tz")
def test_http_date_epoch_naive_utc_under_non_utc_tz():
    """Naive-looking UTC (no offset) must be treated as UTC."""
    # RFC-822 date without timezone offset - parsed as naive, must be UTC
    changed_since = 1_445_420_000.0
    last_modified_header = "Wed, 21 Oct 2015 07:28:00"
    _assert_last_modified(last_modified_header, changed_since, UNCHANGED, "last_modified_not_newer")


@pytest.mark.usefixtures("non_utc_tz")
def test_http_date_epoch_non_utc_offset_under_non_utc_tz():
    """Non-UTC offsets must be correctly converted to UTC."""
    # -0500 offset = 12:28 UTC = 1445430480; changed_since between UTC and naive
    changed_since = 1_445_425_000.0
    last_modified_header = "Wed, 21 Oct 2015 07:28:00 -0500"

    _assert_last_modified(last_modified_header, changed_since, CHANGED, "last_modified_newer")


def test_http_date_epoch_garbage_returns_none():
    """Garbage date strings must return None (unchanged via freshness path)."""
    from crawlutron._time import http_date_epoch

    assert http_date_epoch("not a date") is None
    assert http_date_epoch("") is None
    assert http_date_epoch(None) is None


def test_changed_since_nothing_cached_is_new():
    result = engine_result(
        URL,
        "rendered",
        diagnostics={"retry": RetryDiagnostics(attempts=1, transient_errors=[], content_cache="miss")},
    )
    classification, evidence = _classified(result, changed_since=1_735_689_600.0)
    assert (classification, evidence["why"]) == (NEW, "nothing_cached")


def test_classification_is_baseline_scoped():
    """The same result is unchanged under its own baseline and new under an empty
    one -- the loader scopes the map, so the comparison cannot cross callers."""
    result = engine_result(URL, "rendered", http_status=200, validators={"etag": ETAG_V1})
    own = _context(baseline_request_id="req-a", baseline=_baseline_evidence())
    empty = _context(baseline_request_id="req-b", baseline={})
    assert classify_result(result, context=own)[0] == UNCHANGED
    assert classify_result(result, context=empty)[0] == NEW


def test_content_fingerprint_empty_is_none():
    for markdown in (None, "", "body"):
        value = content_fingerprint(engine_result(URL, "rendered", markdown=markdown))
        assert (value is None) == (not markdown)


def test_content_fingerprint_skips_none_markdown():
    """markdown None is skipped: the fingerprint hashes only the renderings the
    record carries (html + text), and never crashes on an absent markdown."""
    item = engine_result(URL, "rendered", markdown=None, html="<html>body</html>", text="body")
    value = content_fingerprint(item)
    assert value is not None
    assert value == content_fingerprint(
        engine_result(URL, "rendered", markdown="", html="<html>body</html>", text="body")
    )


def test_stripped_text_is_not_a_change_between_two_stripped_results():
    """A text field stripped on both sides hashes the same: the knob changes the
    shape, never the content, so a stripped-vs-stripped delta is not a change."""
    stripped = engine_result(URL, "rendered", html="<html>body</html>", text=None)
    also_stripped = engine_result(URL, "rendered", html="<html>body</html>", text="")
    assert content_fingerprint(stripped) == content_fingerprint(also_stripped)


def test_a_surviving_text_field_still_feeds_the_fingerprint():
    """The discriminating direction: text the knob kept is hashed, so dropping
    it from the field set would silently green the pair above."""
    with_text = engine_result(URL, "rendered", html="<html>body</html>", text="body")
    without_text = engine_result(URL, "rendered", html="<html>body</html>")
    assert content_fingerprint(with_text) != content_fingerprint(without_text)


def test_baseline_fingerprint_fields_record_what_was_hashed():
    """extract_baseline records which content fields fed the fingerprint, so a
    re-crawl at a different output shape compares over the same field set."""
    stored: dict[str, object] = {"results": [{"original_url": URL, "markdown": "body", "html": None}]}
    evidence = extract_baseline(stored)[URL]
    assert evidence.fingerprint_fields == ("markdown",)


def test_fingerprint_compared_over_baseline_field_set_not_whole_result():
    """The current result carries extra content fields the baseline stripped: the comparison hashes only the
    baseline's fields, so shape B vs shape A is unchanged when the shared fields match, and None-field
    incomparability degrades to validators, never a shifted-hash changed.
    """
    fingerprint = content_fingerprint(engine_result(URL, "rendered", markdown="body"))
    baseline = replace(_baseline_evidence(fingerprint=fingerprint)[URL], fingerprint_fields=("markdown",))
    evidence_dict = {URL: baseline}
    shape_b = engine_result(URL, "rendered", http_status=200, markdown="body", html="<p>body</p>")
    classification, evidence = _classified(shape_b, baseline=evidence_dict)
    assert (classification, evidence["why"]) == (UNCHANGED, "same_fingerprint")

    stripped = engine_result(URL, "rendered", http_status=200, validators={"etag": '"v2"'})
    fingerprint = content_fingerprint(engine_result(URL, "rendered", markdown="body"))
    missing = {URL: replace(baseline, fingerprint=fingerprint, fingerprint_fields=("markdown", "html"))}
    classification, evidence = _classified(stripped, baseline=missing)
    assert (classification, evidence["why"]) == (CHANGED, "validators_diff")


@pytest.mark.parametrize(
    ("submitted", "admitted", "expected"),
    [
        (["a", "b", "c"], ["a", "c"], ("b",)),
        ([], ["a"], ()),
        (["a"], [], ("a",)),
    ],
    ids=["middle-removed", "none-submitted", "all-submitted"],
)
def test_removed_urls_for_delta(submitted, admitted, expected):
    assert removed_urls_for(submitted, admitted) == expected


def _shaped(
    classification: str = "rendered", *, http_status: int = 200, markdown: str | None = None
) -> UnifiedCrawlResult:
    """A minimal shaped result carrying the fields ``delta_summary_for`` reads."""
    return UnifiedCrawlResult(
        original_url=URL,
        status="success",
        classification=classification,
        http_status=http_status,
        markdown=markdown,
    )


def test_delta_summary_none_when_not_requested():
    assert delta_summary_for([_shaped()]) is None
    assert delta_summary_for([], delta_requested=False) is None


def test_delta_summary_buckets_and_skipped():
    unchanged = _shaped("not_modified", http_status=304)
    unchanged.delta_classification = UNCHANGED
    changed = _shaped()
    changed.delta_classification = CHANGED
    fresh = _shaped()
    fresh.delta_classification = NEW
    summary = delta_summary_for([unchanged, changed, fresh], delta_requested=True)
    assert summary is not None
    assert summary["considered"] == 3
    assert summary["unchanged"] == summary["changed"] == summary["new"] == 1
    assert summary["removed"] == 0
    assert summary["skipped"] == [{"url": URL, "why": "unchanged"}]


def test_delta_summary_counts_removed():
    summary = delta_summary_for([], removed_urls=(URL,), delta_requested=True)
    assert summary == {
        "considered": 0,
        "new": 0,
        "changed": 0,
        "unchanged": 0,
        "removed": 1,
        "skipped": [{"url": URL, "why": "not_in_admitted_set"}],
    }


def test_delta_summary_unclassified_is_skipped_considered():
    summary = delta_summary_for([_shaped()], delta_requested=True)
    assert summary is not None
    assert summary["considered"] == 1
    assert summary["new"] == summary["changed"] == summary["unchanged"] == 0
    assert summary["skipped"] == [{"url": URL, "why": "classification_unavailable"}]


def test_extract_baseline_keys_normalized_and_original():
    stored: dict[str, object] = {
        "results": [
            {
                "original_url": URL.upper(),
                "normalized_url": URL,
                "validators": {"etag": ETAG_V1, "last_modified": "Wed"},
                "markdown": "body one",
            }
        ]
    }
    baseline = extract_baseline(stored)
    assert len(baseline) == 2
    evidence = baseline[URL]
    assert (evidence.etag, evidence.last_modified) == (ETAG_V1, "Wed")
    assert evidence.fingerprint is not None
    assert baseline[URL.upper()].fingerprint == evidence.fingerprint


def test_extract_baseline_ignores_garbage():
    assert extract_baseline({"results": "not a list"}) == {}
    assert extract_baseline({"results": [{"not_url": "x"}]}) == {}


def test_baseline_evidence_is_replaceable():
    evidence = BaselineEvidence(etag=ETAG_V1)
    replaced = replace(evidence, last_modified="Wed")
    assert (replaced.etag, replaced.last_modified, replaced.fingerprint) == (ETAG_V1, "Wed", None)


def test_delta_summary_redacts_caller_visible_urls_for_skipped_and_removed():
    """Kills M14 delta summary: skipped and removed URL fields mask secret pairs, fragments kept."""
    import json

    unclassified = _shaped()
    unclassified.original_url = "https://e.test/p?token=SECRETVAL#frag"
    unchanged = _shaped()
    unchanged.delta_classification = UNCHANGED
    unchanged.original_url = "https://e.test/keep?token=OTHERVAL#frag"
    summary = delta_summary_for(
        [unclassified, unchanged],
        removed_urls=("https://e.test/gone?token=REMOVEDVAL#frag",),
        delta_requested=True,
    )
    assert summary is not None
    assert summary["skipped"] == [
        {"url": "https://e.test/p?[REDACTED]#frag", "why": "classification_unavailable"},
        {"url": "https://e.test/keep?[REDACTED]#frag", "why": "unchanged"},
        {"url": "https://e.test/gone?[REDACTED]#frag", "why": "not_in_admitted_set"},
    ]
    dumped = json.dumps(summary)
    for secret in ("SECRETVAL", "OTHERVAL", "REMOVEDVAL"):
        assert secret not in dumped
