from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from crawlutron.models.numeric_knob import JobPageLimit, refuse_boolean_numeric


class JobListRequest(BaseModel):
    """Request body for the MCP ``list_jobs`` tool, mirroring GET /v1/jobs' query page."""

    model_config = ConfigDict(extra="forbid")

    limit: JobPageLimit = None
    offset: Annotated[
        int,
        Field(ge=0, description="Rows to skip before this page."),
        BeforeValidator(refuse_boolean_numeric),
    ] = 0
