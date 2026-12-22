"""Exception handlers that normalize all errors to the ``ErrorResponse`` shape.

Extracted from ``crawlutron/main.py`` so the FastAPI app factory stays thin.
"""

from __future__ import annotations

import logging
from contextvars import ContextVar
from typing import Annotated, cast, get_args, get_origin

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from crawlutron.models.error_response import ErrorEnvelope
from crawlutron.models.json_value import JsonValue
from crawlutron.runtime.logging_config import TRACEBACK, redact_traceback
from crawlutron.service.error_rendering import (
    ErrorDoor,
    error_envelope,
    redact_urls_in_text,
    render_error,
)
from crawlutron.service.errors import (
    BROWSER_POOL_MESSAGE,
    BrowserPoolUnavailable,
    DomainError,
    validation_refusal,
)
from crawlutron.service.field_hints import accepted_keys_for, nearest_accepted_field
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


def _strip_annotated(annotation: object) -> object:
    if get_origin(annotation) is Annotated:
        return get_args(annotation)[0]
    return annotation


def _unwrap_model(node: object) -> type[BaseModel] | None:
    if not isinstance(node, dict):
        return None
    cls = node.get("cls")
    if isinstance(cls, type) and issubclass(cls, BaseModel):
        return cls
    return _unwrap_model(node.get("schema"))


def _model_from_type_adapter(core_schema: dict[str, object]) -> type[BaseModel] | None:
    cls = _unwrap_model(core_schema)
    if cls is not None:
        return cls
    if core_schema.get("type") != "definitions":
        return None
    ref_schema = core_schema.get("schema", {})
    if not isinstance(ref_schema, dict) or ref_schema.get("type") != "definition-ref":
        return None
    ref = str(ref_schema.get("schema_ref", ""))
    definitions = core_schema.get("definitions")
    if not isinstance(definitions, list):
        return None
    for definition in definitions:
        if isinstance(definition, dict) and definition.get("ref") == ref:
            cls = _unwrap_model(definition)
            if cls is not None:
                return cls
    return None


def _body_model(request: Request) -> type[BaseModel] | None:
    route = request.scope.get("route")
    if not isinstance(route, APIRoute):
        return None
    for param in route.dependant.body_params:
        type_adapter = getattr(param, "_type_adapter", None)
        if type_adapter is None:
            continue
        core_schema = getattr(type_adapter, "core_schema", None)
        if not isinstance(core_schema, dict):
            continue
        annotation = _model_from_type_adapter(core_schema)
        if annotation is not None:
            return annotation
    return None


def _accepted_keys(model: type[BaseModel], path: list[str] | tuple[str, ...]) -> set[str]:
    for segment in path:
        field = model.model_fields.get(segment)
        if field is None:
            break
        candidate = _strip_annotated(field.annotation)
        if not (isinstance(candidate, type) and issubclass(candidate, BaseModel)):
            break
        model = candidate
    return set(model.model_fields)


def _field_hint_for(
    err: dict[str, object], model: type[BaseModel] | None
) -> tuple[str | None, tuple[str, ...] | None, bool]:
    if err.get("type") != "extra_forbidden":
        return None, None, False
    loc = err.get("loc")
    if not isinstance(loc, (list, tuple)) or not loc or loc[0] != "body":
        return None, None, False
    offending = loc[-1]
    if not isinstance(offending, str):
        return None, None, False
    keys = _accepted_keys(model, cast("list[str]", list(loc[1:-1]))) if model is not None else set()
    return nearest_accepted_field(offending, keys), accepted_keys_for(keys), True


async def validation_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Standardize on the ``ErrorResponse`` shape and strip pydantic internals.

    Extra-field errors carry the nearest accepted field spelling as ``hint`` (and the
    accepted key set when it is small enough to render); every other error is unchanged.
    """
    if not isinstance(exc, RequestValidationError):
        return _internal_error_response()
    model = _body_model(request)
    sanitized: list[JsonValue] = []
    for err in exc.errors():
        entry: dict[str, object] = {"loc": list(err.get("loc") or []), "msg": err.get("msg")}
        hint, accepted, computed = _field_hint_for(cast("dict[str, object]", err), model)
        if computed:
            entry["hint"] = hint
            if accepted is not None:
                entry["accepted"] = list(accepted)
        sanitized.append(cast("JsonValue", entry))
    rendered = render_error(validation_refusal(exc, errors=sanitized), ErrorDoor.REST)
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
