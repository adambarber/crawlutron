"""The wire doors refuse a non-finite JSON constant end to end, not just at parse.

Each caller of a JSON door surfaces the refusal as its own typed error, so a
hostile ``Infinity`` never rides through a door that merely swallows it.
"""

from __future__ import annotations

import pytest

from crawlutron.search.providers import SearchProviderError, parse_provider_json
from crawlutron.service.unified_shaping import extract_llm_metadata


def test_a_provider_body_with_a_nonfinite_value_is_a_provider_error() -> None:
    # The search provider body is untrusted wire JSON: Infinity is refused at
    # the door and surfaces as SearchProviderError, never as a bare value.
    with pytest.raises(SearchProviderError):
        parse_provider_json('{"results": [{"url": "https://a.test", "score": Infinity}]}')


def test_a_provider_body_with_nan_is_a_provider_error() -> None:
    with pytest.raises(SearchProviderError):
        parse_provider_json('{"detail": NaN}')


def test_a_finite_provider_body_still_parses() -> None:
    assert parse_provider_json('{"results": []}') == {"results": []}


def test_json_ld_with_a_nonfinite_value_never_reaches_metadata() -> None:
    # The json_ld door refuses the constant, so the shaping caller drops the
    # key rather than carrying a non-finite number into PageMetadata.
    html = '<html><head><script type="application/ld+json">{"a": Infinity}</script></head></html>'
    metadata = extract_llm_metadata(html, None)
    assert "json_ld" not in metadata


def test_finite_json_ld_still_reaches_metadata() -> None:
    html = '<html><head><script type="application/ld+json">{"a": 1}</script></head></html>'
    metadata = extract_llm_metadata(html, None)
    assert metadata.get("json_ld") == {"a": 1}
