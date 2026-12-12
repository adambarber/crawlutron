"""The sitemap walk spends one node budget: an index-only tree cannot expand forever."""

from __future__ import annotations

import logging

import pytest

from crawlutron.transport.fetch_helpers import fetch_sitemap_urls
from safe_url.normalized_url import NormalizedUrl
from tests._fetch_doubles import FetcherDouble
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical

_INDEX_OPEN = '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
_URLSET_OPEN = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
_LOGGER = "crawlutron.transport.fetch_helpers"
_TRUNCATED = "sitemap walk truncated"


def _index(*children: str) -> str:
    inner = "".join(f"<sitemap><loc>{child}</loc></sitemap>" for child in children)
    return f"{_INDEX_OPEN}{inner}</sitemapindex>"


def _urlset(*locs: str) -> str:
    inner = "".join(f"<url><loc>{loc}</loc></url>" for loc in locs)
    return f"{_URLSET_OPEN}{inner}</urlset>"


def _routed(routes: dict[str, str]) -> FetcherDouble:
    """A sitemap origin serving ``routes``; anything else answers an empty urlset."""

    def answer(url, *_args):
        return (200, routes.get(url.raw, _urlset()), "application/xml")

    return FetcherDouble(answer)


def _truncation_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if _TRUNCATED in record.getMessage()]


class TestTheNodeBudgetBoundsEveryTreeShape:
    async def test_an_all_index_tree_stops_at_the_budget(self, caplog: pytest.LogCaptureFixture) -> None:
        """Every node is an index, so no page ever accumulates: only a node
        budget stops it, and the stop is reported rather than silent."""
        caplog.set_level(logging.WARNING, logger=_LOGGER)

        def wide(url, *_args):
            stem = url.raw.rsplit("/", 1)[-1].removesuffix(".xml")
            children = [f"{url.origin}/{stem}_{index}.xml" for index in range(2)]
            return (200, _index(*children), "application/xml")

        bounded = canonical("http://budget-wide.test/sitemap.xml")
        fetcher = FetcherDouble(wide)
        out = await fetch_sitemap_urls(
            fetcher,
            bounded,
            10,
            max_depth=6,
            max_urls=10,
            max_documents=8,
            host_policy=UNRESTRICTED_HOST_POLICY,
        )

        assert out == set()
        assert len(fetcher.calls) == 8, fetcher.calls
        assert _truncation_records(caplog), [record.getMessage() for record in caplog.records]

        # The negative control: the same unending tree with a budget it cannot
        # reach spends every node in it, so the budget -- not the depth -- bounds.
        unbounded = canonical("http://budget-open.test/sitemap.xml")
        open_fetcher = FetcherDouble(wide)
        await fetch_sitemap_urls(
            open_fetcher,
            unbounded,
            10,
            max_depth=3,
            max_urls=10,
            max_documents=10_000,
            host_policy=UNRESTRICTED_HOST_POLICY,
        )
        assert len(open_fetcher.calls) > 8, open_fetcher.calls

    async def test_a_mixed_tree_stops_at_the_budget(self, caplog: pytest.LogCaptureFixture) -> None:
        """Pages and indexes share one budget, so neither shape can hide the other."""
        root = canonical("http://budget-mixed.test/sitemap.xml")
        caplog.set_level(logging.WARNING, logger=_LOGGER)
        hub = f"{root.origin}/hub.xml"
        routes = {
            root.raw: _index(f"{root.origin}/a.xml", f"{root.origin}/b.xml", hub),
            hub: _index(f"{root.origin}/c.xml", f"{root.origin}/d.xml"),
            f"{root.origin}/a.xml": _urlset(f"{root.origin}/page-a"),
        }
        fetcher = _routed(routes)

        await fetch_sitemap_urls(
            fetcher,
            root,
            10,
            max_depth=6,
            max_urls=10,
            max_documents=3,
            host_policy=UNRESTRICTED_HOST_POLICY,
        )

        assert len(fetcher.calls) == 3, fetcher.calls
        assert _truncation_records(caplog), [record.getMessage() for record in caplog.records]

    async def test_a_cyclic_index_terminates(self, caplog: pytest.LogCaptureFixture) -> None:
        """A index that points back at its ancestor ends on the visited set, not the clock."""
        root = canonical("http://budget-cycle.test/sitemap.xml")
        second = f"{root.origin}/second.xml"
        caplog.set_level(logging.WARNING, logger=_LOGGER)
        routes = {root.raw: _index(second), second: _index(root.raw)}
        fetcher = _routed(routes)

        out = await fetch_sitemap_urls(
            fetcher,
            root,
            10,
            max_depth=6,
            max_urls=10,
            max_documents=10,
            host_policy=UNRESTRICTED_HOST_POLICY,
        )

        assert out == set()
        assert len(fetcher.calls) == 2, fetcher.calls
        assert not _truncation_records(caplog)


