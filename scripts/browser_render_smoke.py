"""Render one page in the image's bundled browser, as its runtime user.

The shipped container must prove it starts a browser, not only answer HTTP, and
the marker prints only after a page renders, so a crash never reads as a pass.
"""

from __future__ import annotations

import asyncio
import sys

#: Printed only after a page renders; callers match this string, so a crashed
#: launch and a successful render can never read alike.
MARKER = "browser-render-ok"

#: Bound on launch-and-render: a wedged browser fails the smoke instead of
#: holding the job open until its own timeout.
RENDER_TIMEOUT_SECONDS = 180


async def _render() -> str:
    """Open one page on the bundled browser and return its title."""
    from camoufox.async_api import AsyncCamoufox

    async with AsyncCamoufox(headless=True, humanize=True, i_know_what_im_doing=True) as browser:
        page = await browser.new_page()
        await page.goto("data:text/html,<title>smoke</title><p>rendered</p>")
        return await page.title()


def main() -> int:
    """Render one page and print the marker, or report why it failed."""
    try:
        title = asyncio.run(asyncio.wait_for(_render(), timeout=RENDER_TIMEOUT_SECONDS))
    except Exception as error:
        print(f"browser render smoke failed: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    if title != "smoke":
        print(f"browser render smoke failed: unexpected page title {title!r}", file=sys.stderr)
        return 1
    print(MARKER)
    return 0


if __name__ == "__main__":
    sys.exit(main())
