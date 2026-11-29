"""Empty body for POST /v1/keys/{key_id}/rotate: the store generates the secret."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class KeyRotateRequest(BaseModel):
    """A rotation carries no caller-chosen key material."""

    model_config = ConfigDict(extra="forbid")
