"""One admission door for every sitemap loc: same-site only, at any depth.

``resolve`` admits any public host, so the site filter is the real boundary."""

from __future__ import annotations

from crawlutron.transport.fetch_helpers import fetch_sitemap_urls
from tests._fetch_doubles import FetcherDouble
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical

_INDEX_OPEN = '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
_URLSET_OPEN = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'


def _index(*children: str) -> str:
    inner = "".join(f"<sitemap><loc>{child}</loc></sitemap>" for child in children)
    return f"{_INDEX_OPEN}{inner}</sitemapindex>"


def _urlset(*locs: str) -> str:
    inner = "".join(f"<url><loc>{loc}</loc></url>" for loc in locs)
    return f"{_URLSET_OPEN}{inner}</urlset>"


def _fetcher(routes: dict[str, str]) -> FetcherDouble:
    """A routed sitemap origin; an unscripted loc answers a page in its own origin,
    so a leaked child shows up as a page in the result instead of a silent skip."""

    def answer(url, *_args):
        body = routes.get(url.raw, _urlset(f"{url.origin}/leaked"))
        return (200, body, "application/xml")

    return FetcherDouble(answer)


class TestForeignLocsAreRefused:
    """A loc on another registrable domain never becomes a fetch or a page."""

    async def test_cross_site_index_child_is_refused(self):
        """A foreign ``<sitemap>`` child of an index is not fetched."""
        root = canonical("http://scope-index.test/sitemap.xml")
        fetcher = _fetcher(
            {
                root.raw: _index("https://evil.example/child.xml", "http://scope-index.test/own.xml"),
                "http://scope-index.test/own.xml": _urlset("http://scope-index.test/page"),
            }
        )

        out = await fetch_sitemap_urls(fetcher, root, 10, host_policy=UNRESTRICTED_HOST_POLICY)

        assert not any("evil.example" in call for call in fetcher.calls), fetcher.calls
        assert out == {(canonical("http://scope-index.test/page"), None)}

    async def test_cross_site_page_loc_is_refused(self):
        """A foreign page ``<loc>`` in a sitemap is dropped, not returned for fetching."""
        root = canonical("http://scope-pages.test/sitemap.xml")
        fetcher = _fetcher({root.raw: _urlset("http://scope-pages.test/keep", "https://evil.example/taken")})

        out = await fetch_sitemap_urls(fetcher, root, 10, host_policy=UNRESTRICTED_HOST_POLICY)

        assert out == {(canonical("http://scope-pages.test/keep"), None)}, out


class TestSameSiteLocsStillWork:
    """The filter is a site boundary, not a host pin: it must stay quiet here."""

    async def test_subdomain_child_of_the_same_site_is_fetched(self):
        """A child on ``sub.<site>`` shares the registrable domain and is walked."""
        root = canonical("http://scope-sub.test/sitemap.xml")
        child = canonical("http://sub.scope-sub.test/sub.xml")
        fetcher = _fetcher(
            {
                root.raw: _index(child.raw),
                child.raw: _urlset("http://sub.scope-sub.test/page"),
            }
        )

        out = await fetch_sitemap_urls(fetcher, root, 10, host_policy=UNRESTRICTED_HOST_POLICY)

        assert out == {(canonical("http://sub.scope-sub.test/page"), None)}, out

    async def test_unparseable_child_is_skipped_not_fatal(self):
        """A loc no URL parser admits is dropped; its same-site siblings still resolve."""
        root = canonical("http://scope-parse.test/sitemap.xml")
        fetcher = _fetcher(
            {
                root.raw: _index(
                    "javascript:alert(1)",
                    "mailto:owner@example.com",
                    "http://scope-parse.test/good.xml",
                ),
                "http://scope-parse.test/good.xml": _urlset("http://scope-parse.test/page"),
            }
        )

        out = await fetch_sitemap_urls(fetcher, root, 10, host_policy=UNRESTRICTED_HOST_POLICY)

        assert out == {(canonical("http://scope-parse.test/page"), None)}, out
        assert not any("mailto" in call for call in fetcher.calls), fetcher.calls
