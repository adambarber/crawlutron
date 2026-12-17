"""The pre-flight admission response: verdict, per-check breakdown, canonical form.

Every member of the breakdown reuses the existing admission refusal vocabulary
(the constructor's own reasons plus robots); nothing policy-internal is echoed.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from safe_url.normalized_url import NormalizedUrl

#: The refusal vocabulary the endpoint reports, one spelling of the constructor's
#: reasons plus the robots arm.
AdmitReason = Literal[
    "invalid_url",
    "unsupported_scheme",
    "userinfo_refused",
    "ipvfuture_refused",
    "invalid_port",
    "invalid_idn_host",
    "host_denied",
    "host_not_allowed",
    "private_network_target",
    "port_denied",
    "port_not_allowed",
    "robots_disallowed",
]

#: The per-check table: key order is the order the checks run; None is a pass.
AdmitChecks = dict[str, AdmitReason | None]

#: One check's tri-state: ran and passed, ran and refused with a reason, or never ran.
AdmitCheckState = Annotated[str, Field(pattern=r"^(pass|not_run|refused:[a-z_]+)$")]

#: The per-check state table: key order mirrors ``checks``.
AdmitCheckStates = dict[str, AdmitCheckState]


class AdmitResponse(BaseModel):
    """The admission verdict with the per-check reason table."""

    model_config = ConfigDict(extra="allow")

    admitted: bool = Field(..., description="Whether the URL would be admitted for a fetch.")
    classification: Annotated[
        AdmitReason | None, Field(description="The refusal classification; None when admitted.")
    ] = None
    canonical_url: Annotated[
        NormalizedUrl | None,
        Field(description="The canonical form; present only when the URL itself is valid."),
    ] = None
    checks: AdmitChecks = Field(..., description="Per-check reasons; None where the check passed.")
    check_states: AdmitCheckStates = Field(
        ..., description="Per-check tri-state: pass, refused:<reason>, or not_run."
    )
    robots_truncated: Annotated[
        bool | None,
        Field(
            description=(
                "Whether the robots rule set was capped when check_robots ran; "
                "null when the check did not run."
            ),
        ),
    ] = None


__all__ = [
    "AdmitCheckState",
    "AdmitCheckStates",
    "AdmitChecks",
    "AdmitReason",
    "AdmitResponse",
]
