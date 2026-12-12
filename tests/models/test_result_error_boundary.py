"""A result error field is a taxonomy member at its boundary, and the wire names
an exception's type rather than printing its message: the message is free-form
state that carries URLs and tokens, and no spelling test can tell which.
"""

from __future__ import annotations

import dataclasses
from typing import cast

import pytest

from crawlutron.models.taxonomy import CrawlError
from crawlutron.safety.json_safe import dump_json
from crawlutron.transport.results import engine_result_from_exception
from tests._policy_factories import canonical
from tests._result_builders import crawl_result, engine_result

_LEAKY_URL = "https://user:hunter2@example.test/x?token=abc123"


def _raw_exception() -> OSError:
    return OSError(f"connect failed for {_LEAKY_URL}")


def _error_from_an_unvalidated_shape() -> CrawlError:
    """A value the declared type forbids, arriving as an unvalidated shape would deliver
    it: the boundary's refusal is the behavior under test, so the cast models the arrival
    instead of widening the field."""
    return cast("CrawlError", _raw_exception())


def test_an_attempt_refuses_a_raw_exception_at_its_boundary():
    attempt = crawl_result("https://example.test/a").attempt

    with pytest.raises(ValueError, match="not a member of its declared Literal"):
        _ = dataclasses.replace(attempt, error=_error_from_an_unvalidated_shape())


def test_an_engine_result_refuses_a_raw_exception_at_its_boundary():
    result = engine_result("https://example.test/a", "rendered", links=["https://example.test/b"])

    with pytest.raises(ValueError, match="not a member of its declared Literal"):
        _ = dataclasses.replace(result, error=_error_from_an_unvalidated_shape())


def test_the_wire_names_the_exception_type_and_never_its_message():
    """The REST and MCP doors publish ``CrawlResult.error``, which reads through the
    attempt. A value that reached it anyway is named, never printed."""
    result = crawl_result("https://example.test/a")
    object.__setattr__(result.attempt, "error", _raw_exception())

    wire = dump_json({"error": result.error})

    assert wire == '{"error": {"exception_type": "builtins.OSError"}}'


def test_the_chokepoint_publishes_the_code_and_no_exception_text_at_all():
    """One strategy exception becomes a taxonomy member; neither the message nor the
    type rides the wire, because the classifier is what the caller reads."""
    result = engine_result_from_exception(
        error=_raw_exception(),
        original_url="https://example.test/a",
        normalized_url=canonical("https://example.test/a"),
        strategy=None,
    )

    wire = dump_json({"error": result.error, "diagnostics": result.diagnostics})

    assert result.error is not None
    assert f'"error": "{result.error}"' in wire
    assert "hunter2" not in wire
    assert "OSError" not in wire
