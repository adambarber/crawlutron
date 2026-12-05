from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from crawlutron.admission.policy import DEFAULT_MAX_PAGES

# Anonymous is a first-class bounded identity (capability defaults).
DEFAULT_ANONYMOUS_MAX_PAGES = DEFAULT_MAX_PAGES
DEFAULT_ANONYMOUS_MAX_CONCURRENCY = 4


class CallerIdentity(BaseModel):
    """Who a request crawls as: a verified key or the anonymous caller.

    Quotas ride on the identity so admission checks one value, not two lookups.
    A zero quota means unbounded; a negative quota is unconstructible.
    """

    model_config = ConfigDict(extra="ignore")

    caller_id: str = ""
    authenticated: bool = False
    max_pages: Annotated[int, Field(ge=0)] = DEFAULT_ANONYMOUS_MAX_PAGES
    max_concurrency: Annotated[int, Field(ge=0)] = DEFAULT_ANONYMOUS_MAX_CONCURRENCY
