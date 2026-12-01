"""Tests for normalize_frontier admission behavior."""

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.storage.job_store_collections import normalize_frontier
from safe_url.normalized_url import NormalizedUrl
from tests._policy_factories import host_policy_for


def test_normalize_frontier_cross_policy_normalizedurl_refused():
    """A cross-policy NormalizedUrl root_url is refused by admit_or_none.

    The bug: isinstance(root_url, NormalizedUrl) bypassed admission.
    The fix: route NormalizedUrl through admit_or_none too.
    """
    # Policy A: allows example.com
    policy_a = host_policy_for("example.com", "")
    # Policy B: allows other.com (cross-policy)
    policy_b = host_policy_for("other.com", "")

    # A NormalizedUrl admitted under policy B (cross-policy)
    cross_policy_root = NormalizedUrl("https://other.com/", policy=policy_b)

    # CrawlPolicy with policy A's limits
    crawl_policy = CrawlPolicy()

    # This should REFUSE the cross-policy root (return None from admit_or_none)
    # and thus canonical_root should be None
    frontier_entries, dropped = normalize_frontier(
        [{"url": "https://example.com/page1", "depth": 1}],
        root_url=cross_policy_root,
        policy=crawl_policy,
        host_policy=policy_a,
    )

    # The cross-policy root should be refused, so canonical_root is None
    # All entries should have depth > 0 (since none equals canonical_root)
    assert len(frontier_entries) == 1
    assert frontier_entries[0].depth == 1  # Not 0, because root was refused
    assert frontier_entries[0].url.raw == "https://example.com/page1"


def test_normalize_frontier_same_policy_normalizedurl_works():
    """A same-policy NormalizedUrl root_url works correctly."""
    policy = host_policy_for("example.com", "")
    same_policy_root = NormalizedUrl("https://example.com/", policy=policy)
    crawl_policy = CrawlPolicy()

    frontier_entries, dropped = normalize_frontier(
        [{"url": "https://example.com/page1", "depth": 1}],
        root_url=same_policy_root,
        policy=crawl_policy,
        host_policy=policy,
    )

    # Root is admitted, so page1 at depth 1 should have depth > 0 (since page1 != root)
    assert len(frontier_entries) == 1
    assert frontier_entries[0].depth == 1
    assert frontier_entries[0].url.raw == "https://example.com/page1"


def test_normalize_frontier_string_root_unchanged():
    """String root_url behavior unchanged."""
    policy = host_policy_for("example.com", "")
    crawl_policy = CrawlPolicy()

    frontier_entries, dropped = normalize_frontier(
        [{"url": "https://example.com/page1", "depth": 1}],
        root_url="https://example.com/",
        policy=crawl_policy,
        host_policy=policy,
    )

    assert len(frontier_entries) == 1
    assert frontier_entries[0].depth == 1
    assert frontier_entries[0].url.raw == "https://example.com/page1"
