"""The PDF extraction fallback runs through the service loop, never a private one.

The extractor is an async door now: a to_thread hop or an asyncio.run loop for it
is the defect (it rebuilds the loop-bound httpx pool), not the offload.
"""

import threading

from crawlutron.models.render_options import RenderOptions
from crawlutron.transport.browser import BrowserRenderer
from safe_url.normalized_url import NormalizedUrl
from tests._assertions import install_to_thread_spy
from tests._browser_doubles import BrowserFakePage, build_pinned_renderer
from tests._policy_factories import UNRESTRICTED_HOST_POLICY

_PDF_URL = "http://93.184.216.34/doc.pdf"  # public IP literal: passes the final-URL SSRF re-check
# The admitted form of the fixture URL: the render body's seam is value-native.
_PDF_VALUE = NormalizedUrl(_PDF_URL, policy=UNRESTRICTED_HOST_POLICY)


class _PdfPage(BrowserFakePage):
    def __init__(self, url: str = _PDF_URL) -> None:
        super().__init__()
        self.url = url

    async def content(self):
        return "<html></html>"

    async def evaluate(self, *a, **k):
        return ""


async def _real_extraction(page, options):
    """Un-stub the builder's canned extraction so the real branch is driven.

    ``build_pinned_renderer`` pins extraction to a success fixture; the
    PDF-offload contract needs the real branch, so both collaborators are swapped.
    """
    html = await BrowserRenderer.extract_html(page) if options.include_html else None
    text = await BrowserRenderer.extract_text(page) if options.include_text else None
    return html, text, "rendered", False


def _looks_like_pdf(url):
    return url.lower().endswith(".pdf")


def _build_pdf_renderer(page):
    return build_pinned_renderer(page, extract=_real_extraction, looks_like_pdf=_looks_like_pdf)


async def _render_pdf(extractor=None):
    """Drive the real PDF fallback at the shared URL."""
    page = _PdfPage()
    renderer = _build_pdf_renderer(page)
    if extractor is not None:
        renderer._pdf_text_extractor = extractor
    return await renderer._render_with_page_unlocked(
        _PDF_VALUE,
        RenderOptions(include_text=True),
        policy=UNRESTRICTED_HOST_POLICY,
    )


class TestPdfExtractorIsOffloaded:
    async def test_pdf_fallback_does_not_evict_the_service_loop_client(self, base_url):
        """#1168: a private asyncio.run loop supersedes the service loop's pooled client."""
        from crawlutron.transport import http_client_pool

        before = http_client_pool.get_async_http_client()
        page = _PdfPage(f"{base_url}/sample_table.pdf")
        renderer = _build_pdf_renderer(page)
        result = await renderer._render_with_page_unlocked(
            NormalizedUrl(page.url, policy=UNRESTRICTED_HOST_POLICY),
            RenderOptions(include_text=True),
            policy=UNRESTRICTED_HOST_POLICY,
        )
        assert (result.metadata or {}).get("extraction_method") == "pdf_text"
        after = http_client_pool.get_async_http_client()
        assert after is before, (
            "the document fetch rebuilt the loop-bound httpx pool and evicted the "
            "service loop's client -- it ran on a private asyncio.run loop"
        )

    async def test_pdf_fallback_awaits_the_extractor_on_the_service_loop(self, monkeypatch):
        seen = install_to_thread_spy(monkeypatch)
        idents: list[int] = []

        async def extractor(url, _timeout_seconds=None):
            # The extractor seam takes the admitted value: the value object carries the policy, and a
            # downloader projects .raw itself.
            assert url == _PDF_VALUE
            idents.append(threading.get_ident())
            return "extracted pdf text"

        result = await _render_pdf(extractor)

        assert (result.metadata or {}).get("extraction_method") == "pdf_text", (
            "the PDF fallback branch never ran -- the test would pass vacuously"
        )
        assert idents == [threading.get_ident()], "the extractor must be awaited on the service loop"
        assert not any("extractor" in name for name in seen), (
            f"the pdf extractor took a to_thread hop: {seen}"
        )

    async def test_result_text_comes_from_the_extractor(self):
        async def extractor(_url, _timeout_seconds=None):
            return "extracted pdf text"

        result = await _render_pdf(extractor)
        assert (result.metadata or {}).get("extraction_method") == "pdf_text"
        assert result.text == "extracted pdf text"
