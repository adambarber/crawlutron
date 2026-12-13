"""The selection knobs are admitted at the wire, not refused as unknown policy keys.

Ground truth: the crawl is admitted by the live policy model, so a regression that
drops ``css_selector``/``xpath`` from the schema reads as a 422 refusal, not a 200.
"""

from __future__ import annotations

from crawlutron.vocabulary.strategies import HTTP_DECLARED_CRAWLER
from tests.api._asgi_base import _AsgiEndpointTests


class TestSelectionAdmission(_AsgiEndpointTests):
    """A css/xpath request is admitted before any crawl runs."""

    async def test_a_css_selector_request_is_admitted(self):
        """Kills: a policy model that forbids the selector knob (422 instead of a crawl)."""
        response = await self.client.post(
            "/v1/crawl",
            json={
                "url": f"{self.base}/",
                "policy": {"strategies": [HTTP_DECLARED_CRAWLER], "css_selector": "main"},
            },
        )
        assert response.status_code == 200, response.text

    async def test_an_xpath_request_is_admitted(self):
        """Kills: an xpath knob the schema never declares (unknown key, 422)."""
        response = await self.client.post(
            "/v1/crawl",
            json={
                "url": f"{self.base}/",
                "policy": {"strategies": [HTTP_DECLARED_CRAWLER], "xpath": "//main"},
            },
        )
        assert response.status_code == 200, response.text

    async def test_the_retired_dom_extraction_method_is_refused(self):
        """Kills: a ``dom`` member restored to the enum (200 where a 422 is required).

        ``dom`` had no distinct semantics: full, document and dom hashed identically
        (54a6e548b397a6f4), so the value only advertised a path the pipeline lacks.
        """
        response = await self.client.post(
            "/v1/crawl",
            json={
                "url": f"{self.base}/",
                "policy": {"strategies": [HTTP_DECLARED_CRAWLER], "extraction": "dom"},
            },
        )
        assert response.status_code == 422, response.text
        errors = response.json()["details"]["errors"]
        # An unknown-field refusal shares the same ``loc``, so require the value's own message.
        assert any(
            list(error["loc"])[-1] == "extraction" and "document" in error["msg"] for error in errors
        ), response.text

    async def test_the_retired_dom_refusal_is_the_value_not_the_field(self):
        """Kills: a refusal keyed on the field's presence rather than its retired value."""
        response = await self.client.post(
            "/v1/crawl",
            json={
                "url": f"{self.base}/",
                "policy": {"strategies": [HTTP_DECLARED_CRAWLER], "extraction": "full"},
            },
        )
        assert response.status_code == 200, response.text
