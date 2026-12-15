"""The one door a generated document's command line goes through: compare, or rewrite it.

Drift exits 1 with the generator's pinned verdict, a refusal exits 2 with its verdict,
and a crash exits 2 naming the exception type — told apart by output, never by exit alone.
"""

from __future__ import annotations

import pathlib
from collections.abc import Callable, Sequence

from scripts.walk_primitives import read_file_text
from utils.site_model import SiteRefusal

MATCH_VERDICT = "matches the generated live inventory"
REFUSAL_STATUS = 2
CRASH_STATUS = 2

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
    *,
    default: pathlib.Path | Callable[[], pathlib.Path],
    render: Callable[[], str],
    refusal: type[SiteRefusal],
    verdict: str,
) -> DocumentMain:
    """The ``main`` a generator module exposes: one command line, one page, one pinned verdict.

    ``default`` may be a callable, and every generator passes ``lambda: DOC``: the tracked
    path is then resolved per call, so rebinding a module's ``DOC`` is honoured.
    """

    def main(argv: Sequence[str], document: pathlib.Path | None = None) -> int:
        """Compare the committed page with its render, or rewrite it with ``--render``."""
        path = document or (default() if callable(default) else default)
        try:
            generated = render()
        except refusal as refused:
            print(f"{path.name}: {refused}")
            return REFUSAL_STATUS
        except Exception as crash:
            print(f"{path.name}: {type(crash).__name__}: {crash}")
            return CRASH_STATUS
        return compare_or_render(argv, path=path, generated=generated, verdict=verdict)

    return main
