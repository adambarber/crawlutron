"""Driver knobs: profiles, launch kwargs, storage validation, scroll bounds.

wall-consumer: the injected sleep is compared against the real time.sleep so a real
wait takes the loop's timer while a test clock runs inline (#1672).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol, TypedDict, TypeVar
from urllib.parse import urlsplit, urlunsplit

from camoufox.async_api import AsyncCamoufox

from crawlutron.config.settings_cache import get_cached_settings
from crawlutron.models.browser_profile_record import BrowserProfileRecord
from crawlutron.vocabulary.browser import BrowserAction
from crawlutron.vocabulary.limits import (
    DEFAULT_LAZY_SCROLL_DELAY_SECONDS,
    DEFAULT_LAZY_SCROLL_STEPS,
    MAX_ACTION_WAIT_SECONDS,
)
from safe_url import is_loopback_bind

if TYPE_CHECKING:
    from crawlutron.config.settings import CrawlerSettings

# Records keep the driver's name: a test pins the refusal's logger, and the
# validator moved here without moving its surface.
logger = logging.getLogger("crawlutron.transport.browser_driver")

#: The numeric knobs a profile carries. Constrained rather than ``float``
#: so ``_clamp_knob`` returns an int for int readers, not a widened float.
_Knob = TypeVar("_Knob", int, float)


def _finite_number(raw: int | float | str) -> bool:
    """Whether raw denotes a finite number: inf/nan are garbage, not extremes.

    An int is finite by value but may not be representable as a float, and every
    consumer coerces to one, so the conversion itself is the test.
    """
    try:
        return math.isfinite(float(raw))
    except (ValueError, OverflowError):
        return False


def _profile_knob[Knob: (int, float)](
    profile: Mapping[str, object],
    key: str,
    default: Knob,
    ceiling: Knob | None,
    coerce: Callable[[int | float | str], Knob],
) -> Knob:
    """Read a non-negative numeric knob from a browser_profile, never raising.

    ``ceiling`` clamps on the way (else ``max(0, value)``). Clamping matters here
    because a profile reaches a renderer as a plain dict, validator long gone.
    """
    try:
        raw = profile.get(key, default)
        if not isinstance(raw, (int, float, str)):
            return default
        if not _finite_number(raw):
            return default
        value = coerce(raw)
    except (TypeError, ValueError):
        return default
    return _clamp_knob(type(default)(max(0, value)), ceiling)


def _profile_int(profile: Mapping[str, object], key: str, default: int, ceiling: int | None = None) -> int:
    """Read a non-negative int knob from a browser_profile, never raising."""
    return _profile_knob(profile, key, default, ceiling, lambda raw: int(raw))


def _profile_float(
    profile: Mapping[str, object], key: str, default: float, ceiling: float | None = None
) -> float:
    """Read a non-negative float knob; the float sibling of ``_profile_int``."""
    return _profile_knob(profile, key, default, ceiling, lambda raw: float(raw))


def _clamp_knob[Knob: (int, float)](value: Knob, ceiling: Knob | None) -> Knob:
    """Hold a knob at its ceiling when it has one, and pass it through when it does not."""
    return value if ceiling is None else min(value, ceiling)


LAZY_SCROLL_STEPS = DEFAULT_LAZY_SCROLL_STEPS


LAZY_SCROLL_DELAY_SECONDS = DEFAULT_LAZY_SCROLL_DELAY_SECONDS


def ACTION_WAIT_MS(action: BrowserAction) -> int:
    """Clamp a caller-supplied ``wait`` timeout the way ``wait_seconds`` is.

    Unbounded values park the render arbitrarily and 0 disables the timeout
    entirely; garbage falls back to the 5s default rather than failing.
    """
    try:
        raw = action.get("timeout", 5000)
        if not isinstance(raw, (int, float, str)) or not _finite_number(raw):
            requested_ms = 5000
        else:
            requested_ms = int(raw)
    except (TypeError, ValueError):
        requested_ms = 5000
    return max(1, min(requested_ms, int(MAX_ACTION_WAIT_SECONDS * 1000)))


def bounded_seconds(raw: object, ceiling: float, default: float = 1.0) -> float:
    """A caller-supplied pause held to ``[0, ceiling]``, never raising.

    A value that is not a number keeps the default; a number too large for a
    float saturates like infinity, and ``nan`` counts as no wait.
    """
    if not isinstance(raw, (int, float, str)):
        return default
    try:
        number = float(raw)
    except OverflowError:
        number = math.inf
    except ValueError:
        return default
    if math.isnan(number):
        return 0.0
    return min(max(number, 0.0), ceiling)


def _refuse_storage_state_without_cache_dir(storage_state: str) -> None:
    """Log why a ``storage_state`` was dropped for lack of a ``cache_dir``: this
    refusal is not "path not allowed" -- an absent allowlist is the actionable
    fact (the old temp-dir allowlist was world-readable).
    """
    logger.warning(
        "browser_storage_state_no_cache_dir",
        extra={
            "storage_state": str(storage_state),
            "detail": (
                "no cache_dir is configured, so there is no allowlist to check this path "
                "against and the storage_state is dropped; set CRAWLUTRON_CACHE_DIR to a "
                "directory this deployment owns and place the file there"
            ),
        },
    )
    return None


class Closable(Protocol):
    """The only member a failed launch still needs: the context manager's exit."""

    async def __aexit__(self, *exc: object) -> object: ...


