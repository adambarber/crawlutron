"""Retrospective explain request: one request id plus bounded pagination."""

from __future__ import annotations

from typing import Annotated as FieldGroup

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from crawlutron.models.numeric_knob import refuse_boolean_numeric
from crawlutron.vocabulary import limits


class ExplainRunRequest(BaseModel):
    """One stored crawl asked of the retrospective explain door."""

    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(..., min_length=1, description="Request identifier of the stored crawl.")
    limit: FieldGroup[
        int,
        Field(ge=1, le=limits.MAX_JOB_LIST_LIMIT, description="Page size of the explain page list."),
        BeforeValidator(refuse_boolean_numeric),
    ] = limits.DEFAULT_JOB_LIST_LIMIT
    offset: FieldGroup[
        int,
        Field(ge=0, description="Pages to skip before this page."),
        BeforeValidator(refuse_boolean_numeric),
    ] = 0


__all__ = ["ExplainRunRequest"]
