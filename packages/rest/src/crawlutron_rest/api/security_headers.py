"""The hardening perimeter every REST response carries (#2217).

One door: the three static headers on every response, plus ``Cache-Control: no-store``
when the response model declares a hidden field -- the marker for a body carrying a secret.
"""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import BaseModel
from starlette.middleware.base import RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

#: Refuse MIME sniffing, framing, and referrer leakage on every response.
SECURITY_HEADERS: Mapping[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


def _declares_secret(model: object) -> bool:
    """Whether a response model hides a field from its repr -- the secret marker.

    Derived from the model, never a path list: a new response model that hides a field
    joins the no-store rule for free. A list door would need its element type walked.
    """
    if not (isinstance(model, type) and issubclass(model, BaseModel)):
        return False
    return any(field.repr is False for field in model.model_fields.values())


async def install_security_headers(request: Request, call_next: RequestResponseEndpoint) -> Response:
    """Set the static headers on every response, and no-store on a secret-bearing one.

    Registered outermost, so a refusal raised by a sibling middleware still rides the
    perimeter; the last-resort 500 bypasses every user middleware and sets the constant itself.
    """
    response = await call_next(request)
    response.headers.update(dict(SECURITY_HEADERS))
    if _declares_secret(getattr(request.scope.get("route"), "response_model", None)):
        response.headers["Cache-Control"] = "no-store"
    return response


__all__ = ["SECURITY_HEADERS", "install_security_headers"]
