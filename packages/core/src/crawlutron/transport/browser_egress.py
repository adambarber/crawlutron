"""Launch-time egress policy: a loopback proxy, or a named refusal when none is configured."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from crawlutron.transport.egress_proxy_runtime import egress_proxy_url
from safe_url.host_policy import HostPolicy

if TYPE_CHECKING:
    from crawlutron.config.settings import CrawlerSettings

_logger = logging.getLogger(__name__)


class DirectEgressRefused(RuntimeError):
    """A browser launch has no egress settings, so it could dial targets directly.

    Raised at launch-kwargs build time: there is no safe proxy to install and the
    caller has not said, explicitly, that direct dialing is intended.
    """


class EgressPolicy:
    """Decide one launch's proxy: settings-backed, an explicit direct opt-in, or a refusal."""

    def __init__(
        self,
        settings: CrawlerSettings | None,
        *,
        allow_direct_egress: bool = False,
        real_launcher: bool = True,
    ) -> None:
        self._settings = settings
        self._allow_direct_egress = allow_direct_egress
        #: An injected factory is a caller-supplied launcher (test doubles never dial),
        #: so only the driver's OWN launch path carries the egress-absence refusal.
        self._real_launcher = real_launcher
        self._warned_direct = False

    def proxy_url(self) -> str | None:
        """The launch proxy, or the named refusal an unproxied launch needs."""
        settings = self._settings
        if settings is not None:
            return egress_proxy_url(HostPolicy.from_settings(settings), settings=settings)
        if not self._real_launcher:
            return None
        if not self._allow_direct_egress:
            raise DirectEgressRefused(
                "browser launch has no egress settings: construct BrowserDriver(settings=...)"
                " to install the loopback SSRF proxy, or pass allow_direct_egress=True to"
                " dial targets directly (unvalidated, unproxied);"
                " BrowserDriver(settings=None).browser_kwargs({}) refuses for the same reason"
            )
        if not self._warned_direct:
            self._warned_direct = True
            _logger.warning(
                "browser_launch_direct_egress: no egress settings; the browser will dial"
                " targets directly with no SSRF validation"
            )
        return None
