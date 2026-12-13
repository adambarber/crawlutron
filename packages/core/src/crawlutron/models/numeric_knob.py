"""Numeric wire knobs answer how many, never yes or no."""

from __future__ import annotations

from typing import Annotated

from pydantic import BeforeValidator, Field

from crawlutron.vocabulary.limits import (
    DEFAULT_SEARCH_LIMIT,
    MAX_HTTP_TIMEOUT_SECONDS,
    MAX_JOB_LIST_LIMIT,
    MAX_RETRIES,
    MAX_SEARCH_LIMIT,
)

__all__ = [
    "JobPageLimit",
    "NumericFloat",
    "NumericInt",
    "RenderMaxRetries",
    "RenderTimeoutSeconds",
    "SearchPageLimit",
    "refuse_boolean_numeric",
]


def refuse_boolean_numeric[T](value: T) -> T:
    """Refuse a boolean before pydantic's lax mode coerces ``True`` to 1.

    ``bool`` is an ``int`` subclass, so a duration or count knob would otherwise
    accept a yes/no answer and silently buy a one-second budget or zero retries.
    """
    if isinstance(value, bool):
        raise ValueError(f"must be a number, not a boolean, got {value!r}")
    return value


#: A whole-number knob that refuses booleans. The validator sits on the ``int`` branch,
#: and a bound declared after it would reach JSON schema as a raw ``ge`` kwarg.
NumericInt = Annotated[int, BeforeValidator(refuse_boolean_numeric)]
NumericFloat = Annotated[float, BeforeValidator(refuse_boolean_numeric)]

#: A page size for the job listing, declared once for the tool body and GET /v1/jobs.
JobPageLimit = Annotated[
    int | None,
    Field(ge=1, le=MAX_JOB_LIST_LIMIT, description="Page size; the caller's default when omitted."),
    BeforeValidator(refuse_boolean_numeric),
]

#: A page size for web search: the endpoint takes a page, never the provider fan-out.
SearchPageLimit = Annotated[
    int | None,
    Field(
        ge=1,
        le=100,
        description="Maximum results to return. Defaults to the engine's page size of "
        f"{DEFAULT_SEARCH_LIMIT}, clamped to its ceiling of {MAX_SEARCH_LIMIT}.",
    ),
    BeforeValidator(refuse_boolean_numeric),
]

#: ``/v1/render`` navigation timeout: below 1 is refused, and the server clamps above its ceiling.
RenderTimeoutSeconds = Annotated[
    int | None,
    Field(
        ge=1,
        description="Per-render navigation timeout in seconds; below 1 is refused and values "
        f"above {MAX_HTTP_TIMEOUT_SECONDS} are clamped to it.",
    ),
    BeforeValidator(refuse_boolean_numeric),
]

#: ``/v1/render`` retry count: negative counts are refused, and the server clamps above its ceiling.
RenderMaxRetries = Annotated[
    int | None,
    Field(
        ge=0,
        description="Maximum retries for a transient render failure; negative counts are "
        f"refused and values above {MAX_RETRIES} are clamped to it.",
    ),
    BeforeValidator(refuse_boolean_numeric),
]
