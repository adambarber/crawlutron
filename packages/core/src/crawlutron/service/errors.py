"""Typed domain refusals the service and search layers raise; the HTTP and MCP
doors map them to their own error shapes (#849). The base carries the wire
triplet verbatim — one exception family, no envelope construction below api.
"""

from __future__ import annotations

from enum import StrEnum, auto

from crawlutron.models.json_value import JsonValue
from safe_url.url_redaction import mask_urls_for_display

__all__ = [
    "AuthRefusal",
    "BROWSER_POOL_MESSAGE",
    "BrowserPoolUnavailable",
    "CapacityExceeded",
    "CookieNamespaceRefusal",
    "DomainError",
    "ErrorDoor",
    "JobNotFound",
    "JobStateConflict",
    "KeyVerifyThrottled",
    "QUOTA_EXCEEDED_MESSAGE",
    "QuotaRefusal",
    "RequestNotFound",
    "SearchProviderError",
    "SearchProviderUnavailable",
    "VALIDATION_ERROR_MESSAGE",
    "ValidationRefusal",
    "WatchLimitExceeded",
    "WatchNotFound",
    "is_quota_refusal",
    "replay_retention_refusal",
    "result_store_refusal",
    "validation_message_for",
    "validation_refusal",
]

#: The canonical 503 pool-down message render endpoints and the crawl executor share.
BROWSER_POOL_MESSAGE = "Browser pool is not initialized; the service is starting up or shutting down."

#: One stable quota message; the varying numbers ride in structured details.
QUOTA_EXCEEDED_MESSAGE = "Caller quota exceeded; the configured limit was reached."

#: One validation_error message; the raw error text rides in structured details.
VALIDATION_ERROR_MESSAGE = "Request validation failed"


class ErrorDoor(StrEnum):
    """The four surfaces that render one typed refusal."""

    REST = auto()
    MCP = auto()
    CLI = auto()
    SDK = auto()


class DomainError(Exception):
    """One service refusal: status, code, message, details ride the instance."""

    def __init__(self, status: int, code: str, message: str, details: JsonValue | None = None) -> None:
        super().__init__(message)
        self.http_status = status
        self.code = code
        self.message = message
        self.details = details

    @property
    def status(self) -> int:
        """The HTTP status the doors map this refusal to."""
        return self.http_status


class ValidationRefusal(DomainError):
    """A 422 parameterized-triplet carrier: code/message/details at the raise site."""

    def __init__(
        self, code: str, message: str, details: JsonValue | None = None, *, status: int = 422
    ) -> None:
        super().__init__(status, code, message, details)


class WatchNotFound(DomainError):
    def __init__(self, watch_id: str) -> None:
        super().__init__(404, "not_found", f"Unknown watch_id: {watch_id}")


class WatchLimitExceeded(DomainError):
    def __init__(self, limit: int) -> None:
        super().__init__(429, "watch_limit_exceeded", f"Caller watch limit is {limit}")


class CapacityExceeded(DomainError):
    def __init__(self) -> None:
        super().__init__(
            503,
            "capacity_exceeded",
            "Request refused: active requests are at the configured cap (CRAWLUTRON_MAX_ACTIVE_REQUESTS)",
        )


class KeyVerifyThrottled(DomainError):
    def __init__(self) -> None:
        super().__init__(429, "key_verify_throttled", "Too many failed key verifications; retry later")


class JobNotFound(DomainError):
    def __init__(self, job_id: str) -> None:
        super().__init__(404, "not_found", f"Unknown job_id: {job_id}")


class RequestNotFound(DomainError):
    """A stored-crawl read missed: same 404 triplet the REST replay doors raise."""

    def __init__(self, request_id: str) -> None:
        super().__init__(404, "not_found", f"Unknown or expired request_id: {request_id}")


class JobStateConflict(DomainError):
    def __init__(self, message: str) -> None:
        super().__init__(409, "invalid_state", message)


class BrowserPoolUnavailable(DomainError):
    def __init__(self, message: str | None = None) -> None:
        super().__init__(503, "browser_pool_unavailable", message or BROWSER_POOL_MESSAGE)


