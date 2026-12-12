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

#: Families the probe asks about: the shipped set plus a negative control that no
#: font source provides, so a probe that reported everything reachable fails here.
SYSTEM_FAMILIES = frozenset({"Liberation Sans", "Noto Sans", "Noto Sans Arabic", "Wingdings (control)"})

#: The exact system families the image ships fonts for. Measured on amd64: the
#: bundled fonts.conf keeps a system directory, so these are the fallback faces.
SHIPPED_SYSTEM_FAMILIES = frozenset({"Liberation Sans", "Noto Sans", "Noto Sans Arabic"})


def _entries(directory: Path) -> list[str]:
    """Sorted entry names, or an empty list when the directory does not exist."""
    return sorted(os.listdir(directory)) if directory.is_dir() else []


def _bundle_fonts_dir() -> Path:
    """The one browser build's ``fonts`` directory inside the bundle."""
    official = Path.home() / ".cache" / "camoufox" / "browsers" / "official"
    builds = _entries(official)
    if len(builds) != 1:
        raise RuntimeError(f"expected one browser build, found {builds}")
    return official / builds[0] / "fonts"


def _check_fonts() -> str:
    """Prove the bundled groups are exactly linux's and the launch wrote its cache.

    A prune that drops a group linux reads and a prune that keeps another OS's
    both fail here; the fontconfig is the file a root-owned cache could not write.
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
    generated = _entries(Path.home() / ".cache" / "camoufox" / "fontconfig")
    if not [name for name in generated if name.endswith(".conf")]:
        raise RuntimeError("the launch wrote no runtime fontconfig")
    return f"{len(LINUX_GROUPS)} linux font group(s), runtime fontconfig present"


async def _render() -> tuple[str, dict[str, bool]]:
    """Open one page on the bundled browser and report its title and font reach."""
    from camoufox.async_api import AsyncCamoufox

    async with AsyncCamoufox(headless=True, humanize=True, i_know_what_im_doing=True) as browser:
        page = await browser.new_page()
        await page.goto("data:text/html,<title>smoke</title><p>rendered</p>")
        reach = await page.evaluate(
            """(families) => Object.fromEntries(
                families.map((family) => [family, document.fonts.check(`16px "${family}"`)])
            )""",
            sorted(SYSTEM_FAMILIES),
        )
        return await page.title(), reach


def main() -> int:
    """Render one page and print the marker, or report why it failed."""
    try:
        title, reach = asyncio.run(asyncio.wait_for(_render(), timeout=RENDER_TIMEOUT_SECONDS))
        fonts = _check_fonts()
    except Exception as error:
        print(f"browser render smoke failed: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    if title != "smoke":
        print(f"browser render smoke failed: unexpected page title {title!r}", file=sys.stderr)
        return 1
    reachable = frozenset(family for family, seen in reach.items() if seen)
    if reachable != SHIPPED_SYSTEM_FAMILIES:
        print(
            "browser render smoke failed: system font families "
            f"{sorted(reachable)} are not the shipped set {sorted(SHIPPED_SYSTEM_FAMILIES)}",
            file=sys.stderr,
        )
        return 1
    print(f"{MARKER} ({fonts}, {len(reachable)} system font family(ies) reachable)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
