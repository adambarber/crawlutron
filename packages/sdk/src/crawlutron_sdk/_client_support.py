"""Response and query helpers shared by the sync and async SDK facades."""

from __future__ import annotations

import math
from urllib.parse import quote, urlencode

import httpx

from crawlutron_sdk.numeric import _refuse_boolean_numeric


def str_key_dict(data: object) -> dict[str, object]:
    """Coerce a JSON object to string keys without changing its values."""
    if not isinstance(data, dict):
        return {}
    return {str(key): value for key, value in data.items()}


def json_body(response: httpx.Response) -> dict[str, object]:
    """Decode a response body; a non-JSON error body keeps its HTTP status.

    The empty body is handled by the ``except`` arm: ``response.json()`` raises
    ``ValueError`` on an empty body, so there is no uncapped ``.content`` read.
    """
    try:
        data = response.json()
    except ValueError:
        return {}
    return str_key_dict(data)


def retry_wait(response: httpx.Response) -> float:
    """Clamp a numeric Retry-After header to [0, 30] seconds; default 2."""
    retry_after = response.headers.get("Retry-After")
    try:
        wait_seconds = float(retry_after) if retry_after is not None else 2.0
    except ValueError:
        return 2.0
    if not math.isfinite(wait_seconds):
        return 2.0
    return max(0.0, min(wait_seconds, 30.0))


#: Methods a 429/503 answer may be re-sent for: replaying one creates nothing, so
#: the same request twice is the same request. A POST is answered exactly once.
IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "DELETE"})


def retry_gate(method: str, response: httpx.Response) -> bool:
    """Whether a 429/503 answer to ``method`` earns another send (idempotent only)."""
    return method.upper() in IDEMPOTENT_METHODS and response.status_code in (429, 503)


def payload_dict(payload: object) -> dict[str, object]:
    """Serialize a pydantic model to a plain JSON-ready dictionary."""
    dump = getattr(payload, "model_dump", None)
    if callable(dump):
        return str_key_dict(dump())
    return {}


def explain_run_path(request_id: str, limit: int | None, offset: int) -> str:
    """The retrospective explain path with a quoted id and optional page query."""
    return f"/v1/explain/{quote(request_id, safe='')}{job_list_query(limit, offset)}"


def explain_query(
    url: str,
    check_robots: bool,
    scope: str | None,
    max_pages: int,
    occupied_pages: int,
) -> str:
    """The prospective explain query string: url and the robots flag, optional knobs when set."""
    _refuse_boolean_numeric(max_pages)
    _refuse_boolean_numeric(occupied_pages)
    params: list[tuple[str, str]] = [
        ("url", url),
        ("check_robots", "true" if check_robots else "false"),
    ]
    if scope is not None:
        params.append(("scope", scope))
    if max_pages:
        params.append(("max_pages", str(max_pages)))
    if occupied_pages:
        params.append(("occupied_pages", str(occupied_pages)))
    return "?" + urlencode(params)


def job_list_query(limit: int | None, offset: int) -> str:
    """Build the optional limit/offset query for a job listing.

    A boolean is refused here rather than forwarded as ``?limit=True`` for the
    service to reject: ``bool`` is an ``int`` subclass, so nothing else stops it.
    """
    _refuse_boolean_numeric(limit)
    _refuse_boolean_numeric(offset)
    parts = [f"limit={limit}"] if limit is not None else []
    parts += [f"offset={offset}"] if offset else []
    return f"?{'&'.join(parts)}" if parts else ""