async def async_sleep(sleep: Callable[[float], None], seconds: float) -> None:
    """Sleep without blocking the event loop, through an injected clock -- both
    render halves wait (renderer between retries, driver between scroll steps),
    and the wait must never freeze the loop; one impl instead of two.
    """
    if seconds <= 0:
        return
    if sleep is time.sleep:
        # Waiting is not work: the loop's own timer, never a worker's.
        await asyncio.sleep(seconds)
        return
    # An injected clock is a test seam: it records, it does not wait.
    sleep(seconds)


def create_camoufox_browser(**kwargs: object) -> AsyncCamoufox:
    """Factory for AsyncCamoufox browser."""
    return AsyncCamoufox(**kwargs)


async def exit_quietly(cm: Closable) -> None:
    """Best-effort teardown of an enter that failed or was cancelled.

    Shielded so the cancellation propagating here cannot cut the exit in half: the
    browser is already launched, and this is the last handle to it.
    """
    with contextlib.suppress(Exception, asyncio.CancelledError):
        await asyncio.shield(cm.__aexit__(None, None, None))


def headless_enabled(settings: CrawlerSettings | None = None) -> bool:
    """The headless switch: the caller's settings when held, else the settings home."""
    return (settings if settings is not None else get_cached_settings()).headless


def validate_storage_state_path(storage_state: str, cache_dir: str | Path | None) -> str | None:
    """A storage_state path under the cache dir, or None.

    Playwright reads a string as a file path, so only the cache dir qualifies.
    """
    from pathlib import Path

    with contextlib.suppress(Exception):
        path = Path(storage_state).resolve()
        if not cache_dir:
            _refuse_storage_state_without_cache_dir(storage_state)
            return None
        path.relative_to(Path(cache_dir).resolve())
        return str(path)
    return None


def _proxy_kwarg(proxy_url: str) -> dict[str, str]:
    """Camoufox ``proxy`` mapping, with a loopback endpoint spelled ``localhost``.

    Camoufox raises ``proxy_without_geoip`` for a proxied launch whose server
    lacks that literal, and pytest turns the warning into an error.
    """
    try:
        parts = urlsplit(proxy_url)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:  # malformed port: hand it through untouched
        return {"server": proxy_url}
    if not is_loopback_bind(host):
        return {"server": proxy_url}
    userinfo = f"{parts.netloc.rsplit('@', 1)[0]}@" if "@" in parts.netloc else ""
    port_suffix = f":{port}" if port is not None else ""
    return {"server": urlunsplit(parts._replace(netloc=f"{userinfo}localhost{port_suffix}"))}


def browser_kwargs(
    browser_profile: BrowserProfileRecord | None,
    cache_dir: str | Path | None,
    proxy_url: str | None = None,
    settings: CrawlerSettings | None = None,
) -> dict[str, object]:
    """Launch kwargs for Camoufox; sets loopback egress proxy when provided (S4)."""
    kwargs: dict[str, object] = {
        "headless": headless_enabled(settings),
        "humanize": True,
        "i_know_what_im_doing": True,
    }

    profile = browser_profile or {}

    if profile.get("resource_mode") == "reduced":
        kwargs["args"] = ["--blink-settings=imagesEnabled=false"]

    storage_state = profile.get("storage_state")
    if storage_state:
        safe_path = validate_storage_state_path(storage_state, cache_dir)
        if safe_path:
            kwargs["storage_state"] = safe_path
        else:
            logger.warning("invalid_storage_state_path", extra={"path": str(storage_state)})

    # S4: loopback egress proxy; browser hands hostnames to proxy (#991).
    if proxy_url:
        kwargs["proxy"] = _proxy_kwarg(proxy_url)

    return kwargs


class ViewportSize(TypedDict):
    """A page viewport the policy can request."""

    width: int
    height: int


class PageKwargs(TypedDict):
    """Exactly the kwargs ``page_kwargs`` produces, keyed as Playwright's ``new_page``."""

    service_workers: Literal["allow", "block"]
    viewport: ViewportSize


def page_kwargs(browser_profile: BrowserProfileRecord | None) -> PageKwargs:
    """Page/context kwargs, applied at ``browser.new_page`` time."""
    profile = browser_profile or {}
    viewport = profile.get("viewport")
    # Playwright's page.route never intercepts a service worker's fetch(); only
    # the context-level service_workers="block" keeps a hostile SW from starting.
    if viewport == "mobile":
        return {"service_workers": "block", "viewport": {"width": 390, "height": 844}}
    return {"service_workers": "block", "viewport": {"width": 1365, "height": 768}}


def harvest_timeout_for(browser_profile: Mapping[str, object] | None, default_seconds: float) -> float:
    """Cookie-harvest wait bound: policy profile beats settings, ceilinged."""
    from crawlutron.vocabulary.limits import MAX_COOKIE_HARVEST_TIMEOUT_SECONDS

    profile = browser_profile or {}
    return _profile_float(
        profile,
        "cookie_harvest_timeout_seconds",
        default_seconds,
        MAX_COOKIE_HARVEST_TIMEOUT_SECONDS,
    )


def scroll_config_for(
    browser_profile: Mapping[str, object] | None, default_steps: int, default_delay: float
) -> tuple[int, float]:
    """Lazy-scroll steps/delay: policy profile beats settings, ceilinged."""
    from crawlutron.vocabulary.limits import MAX_LAZY_SCROLL_DELAY_SECONDS, MAX_LAZY_SCROLL_STEPS

    profile = browser_profile or {}
    return (
        _profile_int(profile, "lazy_scroll_steps", default_steps, MAX_LAZY_SCROLL_STEPS),
        _profile_float(
            profile,
            "lazy_scroll_delay_seconds",
            default_delay,
            MAX_LAZY_SCROLL_DELAY_SECONDS,
        ),
    )
