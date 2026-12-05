"""CallerIdentity quota bounds: a negative quota must be unrepresentable."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from crawlutron.models.caller_identity import CallerIdentity
from crawlutron.service.caller_auth import check_page_quota, resolve_page_limit


def test_a_negative_page_quota_is_refused_by_the_model():
    with pytest.raises(ValidationError):
        CallerIdentity(max_pages=-1)


def test_a_negative_concurrency_quota_is_refused_by_the_model():
    with pytest.raises(ValidationError):
        CallerIdentity(max_concurrency=-1)


def test_a_negative_quota_never_resolves_to_unbounded():
    with pytest.raises(ValidationError):
        resolve_page_limit(CallerIdentity(max_pages=-1), 0)


def test_zero_still_means_unbounded():
    caller = CallerIdentity(max_pages=0, max_concurrency=0)

    assert resolve_page_limit(caller, 0) == 0
    check_page_quota(caller, 10_000)
