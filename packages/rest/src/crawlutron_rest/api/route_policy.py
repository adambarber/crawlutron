"""The single declared posture of a route (#915).

One value names exactly one thing for auth, metering, readiness gate, and page
quota; the routers carry it and the boot checks derive the facts from it.
"""

from __future__ import annotations

from enum import StrEnum

__all__ = ["RoutePolicy"]


class RoutePolicy(StrEnum):
    """The six postures a route can serve under (#915): PUBLIC, CALLER_READ,
    CALLER_WORK, OPERATOR, OPERATOR_SOFT, SELF_AUTH -- one meaning each for
    auth, metering, the readiness gate and the page quota.
    """

    PUBLIC = "public"
    CALLER_READ = "caller_read"
    CALLER_WORK = "caller_work"
    OPERATOR = "operator"
    OPERATOR_SOFT = "operator_soft"
    SELF_AUTH = "self_auth"
