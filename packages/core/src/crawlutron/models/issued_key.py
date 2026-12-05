from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from crawlutron.models.quota_count import QuotaCount


class IssuedKey(BaseModel):
    """A newly issued key: the one moment the secret is visible.

    Only the minted fields are echoed; the stored hash, stamp and rotation
    columns belong to the record, not to the issuance response.
    """

    model_config = ConfigDict(extra="ignore")

    key_id: str
    label: str = ""
    secret: str = Field(repr=False)
    max_pages: QuotaCount = 0
    max_concurrency: QuotaCount = 0
