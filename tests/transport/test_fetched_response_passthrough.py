"""#2037: ``FetchedResponse`` falls through to ``raw`` without recursing through itself."""

from __future__ import annotations

import dataclasses

import pytest

from crawlutron.transport.http_response import FetchedResponse
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl


@dataclasses.dataclass
class _Raw:
    """A response carrying one attribute beyond the five the wrapper claims."""

    status_code: int = 200
    headers: dict[str, str] = dataclasses.field(default_factory=lambda: {"content-type": "text/html"})
    body: bytes = b"ok"
    final_url: NormalizedUrl = dataclasses.field(
        default_factory=lambda: NormalizedUrl("http://example.com/", policy=HostPolicy.unrestricted())
    )
    elapsed_ms: int = 3
    retry_after: int | None = 7


def test_an_unclaimed_attribute_falls_through_to_the_raw_response():
    """Kills the mutant that returns ``None`` instead of delegating to ``raw``."""
    assert FetchedResponse.of(_Raw()).retry_after == 7


def test_a_wrapper_without_raw_raises_instead_of_recursing():
    """Kills the mutant that reads ``self.raw``, which re-enters ``__getattr__`` forever."""
    orphan = FetchedResponse.__new__(FetchedResponse)
    with pytest.raises(AttributeError):
        _ = orphan.retry_after
