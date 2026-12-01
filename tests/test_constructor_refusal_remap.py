"""The constructor boundary: a foreign ValueError becomes ``invalid_url``.

Only a refusal-shaped literal leaves as itself, so no foreign message reaches the wire.
"""

import pytest

import safe_url.normalized_url as normalized_url
from safe_url.normalized_url import NormalizedUrl
from tests._policy_factories import UNRESTRICTED_HOST_POLICY


def _foreign(_host: str) -> str:
    raise ValueError("foreign programming bug")


def _refusal(_host: str) -> str:
    raise ValueError("unsupported_scheme")


def test_a_foreign_value_error_becomes_invalid_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """A collaborator's ValueError leaves as invalid_url, never its own message."""
    monkeypatch.setattr(normalized_url, "idna_host", _foreign)
    with pytest.raises(ValueError) as raised:
        NormalizedUrl("http://example.com/", policy=UNRESTRICTED_HOST_POLICY)
    assert str(raised.value) == "invalid_url"


def test_a_refusal_shaped_literal_passes_through_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """A declared refusal keeps its own classification instead of collapsing."""
    monkeypatch.setattr(normalized_url, "idna_host", _refusal)
    with pytest.raises(ValueError) as raised:
        NormalizedUrl("http://example.com/", policy=UNRESTRICTED_HOST_POLICY)
    assert str(raised.value) == "unsupported_scheme"
