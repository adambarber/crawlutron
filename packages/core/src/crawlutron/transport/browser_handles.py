"""The launched-browser handle contract, its launch identity and its liveness probe."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from crawlutron.transport.render_page import RenderPage

#: Absent-attribute sentinel: ``None`` is a legal value for a liveness probe.
_UNKNOWN_LIVENESS = object()


class BrowserHandle(Protocol):
    """What the driver does with a launched browser: open pages, report liveness.

    ``Browser.is_connected`` is the real liveness API; a double must publish it too.
    """

    async def new_page(self, **kwargs: object) -> RenderPage: ...

    def is_connected(self) -> bool: ...


class BrowserContextManager(Protocol):
    """The ``async with`` wrapper a browser factory hands back. AsyncCamoufox
    yields ``Browser | BrowserContext``; the driver calls ``new_page`` on it, so
    the handle is the protocol member, not the class.
    """

    async def __aenter__(self) -> object: ...

    async def __aexit__(self, *exc: object) -> object: ...


def launch_key(kwargs: dict[str, object]) -> tuple:
    """Hashable key of launch kwargs so reuse detects a profile mismatch.

    Keys are sorted for order-independent equality; list values (``args`` from
    ``resource_mode``) become tuples and keep their order, which is semantic.
    """
    frozen: list[tuple[str, object]] = []
    for key in sorted(kwargs):
        value = kwargs[key]
        if isinstance(value, list):
            value = tuple(value)
        frozen.append((key, value))
    return tuple(frozen)


def browser_closed(browser: BrowserHandle) -> bool:
    """Whether ``browser`` can no longer serve pages.

    Probes Playwright's real ``Browser.is_connected``; an unknown shape stays unusable, not healthy.
    """
    probe = getattr(browser, "is_connected", _UNKNOWN_LIVENESS)
    if probe is _UNKNOWN_LIVENESS:
        return True
    return not bool(probe() if callable(probe) else probe)
