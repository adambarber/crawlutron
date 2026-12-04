"""Single place request-side browser-render options merge over server
defaults into :class:`crawlutron.models.RenderOptions`; capture is pipeline-owned
on the crawl path, payload is the caller's ``include_html`` via :func:`policy_wants_html`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, TypedDict, cast

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_policy_vocabulary import (
    bounded_knob_table,
    close_browser_profile_vocabulary,
)
from crawlutron.models.json_value import JsonValue
from crawlutron.models.render_options import RenderOptions
from crawlutron.vocabulary.limits import MAX_HTTP_TIMEOUT_SECONDS, MAX_RETRIES

if TYPE_CHECKING:
    from collections.abc import Mapping

    from crawlutron.models.browser_profile_record import BrowserProfileRecord

__all__ = ["RenderOptionsWire", "policy_wants_html", "policy_wants_markdown", "resolve_render_options"]


class RenderOptionsWire(TypedDict, total=False):
    """The render knobs a caller may send; open-keyed so unknown keys never reach RenderOptions.

    ``browser_profile`` travels separately: the resolver validates and types it.
    """

    timeout_seconds: int
    max_retries: int
    respect_robots: bool
    include_html: bool
    include_text: bool


def _pick(
    request: Mapping[str, JsonValue] | None,
    defaults: Mapping[str, JsonValue],
    key: str,
) -> JsonValue | None:
    """Caller value wins; an explicit ``None`` counts as absent (raw-dict
    callers send nulls for knobs they did not set; excluding them is the
    pydantic layer's job, and the resolver is below that layer)."""
    if request is not None and request.get(key) is not None:
        return request[key]
    return defaults.get(key)


def _refuse_boolean_knob(key: str, value: JsonValue) -> None:
    """A boolean answers yes/no, never how many: ``bool`` is an ``int`` subclass,
    so a bare ``isinstance`` check would admit ``True`` as the number 1.
    """
    if isinstance(value, bool):
        raise ValueError(f"{key} must be a number, not a boolean, got {value!r}")


def resolve_render_options(
    request_options: Mapping[str, JsonValue] | None,
    defaults: Mapping[str, JsonValue] | None = None,
) -> RenderOptions:
    """Merge caller render options over server defaults -- caller wins, an explicit ``None`` counts as absent.

    Unknown keys are ignored (a stale client's removed knob keeps working);
    ``browser_profile`` is forwarded as a defensive copy so worker knobs stay reachable.
    """
    request: Mapping[str, JsonValue] = request_options or {}
    base: Mapping[str, JsonValue] = defaults or {}
    kwargs: RenderOptionsWire = {}
    # The clamp binds the CALLER's side only -- the defaults side is
    # operator/policy-owned and ceilinged by its own validators already.
    timeout = request.get("timeout_seconds")
    _refuse_boolean_knob("timeout_seconds", timeout)
    if isinstance(timeout, (int, float, str)):
        seconds = int(timeout)
        if seconds < 1:
            raise ValueError(f"timeout_seconds must be >= 1, got {seconds}")
        kwargs["timeout_seconds"] = min(seconds, MAX_HTTP_TIMEOUT_SECONDS)
    elif isinstance(base_timeout := base.get("timeout_seconds"), (int, float, str)):
        kwargs["timeout_seconds"] = int(base_timeout)
    retries = request.get("max_retries")
    _refuse_boolean_knob("max_retries", retries)
    if isinstance(retries, (int, float, str)):
        count = int(retries)
        if count < 0:
            raise ValueError(f"max_retries must be >= 0, got {count}")
        kwargs["max_retries"] = min(count, MAX_RETRIES)
    elif isinstance(base_retries := base.get("max_retries"), (int, float, str)):
        kwargs["max_retries"] = int(base_retries)
    for key in ("respect_robots", "include_html", "include_text"):
        value = _pick(request, base, key)
        if value is not None:
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be a boolean, got {value!r}")
            kwargs[key] = value
    # The vocabulary authority is the render edge's validation boundary: unknown
    # keys, over-ceiling knobs, and off-vocabulary values all refuse here (422).
    raw_profile = _pick(request, base, "browser_profile")
    profile = dict(raw_profile) if isinstance(raw_profile, dict) else {}
    close_browser_profile_vocabulary(profile)
    # A string-shaped knob slips the authority's numeric refusal (consumers coerce
    # it, so the ceiling applies here); non-numeric strings refuse like garbage.
    for key, ceiling in bounded_knob_table():
        if isinstance(knob := profile.get(key), str):
            try:
                profile[key] = min(float(knob), ceiling)
            except ValueError:
                raise ValueError(f"{key} must be a number, got {knob!r}") from None
    return RenderOptions(**kwargs, browser_profile=cast("BrowserProfileRecord", profile))


def policy_wants_html(policy: CrawlPolicy) -> bool:
    """The caller's payload knob: keep raw HTML or strip it, read once via
    ``policy.browser_profile["include_html"]``. Strip sites call this to avoid
    drift — the sole reading of that field allowed outside this module.
    """
    return bool(policy.browser_profile.get("include_html", True))


def policy_wants_markdown(policy: CrawlPolicy) -> bool:
    """The caller's payload knob: keep extracted markdown or drop it, read once via
    ``policy.browser_profile["include_markdown"]``. Opt-in: absent is None on the
    record and the wire; sole reader of that field outside this module.
    """
    return bool(policy.browser_profile.get("include_markdown", False))
