"""Bounded recursive crawl, robots filtering, sitemap seeding, and memory-strip.

Uses a deterministic in-process fake fetcher (no real network I/O) plus one
real-server smoke test.
"""

from crawlutron.models.json_value import JsonValue
from tests._crawl_runners import run_scoped_crawl
from tests._fetcher_factories import (
    LINKED_PAIR_LIMITS,
    crawled_results,
    crawled_urls,
    site_linking_to,
    xml_page,
)
from tests._host_assert import host_in


async def _recursive_pages_crawl(max_depth: int, policy: dict[str, JsonValue]):
    return await crawled_results(
        _recursive_pages(),
        limits={"max_depth": max_depth, "max_pages": 10},
        policy=policy,
    )


def _recursive_pages() -> dict[str, tuple[int, str, str]]:
    return {
        "/": (200, '<html><body><p>root page</p><a href="/a">/a</a></body></html>', "text/html"),
        "/a": (200, "<html><body><p>hello</p></body></html>", "text/html"),
    }


def _assert_memory_stripped(out) -> None:
    """Every result must have dropped html/text but kept its markdown.

    The non-empty check is the half that matters: the loop passes vacuously on
    an empty result list, which is what a crawl that found nothing hands back.
    """
    assert out["results"], "the crawl returned nothing, so nothing was stripped"
    for result in out["results"]:
        assert result.html is None
        assert result.text is None
        assert result.markdown is not None


class TestRecursiveCrawl:
    async def test_max_depth_one_discovers_links(self):
        pages = site_linking_to("/a", "/b")
        out = await crawled_results(pages, limits=LINKED_PAIR_LIMITS)
        assert out["submitted_count"] == 1
        urls = {r.normalized_url.raw for r in out["results"] if r.normalized_url is not None}
        assert host_in(urls, "example.com")
        assert "http://example.com/a" in urls
        assert "http://example.com/b" in urls

    async def test_max_pages_bounds_recursion(self):
        pages = site_linking_to("/a", "/b", "/c")
        out = await crawled_results(pages, limits={"max_depth": 2, "max_pages": 2})
        assert len(out["results"]) <= 2

    async def test_wire_edge_defaults_an_absent_cap_but_keeps_a_stated_zero(self):
        """Omission is the only shape the wire edge replaces: a stated 0 is unbounded.

        The engine reads 0 as no cap, so substituting a budget for a stated 0 would
        silently bound a site an operator asked to be unbounded.
        """
        from crawlutron.admission.policy import DEFAULT_MAX_PAGES, validate_wire_policy
        from crawlutron.models.crawl_policy import CrawlPolicy as PolicyModel

        limits_annotation = PolicyModel.model_fields["limits"].annotation
        assert limits_annotation is not None
        assert limits_annotation.model_fields["max_pages"].default == 0, (
            "the model default is the 'unbounded' sentinel the wire edge must not rewrite"
        )
        assert validate_wire_policy({"limits": {}}).limits.max_pages == DEFAULT_MAX_PAGES
        assert validate_wire_policy({"limits": {"max_pages": 0}}).limits.max_pages == 0

    async def test_scope_limits_discovered_links(self):
        urls = await run_scoped_crawl(scope="https://example.com/keep/")
        assert "http://example.com/keep/x" in urls
        assert "http://example.com/drop/y" not in urls

    async def test_robots_disallows_link(self):
        pages = {
            "/robots.txt": (200, "User-agent: *\nDisallow: /private\n", "text/plain"),
            "/": (
                200,
                '<html><body><a href="/public">pub</a><a href="/private">priv</a></body></html>',
                "text/html",
            ),
            "/public": (200, "<html>pub</html>", "text/html"),
            "/private": (200, "<html>priv</html>", "text/html"),
        }
        urls = set(
            await crawled_urls(pages, limits={"max_depth": 1, "max_pages": 10, "respect_robots": True})
        )
        assert "http://example.com/public" in urls
        assert "http://example.com/private" not in urls

    async def test_robots_disallows_seed_url(self):
        pages = {
            "/robots.txt": (200, "User-agent: *\nDisallow: /seed\n", "text/plain"),
            "/": (200, "<html>home</html>", "text/html"),
            "/seed": (200, "<html>seed</html>", "text/html"),
        }
        out = await crawled_results(
            pages, url="http://example.com/seed", limits={"max_depth": 0, "respect_robots": True}
        )
        result = out["results"][0]
        assert result.classification == "robots_disallowed"
        assert result.status == "skipped"

    async def test_sitemap_seeding(self):
        pages = {
            "/": (200, "<html>home</html>", "text/html"),
            "/sitemap.xml": (
                200,
                "<urlset><url><loc>http://example.com/s1</loc></url><url><loc>http://example.com/s2</loc></url></urlset>",
                "application/xml",
            ),
            "/s1": (200, "<html>s1</html>", "text/html"),
            "/s2": (200, "<html>s2</html>", "text/html"),
        }
        urls = set(
            await crawled_urls(pages, limits=LINKED_PAIR_LIMITS, policy={"discovery": {"sitemaps": True}})
        )
        assert "http://example.com/s1" in urls
        assert "http://example.com/s2" in urls

    async def test_memory_strip_when_include_html_false(self):
        pages = {
            "/": (200, '<html><body><p>root page</p><a href="/a">/a</a></body></html>', "text/html"),
            "/a": (200, "<html><body><p>hello</p></body></html>", "text/html"),
        }
        out = await crawled_results(
            pages,
            limits=LINKED_PAIR_LIMITS,
            policy={"browser_profile": {"include_html": False, "include_markdown": True}},
        )
        _assert_memory_stripped(out)

    async def test_text_strip_when_include_text_false(self):
        """The text knob owns text at every depth: html survives, only text clears."""
        pages = _recursive_pages()

        async def run(max_depth):
            return await crawled_results(
                pages,
                limits={"max_depth": max_depth, "max_pages": 10},
                policy={"browser_profile": {"include_text": False, "include_markdown": True}},
            )

        for max_depth in (0, 1):
            out = await run(max_depth)
            assert out["results"], f"depth {max_depth} returned nothing, so nothing was stripped"
            for result in out["results"]:
                assert result.text is None
                assert result.html is not None, "the html knob was on, so html must survive"
                assert result.markdown is not None, "markdown is its own field and is never stripped"


