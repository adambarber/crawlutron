"""Both extraction link doors and the core wrapper refuse the same hostile shapes."""

from __future__ import annotations

import pytest

from crawlutron.extraction.discovery import extract_discovered_links as core_extract_links
from crawlutron_extract import ExtractLimits, extract
from crawlutron_extract.html_dom import build_dom
from crawlutron_extract.html_links import LinkCollector
from crawlutron_extract.links import extract_discovered_links
from crawlutron_extract.url_carrier import LinkRefusal, admit_caller_visible_link
from safe_url import HostPolicy, NormalizedUrl

_UNRESTRICTED = HostPolicy.unrestricted()
_BASE = NormalizedUrl("https://e.test/page", policy=_UNRESTRICTED)

_REFUSALS = (
    ("https://host/u:CANARY7?@evil.example/x", LinkRefusal.UNPARSEABLE_RAW, "[REDACTED]"),
    ("https://[bad", LinkRefusal.UNPARSEABLE_RAW, "[REDACTED]"),
    ("https://e.test/path\u00a0x", LinkRefusal.UNPARSEABLE_RAW, "[REDACTED]"),
    ("////u:p@h/x", LinkRefusal.UNPARSEABLE_RAW, "[REDACTED]"),
    ("https://host;next=token=CANARY7/x", LinkRefusal.NOT_ADMISSIBLE, "https://[REDACTED]/x"),
    ("https://user:pass@host/x", LinkRefusal.NOT_ADMISSIBLE, "https://[REDACTED]@host/x"),
    ("http://127.0.0.1:9/x", LinkRefusal.NOT_ADMISSIBLE, "http://127.0.0.1:9/x"),
)


def _tree_for(html: str):
    tree, _truncated, _withheld = build_dom(html, 10_000, 10_000)
    return tree


def _collector_for(href: str):
    collector = LinkCollector(ExtractLimits(), _UNRESTRICTED)
    collector.set_base_url(_BASE)
    collector.handle_starttag("a", {"href": href})
    collector.handle_data("l")
    collector.handle_endtag("a")
    return collector.result()


def _package_doors(html: str):
    tokenized, refused = extract_discovered_links(html, "https://e.test/page")
    walked, walked_refused = extract_discovered_links(html, "https://e.test/page", tree=_tree_for(html))
    return tokenized, refused, walked, walked_refused


def _assert_package_doors_refuse(href: str) -> None:
    assert _package_doors(f'<a href="{href}">l</a>') == ([], 1, [], 1)


def _assert_collector_refuses(href: str) -> None:
    assert _collector_for(href) == ([], 1)


_REFUSAL_PARAM = pytest.mark.parametrize(
    ("href", "reason", "markdown_url"), _REFUSALS, ids=lambda row: str(row)[:36]
)


def _assert_extract_refusal(href: str, markdown_url: str) -> None:
    html = f'<a href="{href}">l</a>'
    result = extract(html.encode(), "text/html", url="https://e.test/page")
    assert result.links == [] and result.links_refused == 1
    assert result.markdown == f"[l]({markdown_url})"


@_REFUSAL_PARAM
def test_every_link_refusal_cause_is_typed_and_empty_in_both_doors(
    href: str, reason: LinkRefusal, markdown_url: str
) -> None:
    """Kills mutant: any single raw/not-admissible/canonical guard removed from one link door."""
    admission = admit_caller_visible_link(href, _BASE, _UNRESTRICTED)
    assert admission.url is None
    assert admission.refusal is reason
    html = f'<a href="{href}">l</a>'
    _assert_package_doors_refuse(href)
    _assert_collector_refuses(href)
    _assert_extract_refusal(href, markdown_url)
    core_links, count, truncated = core_extract_links(
        html, NormalizedUrl("https://e.test/page", policy=_UNRESTRICTED)
    )
    assert (core_links, count, truncated) == ([], 0, False)


@_REFUSAL_PARAM
def test_tokenizer_and_tree_doors_both_refuse_each_cause(
    href: str, reason: LinkRefusal, markdown_url: str
) -> None:
    """Kills mutant: a shared-guard removal leaving either package link door admitting."""
    _ = reason, markdown_url
    _assert_package_doors_refuse(href)


@_REFUSAL_PARAM
def test_collector_door_refuses_each_cause(href: str, reason: LinkRefusal, markdown_url: str) -> None:
    """Kills mutant: LinkCollector path bypassing the shared refusal guard."""
    _ = reason, markdown_url
    _assert_collector_refuses(href)


@pytest.mark.parametrize(
    ("href", "admitted", "raw_href"),
    [
        (
            "https://e.test/x?zipcode=90210",
            "https://e.test/x?zipcode=90210",
            "https://e.test/x?zipcode=90210",
        ),
        ("/about", "https://e.test/about", "/about"),
    ],
)
def test_both_doors_admit_and_project_quiet_and_component_masked_links_identically(
    href: str, admitted: str, raw_href: str
) -> None:
    """Kills mutant: one link door admitting raw or masking caller-visible links differently."""
    admission = admit_caller_visible_link(href, _BASE, _UNRESTRICTED)
    assert admission.refusal is None
    assert admission.url is not None and admission.url.raw == admitted
    html = f'<a href="{href}">l</a>'
    tokenized, refused, walked, walked_refused = _package_doors(html)
    for records, refusals in ((tokenized, refused), (walked, walked_refused)):
        assert refusals == 0
        assert [record.normalized_url.raw for record in records] == [admitted]
        assert [record.raw_href for record in records] == [raw_href]
    collected, collector_refused = _collector_for(href)
    assert collector_refused == 0
    assert [url.raw for url in collected] == [admitted]
    result = extract(html.encode(), "text/html", url="https://e.test/page")
    assert [url.raw for url in result.links] == [admitted]
    assert result.links_refused == 0


def test_secret_link_is_refused_before_resolution_while_markdown_masks_components() -> None:
    """Raw predicate before resolve: a secret href never resolves; markdown masks components."""
    href = "https://e.test/x?token=TOK"
    admission = admit_caller_visible_link(href, _BASE, _UNRESTRICTED)
    assert admission.url is None and admission.refusal is LinkRefusal.NOT_ADMISSIBLE
    assert _package_doors(f'<a href="{href}">l</a>') == ([], 1, [], 1)
    assert _collector_for(href) == ([], 1)
    _assert_extract_refusal(href, "https://e.test/x?[REDACTED]")
