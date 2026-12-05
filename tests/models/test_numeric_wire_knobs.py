"""Numeric wire knobs refuse booleans before pydantic's lax mode turns them into 1 and 0.

A request body ``{"timeout_seconds": true}`` used to validate and buy a one-second
budget on every real path: the model coerced the boolean before the resolver saw it.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_policy_limits import CrawlPolicyLimits
from crawlutron.models.render_options_request import RenderOptionsRequest
from crawlutron.models.render_request import RenderRequest

_LIMIT_KNOBS = (
    "timeout_seconds",
    "max_retries",
    "challenge_wait_seconds",
    "max_discovered_links",
    "max_depth",
    "max_pages",
    "max_rps",
    "max_content_length_bytes",
    "total_url_budget_seconds",
)


def _render_request(**options: object) -> RenderRequest:
    return RenderRequest.model_validate({"url": "https://example.com/", "options": options})


def _assert_boolean_refusal(caught: pytest.ExceptionInfo[ValidationError], key: str) -> None:
    """The refusal must name the field AND say the value was a boolean.

    A floor refusal would also raise ``ValidationError``, so the message is the
    discriminator between "out of range" and "wrong kind".
    """
    message = str(caught.value)
    assert key in message
    assert "must be a number, not a boolean" in message


class TestRenderRequestNumericKnobs:
    """The /v1/render options model is the wire boundary for the numeric knobs."""

    @pytest.mark.parametrize("key", ["timeout_seconds", "max_retries"])
    @pytest.mark.parametrize("bad", [True, False])
    def test_a_boolean_option_is_a_validation_error(self, key: str, bad: bool) -> None:
        with pytest.raises(ValidationError) as caught:
            _render_request(**{key: bad})
        _assert_boolean_refusal(caught, key)

    def test_real_numbers_still_validate(self) -> None:
        request = _render_request(timeout_seconds=5, max_retries=0)
        assert request.options is not None
        assert request.options.timeout_seconds == 5
        assert request.options.max_retries == 0

    def test_a_numeric_string_still_validates_as_its_number(self) -> None:
        """The fix refuses booleans only: lax coercion of numeric strings stays."""
        request = _render_request(timeout_seconds="5", max_retries="0")
        assert request.options is not None
        assert request.options.timeout_seconds == 5
        assert request.options.max_retries == 0

    def test_an_omitted_option_stays_absent(self) -> None:
        """Absent still means absent: the refusal must not turn ``None`` into a crash."""
        options = RenderOptionsRequest.model_validate({})
        assert options.timeout_seconds is None
        assert options.max_retries is None


class TestCrawlPolicyLimitsNumericKnobs:
    """The crawl-policy limits model carries the sibling numeric knobs."""

    @pytest.mark.parametrize("key", _LIMIT_KNOBS)
    @pytest.mark.parametrize("bad", [True, False])
    def test_a_boolean_limit_is_a_validation_error(self, key: str, bad: bool) -> None:
        with pytest.raises(ValidationError) as caught:
            CrawlPolicy.model_validate({"limits": {key: bad}})
        _assert_boolean_refusal(caught, key)

    def test_real_numbers_still_validate(self) -> None:
        limits: CrawlPolicyLimits = CrawlPolicy.model_validate(
            {"limits": {"timeout_seconds": 5, "max_retries": 0, "max_rps": 2.5}}
        ).limits
        assert limits.timeout_seconds == 5
        assert limits.max_retries == 0
        assert limits.max_rps == 2.5

    def test_an_explicitly_absent_optional_limit_stays_absent(self) -> None:
        """``max_content_length_bytes=None`` is the recommended shape, not a crash."""
        limits = CrawlPolicyLimits.model_validate({"max_content_length_bytes": None})
        assert limits.max_content_length_bytes is None
