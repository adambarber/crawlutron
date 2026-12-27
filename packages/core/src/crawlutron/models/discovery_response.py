from __future__ import annotations

from typing import Annotated, NotRequired, TypedDict

from pydantic import BaseModel, Field

PolicyFileShaField = Annotated[
    str | None,
    Field(exclude_if=lambda value: value is None, description="Loaded policy file SHA-256."),
]


class DiscoveryPayload(TypedDict):
    """The raw well-known discovery record: what discovery_payload builds.

    The declaration of record: the validated twin below redeclares these fields
    and the surface-contract invariant proves the two field sets agree.
    """

    service: str
    version: str
    policy_schema_version: str
    policy_file_sha256: NotRequired[str | None]
    links: dict[str, str]
    recommended_endpoints: list[str]
    description: str
    # auth: caller-identity story; is_operator_sealed: the sealed keys-door flag.
    auth: dict[str, str]
    is_operator_sealed: bool


class DiscoveryResponse(BaseModel):
    """The validated wire record.

    ``auth`` is the caller-identity story; ``is_operator_sealed`` whether the
    operator token is unset (the keys door refuses everything).
    """

    service: str
    version: str
    policy_schema_version: str
    policy_file_sha256: PolicyFileShaField = None
    links: dict[str, str]
    recommended_endpoints: list[str]
    description: str
    auth: dict[str, str]
    is_operator_sealed: bool


class PolicyFileDiscoveryField(TypedDict, total=False):
    """The optional discovery field carrying the loaded policy file's digest."""

    policy_file_sha256: str | None


def policy_file_discovery_field(sha256: str | None) -> PolicyFileDiscoveryField:
    """The discovery field for ``sha256``; an unloaded policy contributes no key."""
    if sha256 is None:
        return {}
    return {"policy_file_sha256": sha256}


#: The wire contract the two arms above must agree on; DiscoveryPayload is the
#: declaration of record and this tuple pins its key order for the parity check.
DISCOVERY_WIRE_FIELDS = tuple(DiscoveryPayload.__annotations__)
