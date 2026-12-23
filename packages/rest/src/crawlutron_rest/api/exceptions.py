"""Exception handlers that normalize all errors to the ``ErrorResponse`` shape.

Extracted from ``crawlutron/main.py`` so the FastAPI app factory stays thin.
"""

from __future__ import annotations

import inspect
import logging
import types
from contextvars import ContextVar
from typing import Annotated, cast, get_args, get_origin, get_type_hints

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.params import Depends
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from crawlutron.models.error_response import ErrorEnvelope
from crawlutron.models.json_value import JsonValue
from crawlutron.runtime.logging_config import TRACEBACK, redact_traceback
from crawlutron.service.error_rendering import (
    error_envelope,
    redact_urls_in_text,
    render_error,
)
from crawlutron.service.errors import (
    BROWSER_POOL_MESSAGE,
    BrowserPoolUnavailable,
    DomainError,
    ErrorDoor,
    validation_refusal,
)
from crawlutron.service.field_hints import LocRoot, validation_refusal_for
from crawlutron.storage.ids import new_request_id
from crawlutron_rest.api.security_headers import SECURITY_HEADERS

logger = logging.getLogger(__name__)

# Private: a public constant would grow this module's declared surface budget (#1375).
_INTERNAL_ERROR_MESSAGE = "Unhandled exception in request handling"


#: Synthetic code for an HTTPException whose detail is not envelope-shaped: a
#: declared code, not http_<status>, so details carries the numeric status.
MALFORMED_DETAIL_CODE = "malformed_error_detail"

# The request the current handler is answering, as (redacted path, method): set
# around the funnel call so the warning can name its subject without a signature change.
_request_context: ContextVar[tuple[str, str] | None] = ContextVar(
    "crawlutron_rest_malformed_detail_request", default=None
)


def _internal_error_response() -> JSONResponse:
    """The one last-resort 500: the internal-error envelope plus the static headers.

    Starlette's own server-error path bypasses this module, so the header write lives
    here as well as in the middleware; one helper keeps the three branches identical.
    """
    return JSONResponse(
        status_code=500,
        content=error_envelope("internal_error", _INTERNAL_ERROR_MESSAGE),
        headers=dict(SECURITY_HEADERS),
    )


def error_envelope_from_detail(detail: object, status_code: int) -> ErrorEnvelope:
    """The only way an ``HTTPException`` detail becomes an error envelope.

    Conforming detail (built by ``http_error``) unwraps 1:1; anything else is logged
    loudly and answered with the synthetic code plus numeric status, not a laundered message.
    """
    if isinstance(detail, dict) and "code" in detail and "message" in detail:
        return error_envelope(str(detail["code"]), str(detail["message"]), detail.get("details"))
    fields: dict[str, object] = {"status_code": status_code, "detail_type": type(detail).__name__}
    context = _request_context.get()
    if context is not None:
        fields["path"], fields["method"] = context
    logger.warning("non_envelope_http_exception", extra=fields)
    return error_envelope(MALFORMED_DETAIL_CODE, "Request failed", {"status_code": status_code})


def http_error(status_code: int, code: str, message: str, details: JsonValue | None = None) -> HTTPException:
    """HTTPException carrying a conforming envelope (use instead of literals)."""
    return HTTPException(status_code=status_code, detail=error_envelope(code, message, details))


def validation_http_error(error: ValueError) -> HTTPException:
    rendered = render_error(validation_refusal(error), ErrorDoor.REST)
    return http_error(422, "validation_error", rendered.message, rendered.details)


def browser_pool_unavailable(message: str | None = None) -> BrowserPoolUnavailable:
    """The 503 pool-down error: render endpoints and the crawl executor share
    one code + canonical message; only the pool-exhausted site overrides."""
    return BrowserPoolUnavailable(message)


def _annotation_and_metadata(annotation: object) -> tuple[object, tuple[object, ...]]:
    """Unwrap nested ``Annotated`` aliases into the base annotation plus its metadata."""
    metadata: list[object] = []
    current = annotation
    while get_origin(current) is Annotated:
        args = get_args(current)
        current = args[0]
        metadata.extend(args[1:])
    return current, tuple(metadata)


