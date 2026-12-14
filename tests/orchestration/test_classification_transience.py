"""Transience: is a page that failed this way worth another pass?

The verdict lived in three hand-maintained sets that had drifted, and a brief
DNS blip once dropped a URL from a whole-site crawl; tests pin one source.
"""

import socket

import httpx
import pytest

from crawlutron.transport.classification import classify_error_code
from crawlutron.vocabulary.taxonomy import (
    CLASSIFICATION_STATUS_BY_LABEL,
    NON_TRANSIENT_CLASSIFICATIONS,
    TRANSIENT_CLASSIFICATIONS,
    CrawlClassification,
    is_transient_classification,
)


class TestTransienceIsATaxonomyOwnedVerdict:
    """The verdict belongs beside ``CLASSIFICATION_STATUS_BY_LABEL`` so one
    derived sweep covers both axes and a new member cannot arrive with only one
    of them accounted for."""

    def test_every_taxonomy_member_has_a_transience_verdict(self):
        """Both sides are stated, so the pair is a complete verdict over the enum.

        A member in neither set defaults terminal (the fail-closed direction) but
        is still untriaged, so it fails here as a missing status entry would.
        """
        entire = {member.value for member in CrawlClassification}
        decided = TRANSIENT_CLASSIFICATIONS | NON_TRANSIENT_CLASSIFICATIONS
        assert entire - decided == set(), (
            f"classifications with no transient verdict: {sorted(entire - decided)}"
        )

    def test_the_two_verdict_sets_never_overlap(self):
        overlap = TRANSIENT_CLASSIFICATIONS & NON_TRANSIENT_CLASSIFICATIONS
        assert not overlap, f"classifications claimed both ways: {sorted(overlap)}"

    def test_transient_verdicts_only_name_taxonomy_members(self):
        entire = {member.value for member in CrawlClassification}
        assert TRANSIENT_CLASSIFICATIONS <= entire, (
            f"transient set names labels the taxonomy does not know: "
            f"{sorted(TRANSIENT_CLASSIFICATIONS - entire)}"
        )
        assert NON_TRANSIENT_CLASSIFICATIONS <= entire, (
            f"non-transient set names labels the taxonomy does not know: "
            f"{sorted(NON_TRANSIENT_CLASSIFICATIONS - entire)}"
        )

    def test_every_transient_failure_is_never_reported_as_a_dead_page(self):
        """A page eligible for another pass must not wear a status that reads as done.

        ``blocked``/``disallowed``/``skipped`` are the finished shapes a
        consumer keys on, and ``success`` feeds strategy pinning and the cache.
        """
        dead_page = {"success", "blocked", "disallowed", "skipped"}
        for label in sorted(TRANSIENT_CLASSIFICATIONS):
            assert CLASSIFICATION_STATUS_BY_LABEL[label] not in dead_page, (
                f"{label} is transient but reports status "
                f"{CLASSIFICATION_STATUS_BY_LABEL[label]!r}, which a consumer "
                "reads as a finished page"
            )

    def test_untriaged_label_is_not_retried(self):
        """Fails closed: a label in neither set is a new taxonomy member nobody
        has triaged, and retrying an untriaged failure is the direction that
        costs politeness."""
        assert is_transient_classification("a_label_nobody_has_triaged") is False


class TestClassifiedFailuresGetTheVerdictThatMatchesThem:
    """The regression that mattered: a transport failure was classified
    ``connection_error`` and then treated as terminal, so a whole-site job
    marked the URL visited and moved on after a single DNS or connect blip."""

    @pytest.mark.parametrize(
        ("exc", "expected"),
        [
            (httpx.ConnectTimeout("x"), "connection_error"),
            (httpx.ReadTimeout("x"), "connection_error"),
            (httpx.ConnectError("x"), "connection_error"),
            (ConnectionRefusedError(), "connection_error"),
            (ConnectionResetError(), "connection_error"),
            (TimeoutError(), "connection_error"),
            (httpx.RemoteProtocolError("x"), "connection_error"),
            (httpx.HTTPError("x"), "http_error"),
            (ValueError("x"), "value_error"),
        ],
    )
    def test_classified_code_is_transient_except_value_error(self, exc, expected):
        code = classify_error_code(exc)
        assert code == expected
        assert is_transient_classification(code) is (expected != "value_error")

    def test_dns_failures_report_dns_error_not_connection_error(self):
        """``dns_error`` was a declared, wire-legal, unreachable member.

        Nothing produced it; name-resolution failures shared a branch with
        connect/timeout failures -- a dead entry that says "connection".
        """
        assert classify_error_code(socket.gaierror(-2, "Name or service not known")) == "dns_error"
        assert classify_error_code(socket.herror("no address associated with hostname")) == "dns_error"

    @pytest.mark.parametrize(
        ("error", "expected"),
        [
            pytest.param(
                RuntimeError("Target page, context or browser has been closed"),
                "browser_crash",
                id="renderer-died-mid-page",
            ),
            pytest.param(
                ConnectionError("connection has been closed by peer"),
                "connection_error",
                id="http-close-is-not-a-browser-crash",
            ),
            pytest.param(RuntimeError("Target crashed"), "browser_crash", id="target-crashed"),
            pytest.param(RuntimeError("boom"), "network_error", id="ordinary-render-failure"),
        ],
    )
    def test_a_dead_renderer_is_a_crash_and_a_page_fault_is_not(self, error: BaseException, expected: str):
        """The crash label's live producer, through the public classifier every strategy
        failure goes through. Killer mutants: the death arm, and judging the shape before
        the type table (see the HTTP-close parameter).
        """
        assert classify_error_code(error) == expected


class TestPageVerdictsStayTerminal:
    """The other half of the table: a page that was *characterized* is not a
    retry candidate, and requeueing one of these would either violate robots or
    hammer an origin that just refused us."""

    @pytest.mark.parametrize(
        "label",
        [
            "not_found",
            "gone",
            "access_denied",
            "rate_limited",
            "captcha_detected",
            "waf_challenge_detected",
            "robots_disallowed",
            "invalid_url",
            "unsupported_scheme",
            "private_network_target",
            "payload_too_large",
            "value_error",
            "site_error",
        ],
    )
    def test_characterized_pages_are_not_transient(self, label):
        assert is_transient_classification(label) is False

    def test_robots_disallowed_is_never_transient(self):
        """Requeueing a robots-disallowed URL would re-attempt exactly what the
        policy forbids. Called out separately because it is the one label where
        a "just retry it" reflex is an actual violation."""
        assert "robots_disallowed" not in TRANSIENT_CLASSIFICATIONS


class TestCapacitySkipsAreTransient:
    """``browser_pool_exhausted`` and ``circuit_breaker_open`` mean the URL was
    never attempted. Recording either as terminal marked the URL visited and
    silently dropped it from a whole-site crawl."""

    @pytest.mark.parametrize("label", ["browser_pool_exhausted", "circuit_breaker_open"])
    def test_capacity_decisions_are_transient(self, label):
        assert is_transient_classification(label) is True
        assert CLASSIFICATION_STATUS_BY_LABEL[label] == "failed"
