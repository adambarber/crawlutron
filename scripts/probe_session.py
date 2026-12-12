"""Ad-hoc browser/curl_cffi probe for a public site (loopback by default).

Script-only, import-safe (#286): the browser launch and network request run
only under ``__main__``; the target and output path are command-line flags.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import cast

from crawlutron.transport.browser_driver import BrowserDriver

# Import from release image module (which already sets up tests sys.path)
from scripts.release.image import _get_cookie_jar, _get_cookie_names

# Resolve the repo root from this script location; works from container,
# workstation, or CI checkout.
_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parent

if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

_DEFAULT_TARGET = "https://example.com/"
_DEFAULT_OUTPUT = _REPO_ROOT / "tmp" / "probe_out.txt"


async def _run(target: str, out_path: Path) -> None:
    out = []

    # A manual probe of an arbitrary site with no configured proxy, so state the
    # direct-egress intent the sanctioned-script ratchet row already admits.
    driver = BrowserDriver(allow_direct_egress=True)
    try:
        # open_page, not acquire-then-new_page: a caller that wants a page has no
        # reason to know the browser is recycled underneath it.
        page = await driver.open_page({})
        await page.goto(target, wait_until="domcontentloaded", timeout=45000)
        ua = cast(str, await page.evaluate("navigator.userAgent"))
        context = page.context
        cookie_names = await _get_cookie_names(context, target)
        out.append(f"UA: {ua[:60]}...")
        out.append(f"cookies: {cookie_names}")

        import curl_cffi.requests as cr

        async with cr.AsyncSession(impersonate="firefox135") as client:
            # Get cookies again for the jar
            jar = await _get_cookie_jar(context, target)
            # Each probe adds exactly one thing to the request the one before it
            # made, so the three status codes differ only by the header under test.
            for label, extra in (
                ("cffi plain", {}),
                ("cffi + cookies", {"cookies": jar}),
                ("cffi + cookies + UA", {"cookies": jar, "headers": {"User-Agent": ua}}),
            ):
                response = await client.get(target, allow_redirects=False, **extra)
                out.append(f"{label}: {response.status_code}")
        await page.close()
    finally:
        await driver.close()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(out))


def main() -> None:
    parser = argparse.ArgumentParser(description="Probe one site through the browser and curl_cffi.")
    parser.add_argument("--target", default=_DEFAULT_TARGET, help="URL the probe renders and curls")
    parser.add_argument("--output", default=str(_DEFAULT_OUTPUT), help="Where the findings are written")
    args = parser.parse_args()
    asyncio.run(_run(args.target, Path(args.output)))


if __name__ == "__main__":
    main()
