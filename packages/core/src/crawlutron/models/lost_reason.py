"""Why a lease keeper declared its job claim lost (#2218)."""

from enum import StrEnum

__all__ = ["LostReason"]


class LostReason(StrEnum):
    """The typed cause of a lost claim; a storage hiccup is never one."""

    RENEWAL_REFUSED = "renewal_refused"
    UNCONFIRMED_EXPIRED = "unconfirmed_expired"
    KEEPER_CRASHED = "keeper_crashed"