class SearchProviderUnavailable(DomainError):
    def __init__(self, message: str) -> None:
        super().__init__(503, "search_provider_unavailable", message)


class SearchProviderError(DomainError):
    def __init__(self, message: str) -> None:
        super().__init__(502, "search_provider_error", message)


class AuthRefusal(DomainError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(401, code, message)


class CookieNamespaceRefusal(DomainError):
    def __init__(self, message: str) -> None:
        super().__init__(422, "anonymous_cookie_namespace", message)


class QuotaRefusal(DomainError):
    def __init__(
        self, message: str | None = None, *, limit: int | None = None, requested: int | None = None
    ) -> None:
        details: JsonValue | None = None
        if limit is not None and requested is not None:
            details = {"limit": limit, "requested": requested}
        super().__init__(429, "quota_exceeded", message or QUOTA_EXCEEDED_MESSAGE, details)


def validation_refusal(
    error: Exception, *, status: int = 422, errors: list[JsonValue] | None = None
) -> ValidationRefusal:
    """The one validation_error triplet: stable message; remedies ride in structured details."""
    entries: list[JsonValue] = errors if errors is not None else [{"msg": str(error)}]
    return ValidationRefusal(
        "validation_error",
        validation_message_for(entries, ErrorDoor.REST),
        {"errors": entries},
        status=status,
    )


def validation_message_for(entries: list[JsonValue], door: ErrorDoor) -> str:
    """One message builder for the REST canonical sentences and MCP located lines."""
    mcp = door is ErrorDoor.MCP
    schema_listing = "; accepted fields are listed in the request schema."
    segments: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        loc = entry.get("loc")
        if mcp and not isinstance(loc, list):
            continue
        location = ".".join(repr(part) for part in loc) if mcp and isinstance(loc, list) else ""
        if mcp and not location:
            location = "''"
        if "hint" in entry:
            field = loc[-1] if isinstance(loc, list) and loc else "?"
            hint = entry["hint"]
            sentence = (
                f"{field!r} is not a field of this request; did you mean {hint!r}?"
                if hint is not None
                else f"{field!r} is not a field of this request{schema_listing}"
            )
            accepted = entry.get("accepted")
            if mcp and isinstance(accepted, list) and accepted:
                sentence = f"{sentence} accepted: {', '.join(str(key) for key in accepted)}"
            segments.append(f"at {location}: {sentence}" if mcp else sentence)
        elif mcp:
            segments.append(f"at {location}: {entry.get('msg', '')}")
    if not segments:
        return VALIDATION_ERROR_MESSAGE
    joiner = "; " if mcp else " "
    return mask_urls_for_display(f"{VALIDATION_ERROR_MESSAGE}: {joiner.join(segments)}")


def is_quota_refusal(exc: object) -> bool:
    """Whether ``exc`` is a caller-quota refusal (429 quota_exceeded): the caller
    is at their own page/concurrency budget, so the guarded work never ran.
    """
    return isinstance(exc, QuotaRefusal)


def result_store_refusal(error: BaseException, *, request_id: str = "") -> DomainError:
    """Typed 507 refusal for a completed response the result store could not retain."""
    from crawlutron.storage.spill_store import PayloadTooLargeError

    if isinstance(error, PayloadTooLargeError):
        code = "result_too_large"
        message = "Crawl response exceeds the result-store retention budget"
    else:
        code = "result_store_refused"
        message = "Crawl response could not be retained for replay"
    return DomainError(
        507,
        code,
        message,
        {"request_id": request_id, "error_type": type(error).__name__},
    )


def replay_retention_refusal(request_id: str, stored_error: str) -> DomainError:
    """Typed 507 refusal when replaying a terminal job whose response was not retained."""
    code = "result_too_large" if "result_too_large" in stored_error else "result_store_refused"
    return DomainError(
        507,
        code,
        f"Crawl result for {request_id} was not retained by the result store",
        {"request_id": request_id, "reason": code},
    )