class TestRecursiveCrawlServer:
    async def test_real_server_recursive_follows_links(self, base_url):
        from tests._fetcher_factories import run_crawl_async

        payload: dict[str, JsonValue] = {
            "url": f"{base_url}/",
            "policy": {
                "strategies": ["HTTP_DECLARED_CRAWLER"],
                "limits": {"max_depth": 1, "max_pages": 10},
            },
        }
        response = await run_crawl_async(payload)
        urls = {r.normalized_url.raw for r in response["results"] if r.normalized_url is not None}
        assert base_url + "/" in urls  # #520: the root slash survives on the raw
        assert base_url + "/page2" in urls

    async def test_memory_strip_both_modes_include_html_false(self):
        # html/text must be stripped inside the loop for both the recursive and non-recursive branches, not
        # retained for the whole crawl.
        async def run(max_depth):
            return await _recursive_pages_crawl(
                max_depth,
                {"browser_profile": {"include_html": False, "include_markdown": True}},
            )

        for max_depth in (0, 1):
            _assert_memory_stripped(await run(max_depth))


async def test_real_sitemap_parser_feeds_scope_filtered_recursive_crawl():
    pages = {
        "/": (200, "<html>home</html>", "text/html"),
        "/sitemap.xml": xml_page(
            "<sitemapindex><sitemap><loc>https://example.com/child-sitemap.xml</loc></sitemap></sitemapindex>"
        ),
        "/child-sitemap.xml": xml_page(
            "<urlset>"
            "<url><loc>https://example.com/keep?utm_source=test</loc></url>"
            "<url><loc>https://example.com/keep/</loc></url>"
            "<url><loc>https://example.com/drop</loc></url>"
            "</urlset>"
        ),
        "/keep": (200, "<html>keep</html>", "text/html"),
        "/drop": (200, "<html>drop</html>", "text/html"),
    }
    normalized = await crawled_urls(
        pages,
        url="https://example.com/",
        limits=LINKED_PAIR_LIMITS,
        policy={"discovery": {"sitemaps": True}, "scope": "https://example.com/keep/"},
    )

    assert normalized.count("https://example.com/keep/") == 1
    assert "https://example.com/drop" not in normalized