def _body_model(request: Request) -> type[BaseModel] | None:
    """The endpoint's single ``BaseModel``-annotated body parameter, or None."""
    route = request.scope.get("route")
    if not isinstance(route, APIRoute):
        return None
    signature = inspect.signature(route.endpoint)
    annotations = {
        name: parameter.annotation
        for name, parameter in signature.parameters.items()
        if parameter.annotation is not inspect.Parameter.empty
    }
    holder = types.SimpleNamespace(
        __annotations__=annotations,
        __globals__=getattr(route.endpoint, "__globals__", {}),
    )
    hints = get_type_hints(holder, include_extras=True)
    candidates: list[type[BaseModel]] = []
    for name, parameter in signature.parameters.items():
        annotation = hints.get(name)
        if annotation is None or isinstance(parameter.default, Depends):
            continue
        base, metadata = _annotation_and_metadata(annotation)
        if not (isinstance(base, type) and issubclass(base, BaseModel)):
            continue
        if any(isinstance(item, Depends) for item in metadata):
            continue
        candidates.append(base)
    return candidates[0] if len(candidates) == 1 else None


async def validation_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Standardize on the ``ErrorResponse`` shape and strip pydantic internals.

    Extra-field errors carry the nearest accepted field spelling as ``hint``; every other
    error is unchanged. One shared core owner builds the entries and the canonical message.
    """
    if not isinstance(exc, RequestValidationError):
        return _internal_error_response()
    model = _body_model(request)
    refusal = validation_refusal_for(cast(ValidationError, exc), model, root=LocRoot.BODY)
    rendered = render_error(refusal, ErrorDoor.REST)
    return JSONResponse(status_code=rendered.status, content=rendered.envelope)


async def http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Unwrap ``{"detail": ...}`` to ``{code, message, details}``.

    isinstance uses Starlette's base HTTPException so framework and FastAPI exceptions
    (a Starlette child) stay on the unwrap; anything else is a 500 envelope.
    """
    if not isinstance(exc, StarletteHTTPException):
        logger.error(
            "unhandled_request_error",
            extra={
                "request_id": new_request_id(),
                "path": redact_urls_in_text(str(request.url.path)),
                "method": request.method,
                "error_detail": redact_urls_in_text(str(exc)),
                TRACEBACK: redact_traceback(exc),
            },
        )
        return _internal_error_response()
    detail = getattr(exc, "detail", None)
    headers = getattr(exc, "headers", None)
    if exc.status_code == 404 and not (isinstance(detail, dict) and "code" in detail):
        # The route miss (#2320): decided before laundering, so an expected unknown
        # path never reaches the malformed-detail warning.
        from crawlutron.discovery.links import DISCOVERY_LINKS

        content = error_envelope("not_found", "Request path not found", dict(DISCOVERY_LINKS))
    else:
        # The warning's subject: redacted at the set site, so the record names the
        # request without carrying its secrets.
        token = _request_context.set((redact_urls_in_text(str(request.url.path)), request.method))
        try:
            content = error_envelope_from_detail(detail, exc.status_code)
        finally:
            _request_context.reset(token)
    return JSONResponse(status_code=exc.status_code, content=content, headers=headers)


async def domain_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Map a typed service refusal to the wire envelope (status, code, message, details)."""
    if not isinstance(exc, DomainError):
        return _internal_error_response()
    rendered = render_error(exc, ErrorDoor.REST)
    return JSONResponse(status_code=rendered.status, content=rendered.envelope)


__all__ = [
    "BROWSER_POOL_MESSAGE",
    "MALFORMED_DETAIL_CODE",
    "browser_pool_unavailable",
    "domain_error_handler",
    "error_envelope",
    "error_envelope_from_detail",
    "http_error",
    "http_exception_handler",
    "validation_exception_handler",
    "validation_http_error",
]
