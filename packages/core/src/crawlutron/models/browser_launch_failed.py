"""The renderer never started, so the page itself was never attempted."""

from __future__ import annotations


class BrowserLaunchFailed(Exception):
    """A launch that raised before a browser existed: our machinery, not the page.

    Declared beside the other fault types so the shared classifier and the render
    loop can isinstance-check it without importing a strategy module.
    """
