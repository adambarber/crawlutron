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
from crawlutron.models.search_request import SearchRequest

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

_PROFILE_KNOBS = (
    "lazy_scroll_steps",
    "lazy_scroll_delay_seconds",
    "cookie_harvest_timeout_seconds",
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

    def test_an_explicit_null_option_stays_absent(self) -> None:
        """Kills a door that refuses or drops an explicit wire ``null``."""
        options = RenderOptionsRequest.model_validate({"timeout_seconds": None, "max_retries": None})
        assert options.timeout_seconds is None
        assert options.max_retries is None

    def test_an_integral_float_option_validates_as_its_whole_number(self) -> None:
        """Kills a door that refuses every float: ``3.0`` is a whole number."""
        options = RenderOptionsRequest.model_validate({"timeout_seconds": 3.0, "max_retries": 2.0})
        assert options.timeout_seconds == 3
        assert options.max_retries == 2


def _policy_boolean_error(section: str, key: str, bad: bool):
    with pytest.raises(ValidationError) as caught:
        CrawlPolicy.model_validate({section: {key: bad}})
    return caught


class TestCrawlPolicyLimitsNumericKnobs:
    """The crawl-policy limits model carries the sibling numeric knobs."""

    @pytest.mark.parametrize("key", _LIMIT_KNOBS)
    @pytest.mark.parametrize("bad", [True, False])
    def test_a_boolean_limit_is_a_validation_error(self, key: str, bad: bool) -> None:
        caught = _policy_boolean_error("limits", key, bad)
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

    def test_an_integral_float_limit_validates_as_its_whole_number(self) -> None:
        """Kills a door that refuses every float: ``3.0`` is a whole number."""
        limits = CrawlPolicyLimits.model_validate({"max_depth": 3.0, "challenge_wait_seconds": 4.0})
        assert limits.max_depth == 3
        assert limits.challenge_wait_seconds == 4


class TestBrowserProfileNumericKnobs:
    """The profile's numeric keys answer how many: a boolean must not become one."""

    @pytest.mark.parametrize("key", _PROFILE_KNOBS)
    @pytest.mark.parametrize("bad", [True, False])
    def test_a_boolean_profile_knob_is_a_validation_error(self, key: str, bad: bool) -> None:
        caught = _policy_boolean_error("browser_profile", key, bad)
        assert "must be a number, not a boolean" in str(caught.value)

    @pytest.mark.parametrize("key", _PROFILE_KNOBS)
    def test_a_real_number_profile_knob_still_validates(self, key: str) -> None:
        profile = CrawlPolicy.model_validate({"browser_profile": {key: 2}}).browser_profile
        assert dict(profile)[key] == 2


class TestSearchRequestLimitKnob:
    """The /v1/search result count is a number: a boolean must not become one result."""

    @pytest.mark.parametrize("bad", [True, False])
    def test_a_boolean_limit_is_a_validation_error(self, bad: bool) -> None:
        with pytest.raises(ValidationError) as caught:
            SearchRequest.model_validate({"query": "anything", "limit": bad})
        _assert_boolean_refusal(caught, "limit")

    def test_an_integral_float_limit_validates_as_its_whole_number(self) -> None:
        assert SearchRequest.model_validate({"query": "q", "limit": 5.0}).limit == 5

    def test_a_numeric_string_limit_still_validates_as_its_number(self) -> None:
        assert SearchRequest.model_validate({"query": "q", "limit": "5"}).limit == 5

    def test_an_explicit_null_limit_stays_absent(self) -> None:
        assert SearchRequest.model_validate({"query": "q", "limit": None}).limit is None