class TestTheBudgetBoundaryIsExact:
    def _chain(self) -> tuple[NormalizedUrl, dict[str, str], str]:
        """root index -> index -> urlset: exactly three nodes for one page."""
        root = canonical("http://budget-chain.test/sitemap.xml")
        second = f"{root.origin}/second.xml"
        leaf = f"{root.origin}/leaf.xml"
        routes = {
            root.raw: _index(second),
            second: _index(leaf),
            leaf: _urlset(f"{root.origin}/page"),
        }
        return root, routes, f"{root.origin}/page"

    async def test_a_walk_that_ends_exactly_at_the_budget_completes(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Three nodes needed, three allowed: the page resolves and nothing is flagged."""
        caplog.set_level(logging.WARNING, logger=_LOGGER)
        root, routes, page = self._chain()
        fetcher = _routed(routes)

        out = await fetch_sitemap_urls(
            fetcher,
            root,
            10,
            max_depth=6,
            max_urls=10,
            max_documents=3,
            host_policy=UNRESTRICTED_HOST_POLICY,
        )

        assert out == {(canonical(page), None)}, out
        assert len(fetcher.calls) == 3, fetcher.calls
        assert not _truncation_records(caplog)

    async def test_one_node_past_the_budget_truncates_and_says_so(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Two nodes allowed, three needed: the third is refused and the log says which."""
        caplog.set_level(logging.WARNING, logger=_LOGGER)
        root, routes, _page = self._chain()
        fetcher = _routed(routes)

        out = await fetch_sitemap_urls(
            fetcher,
            root,
            10,
            max_depth=6,
            max_urls=10,
            max_documents=2,
            host_policy=UNRESTRICTED_HOST_POLICY,
        )

        assert out == set(), out
        assert len(fetcher.calls) == 2, fetcher.calls
        (record,) = _truncation_records(caplog)
        assert "budget 2" in record.getMessage()


class TestAFailedNodeIsRetried:
    async def test_a_failed_node_is_retried_by_a_later_reference(self) -> None:
        """A node that failed is not visited forever: the next reference retries it.

        The index fans 17 children in two batches (``SITEMAP_INDEX_FANOUT`` = 16):
        the flaky child is first in batch one (500) and last in batch two (resolves).
        """
        root = canonical("http://budget-retry.test/sitemap.xml")
        flaky = f"{root.origin}/flaky.xml"
        found = f"{root.origin}/found-after-retry"
        answers = {"flaky": 0}

        def answer(url, *_args):
            if url.raw == flaky:
                answers["flaky"] += 1
                if answers["flaky"] == 1:
                    return (500, "", "application/xml")
                return (200, _urlset(found), "application/xml")
            if url.raw == root.raw:
                fillers = [f"{root.origin}/f{index}.xml" for index in range(15)]
                return (200, _index(flaky, *fillers, flaky), "application/xml")
            return (200, _urlset(), "application/xml")

        out = await fetch_sitemap_urls(FetcherDouble(answer), root, 10, host_policy=UNRESTRICTED_HOST_POLICY)

        assert answers["flaky"] == 2, "the failed node was never retried"
        assert (canonical(found), None) in out
