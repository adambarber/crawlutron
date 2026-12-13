"""One document, one page identity: the extract sitemap door and the transport walk agree.

Scope: a bare ``<loc>`` (no attributes, no internal whitespace) under same-site admission;
the walk admits no attributes and filters cross-site children, the extract door does not.
"""

from __future__ import annotations

from crawlutron.transport.fetch_helpers import fetch_sitemap_urls
from crawlutron_extract import extract_sitemap_locs
from tests._fetch_doubles import FetcherDouble
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical

_URLSET_OPEN = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
_INDEX_OPEN = '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'


def _urlset(*locs: str) -> str:
    inner = "".join(f"<url><loc>{loc}</loc></url>" for loc in locs)
    return f"{_URLSET_OPEN}{inner}</urlset>"


def _index(*children: str) -> str:
    inner = "".join(f"<sitemap><loc>{child}</loc></sitemap>" for child in children)
    return f"{_INDEX_OPEN}{inner}</sitemapindex>"


def _fetcher(routes: dict[str, str]) -> FetcherDouble:
    """A routed sitemap origin; an unrouted loc answers a page in its own origin, so a
    leaked child shows up as a page instead of a silent skip."""

    def answer(url, *_args):
        return (200, routes.get(url.raw, _urlset(f"{url.origin}/leaked")), "application/xml")

    return FetcherDouble(answer)


async def _walked_pages(body: str, root_raw: str, routes: dict[str, str]) -> set[str]:
    """The page identities the transport walk returns for one document."""
    root = canonical(root_raw)
    fetched = await fetch_sitemap_urls(
        _fetcher({root.raw: body, **routes}), root, 10, host_policy=UNRESTRICTED_HOST_POLICY
    )
    return {url.raw for url, _ in fetched}


def test_entity_encoded_whitespace_normalises_like_literal_whitespace():
    """Mutation: unescaping AFTER the collapse reds this; the two locs diverge.

    The decode precedes the collapse so an entity-spelled newline folds exactly
    like a literal one, keeping one page to one identity.
    """
    literal = _urlset("http://scope-ws.test/p?a=1\nb=2")
    spelled = _urlset("http://scope-ws.test/p?a=1&#10;b=2")
    expected = ["http://scope-ws.test/p?a=1+b%3D2"]
    assert [loc.raw for loc in extract_sitemap_locs(literal)[0]] == expected
    assert [loc.raw for loc in extract_sitemap_locs(spelled)[0]] == expected


async def test_an_entity_spelled_page_loc_keeps_the_identity_the_walk_fetches():
    """Mutation: deleting the extract door's unescape reds this, not the walk.

    The walk already decodes the entity, so today one page arrives as ``?b=1`` and
    ``?amp%3Bc=2&b=1`` -- two keys for the page the crawl path fetched once.
    """
    body = _urlset(
        "http://scope-parity-page.test/p?b=1&amp;c=2", "http://scope-parity-page.test/p?b=1&#38;c=2"
    )
    pages = await _walked_pages(body, "http://scope-parity-page.test/sitemap.xml", {})
    locs, _ = extract_sitemap_locs(body)
    assert {loc.raw for loc in locs} == pages == {"http://scope-parity-page.test/p?b=1&c=2"}


async def test_an_entity_spelled_child_sitemap_is_the_child_the_walk_fetches():
    """The child list is the walk's own next node: both name the same sitemap URL.

    Mutation: without the extract door's unescape the child admits as
    ``s2.xml?a=1&amp%3Bb=2``, a sitemap the walk never requests.
    """
    child = "http://scope-parity-child.test/s2.xml?a=1&b=2"
    body = _index("http://scope-parity-child.test/s2.xml?a=1&amp;b=2")
    pages = await _walked_pages(
        body,
        "http://scope-parity-child.test/sitemap.xml",
        {child: _urlset("http://scope-parity-child.test/page")},
    )
    _, children = extract_sitemap_locs(body)
    assert [c.raw for c in children] == [child]
    assert pages == {"http://scope-parity-child.test/page"}
