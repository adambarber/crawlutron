"""The render-or-compare CLI every generated document and its repair verb share.

One implementation keeps the repair contract and the drift verdict from forking:
``--render`` rewrites the given path, compare mode prints the verdict it holds.
"""

from __future__ import annotations

import pathlib
from collections.abc import Callable

from scripts.walk_primitives import read_file_text


def run(
    document: pathlib.Path, render: Callable[[], str], argv: list[str], *, verdict: str, live: str
) -> int:
    """Rewrite ``document`` with ``--render``, or report whether it differs from ``render()``.

    The path is a parameter, never a module constant: a caller aims the render at a copy,
    which is how the repair gate proves the verb writes the document it was given.
    """
    generated = render()
    committed = read_file_text(document) if document.exists() else ""
    if "--render" in argv:
        if committed != generated:
            document.write_text(generated, encoding="utf-8")
            print(f"rewrote {document.name}")
        else:
            print(f"{document.name} is already live")
        return 0
    if committed != generated:
        print(f"{document.name}: {verdict}")
        return 1
    print(f"{document.name} {live}")
    return 0
