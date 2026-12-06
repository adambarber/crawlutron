"""The admission kernel's failure detail: the exception TYPE, never a formatted traceback.

The kernel sits below core and cannot call ``safe_url``, and a traceback's message is the one
part that can carry a credential, so a sink here names the type and never the message.
"""

from __future__ import annotations

#: The extra key every failure sink in this package puts its exception detail under.
TRACEBACK_TYPE = "traceback_type"


def failure_extra(exc: BaseException) -> dict[str, str]:
    """The one extra a kernel sink attaches: the exception TYPE, and nothing URL-bearing."""
    return {TRACEBACK_TYPE: type(exc).__name__}


__all__ = ["TRACEBACK_TYPE", "failure_extra"]
