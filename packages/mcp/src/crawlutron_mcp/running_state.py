"""The answer a replay tool gives while the crawl it reads is still in flight."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class RunningCrawlState(BaseModel):
    """A non-error running answer: poll again with the same tool."""

    status: Literal["running"] = "running"
    request_id: str
    crawl_status: str
