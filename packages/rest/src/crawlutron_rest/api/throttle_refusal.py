"""The anonymous meter's refusal rendering: one JSON-RPC envelope per surface family.

Split from ``throttle`` along the seam between metering and wire shaping (#2238): the
meter decides *whether* to refuse, this module decides what the refusal looks like.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi.responses import JSONResponse

if TYPE_CHECKING:
    from crawlutron_rest.api.throttle import Throttled


def refuse(t: Throttled, *, metered: bool) -> JSONResponse:
    """The refusal body for one metered path, with its ``Retry-After`` window."""
    from crawlutron_mcp.constants import THROTTLED
    from crawlutron_mcp.protocol import error_response
    from crawlutron_rest.api.exceptions import error_envelope

    if metered:
        from crawlutron.service.error_rendering import MachineCode

        content: object = error_response(
            None, THROTTLED, t.refusal_message, data={"code": MachineCode.THROTTLED.value}
        )
    else:
        content = error_envelope(t.refusal_code, t.refusal_message)
    return JSONResponse(
        status_code=t.refusal_status,
        headers={"Retry-After": str(int(t.refusal_window_seconds))},
        content=content,
    )
