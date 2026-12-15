"""The one door a generated document's command line goes through: compare, or rewrite it.

Each generator keeps its own pinned verdict string, so a drift report and a crash never read
alike; the mechanics of the comparison live here once instead of in every generator.
"""

from __future__ import annotations

import pathlib
from collections.abc import Callable, Sequence

from scripts.walk_primitives import read_file_text
from utils.site_model import SiteRefusal

MATCH_VERDICT = "matches the generated live inventory"

#: A generator's ``main``: arguments, plus the page to compare or rewrite. Left open on the
#: argument shape so a caller may pass the path positionally or by keyword, as both doors do.
DocumentMain = Callable[..., int]


def compare_or_render(argv: Sequence[str], *, path: pathlib.Path, generated: str, verdict: str) -> int:
    """Say whether ``path`` is the render, or rewrite it when ``argv`` carries ``--render``."""
    committed = read_file_text(path) if path.is_file() else ""
    if "--render" in argv:
        if committed == generated:
            print(f"{path.name} is already live")
            return 0
        path.write_text(generated, encoding="utf-8")
        print(f"rewrote {path.name}")
        return 0
    if committed != generated:
        print(f"{path.name}: {verdict}")
        return 1
    print(f"{path.name} {MATCH_VERDICT}")
    return 0


def checker(
    *, default: pathlib.Path, render: Callable[[], str], refusal: type[SiteRefusal], verdict: str
) -> DocumentMain:
    """The ``main`` a generator module exposes: one command line, one page, one pinned verdict."""

    def main(argv: Sequence[str], document: pathlib.Path | None = None) -> int:
        """Compare the committed page with its render, or rewrite it with ``--render``."""
        path = document or default
        try:
            generated = render()
        except refusal as error:
            print(f"{path.name}: {error}")
            return 2
        return compare_or_render(argv, path=path, generated=generated, verdict=verdict)

    return main
