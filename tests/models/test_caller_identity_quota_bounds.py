"""CallerIdentity quota bounds: a negative or bool quota is unrepresentable."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from crawlutron.models.caller_identity import DEFAULT_ANONYMOUS_MAX_PAGES, CallerIdentity
from crawlutron.service.caller_auth import check_concurrency_quota, check_page_quota, resolve_page_limit
from crawlutron.service.errors import QuotaRefusal


def test_a_negative_page_quota_is_refused_by_the_model():
    with pytest.raises(ValidationError) as raised:
        CallerIdentity(max_pages=-1)
    error = raised.value.errors()[0]
    assert error["loc"] == ("max_pages",)
    assert error["type"] == "greater_than_equal"


def test_a_negative_concurrency_quota_is_refused_by_the_model():
    with pytest.raises(ValidationError) as raised:
        CallerIdentity(max_concurrency=-1)
    error = raised.value.errors()[0]
    assert error["loc"] == ("max_concurrency",)
    assert error["type"] == "greater_than_equal"


def test_a_bool_is_never_a_page_quota():
    with pytest.raises(ValidationError) as raised:
        CallerIdentity(max_pages=True)
    error = raised.value.errors()[0]
    assert error["loc"] == ("max_pages",)
    assert error["type"] == "int_type"


def test_a_bool_is_never_a_concurrency_quota():
    with pytest.raises(ValidationError) as raised:
        CallerIdentity(max_concurrency=True)
    error = raised.value.errors()[0]
    assert error["loc"] == ("max_concurrency",)
    assert error["type"] == "int_type"


def test_a_fractional_page_quota_is_refused_rather_than_truncated():
    with pytest.raises(ValidationError) as raised:
        CallerIdentity(max_pages=2.5)
    error = raised.value.errors()[0]
    assert error["loc"] == ("max_pages",)
    assert error["type"] == "int_type"


def test_an_unexpected_identity_field_is_refused_rather_than_dropped():
    """A typo'd quota is a refusal, never a silently dropped field (``extra=forbid``)."""
    with pytest.raises(ValidationError) as raised:
        CallerIdentity.model_validate({"max_page": 1})
    error = raised.value.errors()[0]
    assert error["loc"] == ("max_page",)
    assert error["type"] == "extra_forbidden"


def test_a_quota_carried_past_validation_is_refused_not_read_as_unbounded():
    """model_copy/model_construct skip validation; a negative quota fails closed."""
    copied = CallerIdentity().model_copy(update={"max_pages": -1, "max_concurrency": -1})
    constructed = CallerIdentity.model_construct(max_pages=-1, max_concurrency=-1)

    assert (copied.max_pages, copied.max_concurrency) == (-1, -1)
    assert (constructed.max_pages, constructed.max_concurrency) == (-1, -1)
    for forged in (copied, constructed):
        with pytest.raises(ValueError):
            resolve_page_limit(forged, 0)
        with pytest.raises(ValueError):
            check_page_quota(forged, 10_000)
        with pytest.raises(ValueError):
            check_concurrency_quota(forged, 10_000)


def test_a_bounded_identity_caps_an_omitted_request_at_its_own_bound():
    caller = CallerIdentity(max_pages=5)

    assert resolve_page_limit(caller, 0) == 5


def test_a_bounded_identity_keeps_a_request_under_its_bound():
    caller = CallerIdentity(max_pages=5)

    assert resolve_page_limit(caller, 3) == 3


def test_an_unbounded_identity_resolves_an_omitted_request_to_the_unbounded_sentinel():
    caller = CallerIdentity(max_pages=0)

    assert resolve_page_limit(caller, 0) == 0


def test_an_anonymous_identity_resolves_an_omitted_request_to_the_bounded_default():
    """Anonymous is bounded: an omitted request takes its capability default."""
    assert resolve_page_limit(CallerIdentity(), 0) == DEFAULT_ANONYMOUS_MAX_PAGES
    assert DEFAULT_ANONYMOUS_MAX_PAGES == 100


def test_check_page_quota_refuses_a_request_past_a_positive_bound():
    caller = CallerIdentity(max_pages=3)

    with pytest.raises(QuotaRefusal) as raised:
        check_page_quota(caller, 4)
    assert caller.max_pages == 3
    assert raised.value.details == {"limit": 3, "requested": 4}


def test_check_page_quota_admits_a_request_at_the_bound():
    check_page_quota(CallerIdentity(max_pages=3), 3)


def test_check_page_quota_never_refuses_an_unbounded_caller():
    check_page_quota(CallerIdentity(max_pages=0), 10_000)
