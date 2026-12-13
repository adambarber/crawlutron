"""Render one page in the image's bundled browser, as its runtime user.

The shipped container must prove it starts a browser, not only answer HTTP, and
the marker prints only after a page renders, so a crash never reads as a pass.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

#: Printed only after a page renders; callers match this string, so a crashed
#: launch and a successful render can never read alike.
MARKER = "browser-render-ok"

#: Bound on launch-and-render: a wedged browser fails the smoke instead of
#: holding the job open until its own timeout.
RENDER_TIMEOUT_SECONDS = 180

#: Font groups a linux identity reads; a face is stored once, under the set of
#: OSes that use it, and a container always claims linux.
LINUX_GROUPS = frozenset({"L", "LM", "LMW", "LW"})

#: Family directories shared by every group set (Linux and Windows faces alike).
SHARED_FAMILIES = frozenset({"Inter", "Metropolis"})

#: Groups only a macOS or Windows identity can read; the pin removes these.
OTHER_OS_GROUPS = frozenset({"M", "MW", "W"})


def _entries(directory: Path) -> list[str]:
    """Sorted entry names, or an empty list when the directory does not exist."""
    return sorted(os.listdir(directory)) if directory.is_dir() else []


def _cache_home() -> Path:
    """The runtime user's camoufox cache root, where the launch writes."""
    return Path.home() / ".cache" / "camoufox"


def _bundle_fonts_dir() -> Path:
    """The one browser build's ``fonts`` directory inside the bundle."""
    official = _cache_home() / "browsers" / "official"
    builds = _entries(official)
    if len(builds) != 1:
        raise RuntimeError(f"expected one browser build, found {builds}")
    return official / builds[0] / "fonts"


def _face_count(fonts: Path) -> int:
    """Every face file a linux identity can reach: its groups plus shared families."""
    return sum(len(_entries(fonts / name)) for name in LINUX_GROUPS | SHARED_FAMILIES)


def _check_fonts() -> str:
    """Prove the bundled groups are exactly linux's and the launch wrote its cache.

    The face count is reported, not asserted: the guards fix which groups exist, so
    only a face tally can show what the bundle actually carries.
    """
    fonts = _bundle_fonts_dir()
    groups = {name for name in _entries(fonts) if (fonts / name).is_dir()}
    foreign = sorted(groups & OTHER_OS_GROUPS)
    if foreign:
        raise RuntimeError(f"the bundle carries groups no linux identity reads: {foreign}")
    missing = sorted(LINUX_GROUPS - groups)
    if missing:
        raise RuntimeError(f"the bundle lacks groups a linux identity reads: {missing}")
    unexpected = sorted(groups - LINUX_GROUPS - SHARED_FAMILIES)
    if unexpected:
        raise RuntimeError(f"the bundle carries unexpected font directories: {unexpected}")
    empty = sorted(name for name in LINUX_GROUPS if not _entries(fonts / name))
    if empty:
        raise RuntimeError(f"bundled font groups carry no faces: {empty}")
    if not (fonts / "groups.json").is_file():
        raise RuntimeError("the bundle carries no groups.json, so the launch cannot select faces")
    generated = _entries(_cache_home() / "fontconfig")
    if not [name for name in generated if name.endswith(".conf")]:
        raise RuntimeError("the launch wrote no runtime fontconfig")
    faces = _face_count(fonts)
    return f"{faces} linux font face(s) in groups and shared families, runtime fontconfig present"


async def _render() -> str:
    """Open one page on the bundled browser and return its title."""
    from camoufox.async_api import AsyncCamoufox

    async with AsyncCamoufox(headless=True, humanize=True, i_know_what_im_doing=True) as browser:
        page = await browser.new_page()
        await page.goto("data:text/html,<title>smoke</title><p>rendered</p>")
        return await page.title()


def main() -> int:
    """Render one page and print the marker, or report why it failed.

    The marker carries the face count, so a log reader sees what the bundle
    shipped without a second measurement path existing.
    """
    try:
        title = asyncio.run(asyncio.wait_for(_render(), timeout=RENDER_TIMEOUT_SECONDS))
        fonts = _check_fonts()
    except Exception as error:
        print(f"browser render smoke failed: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    if title != "smoke":
        print(f"browser render smoke failed: unexpected page title {title!r}", file=sys.stderr)
        return 1
    print(f"{MARKER} ({fonts})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
