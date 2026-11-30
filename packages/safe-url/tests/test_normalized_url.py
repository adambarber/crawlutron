"""Admission rebinds a crossing NormalizedUrl to the door's policy; resolve admits
under the caller's policy, never the anchor's.
"""

from __future__ import annotations

import pytest

from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl, admit_or_none

UNRESTRICTED = HostPolicy.unrestricted()
STRICT = HostPolicy.from_strings("example.com", "")
INSIDE = "https://example.com/page"
OUTSIDE = "https://outside.example/page"


def _admitted(url: str, *, policy: HostPolicy) -> NormalizedUrl:
    admitted = admit_or_none(url, policy=policy)
    assert admitted is not None, f"{url} must admit under {policy}"
    return admitted


def test_admit_or_none_cross_policy_object_carries_the_receiving_policy():
    """An unrestricted object re-admitted under a strict door carries the door's policy,
    so it cannot resolve outside that door -- no object escapes with a different policy."""
    crossing = _admitted(INSIDE, policy=UNRESTRICTED)
    admitted = admit_or_none(crossing, policy=STRICT)
    assert admitted is not None
    assert admitted is not crossing
    assert admitted.policy is STRICT
    assert admitted.resolve(OUTSIDE) is None


def test_admit_or_none_cross_policy_object_outside_host_is_refused():
    """An unrestricted object for a host the strict door does not list is refused."""
    crossing = _admitted(OUTSIDE, policy=UNRESTRICTED)
    assert admit_or_none(crossing, policy=STRICT) is None


def test_admit_or_none_same_policy_identity_is_preserved():
    """Same policy: identity is preserved, no reconstruction."""
    original = _admitted(INSIDE, policy=STRICT)
    assert admit_or_none(original, policy=STRICT) is original


@pytest.mark.parametrize(
    ("candidate", "policy", "expect_admitted"),
    [
        (INSIDE, STRICT, True),
        (None, STRICT, False),
        ("", STRICT, False),
        (OUTSIDE, STRICT, False),
        (_admitted(OUTSIDE, policy=UNRESTRICTED), STRICT, False),
        (_admitted(INSIDE, policy=STRICT), STRICT, True),
    ],
)
def test_admit_or_none_boundary_matrix(candidate, policy, expect_admitted):
    """String, None, empty, cross-policy object, same-policy object: each cell
    admits only when the receiving policy allows it."""
    result = admit_or_none(candidate, policy=policy)
    if expect_admitted:
        assert result is not None
        assert result.policy is policy
    else:
        assert result is None


def test_resolve_defaults_to_the_anchor_policy():
    """resolve without a policy argument admits under this URL's own policy."""
    anchor = _admitted(INSIDE, policy=STRICT)
    assert anchor.resolve("/other") is not None
    assert anchor.resolve(OUTSIDE) is None


def test_resolve_admits_under_the_caller_policy_when_passed():
    """A stricter anchor does not drop a link the caller's policy admits."""
    anchor = _admitted(INSIDE, policy=STRICT)
    admitted = anchor.resolve(OUTSIDE, policy=UNRESTRICTED)
    assert admitted is not None
    assert admitted.policy is UNRESTRICTED
