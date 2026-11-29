"""Response for a rotated caller key: the generated secret is handed back once."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class RotatedKey(BaseModel):
    """The newly generated credential; repr never exposes it."""

    model_config = ConfigDict(extra="ignore")

    status: str
    key_id: str
    secret: str = Field(repr=False)
