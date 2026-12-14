"""The render-or-compare CLI every generated document and its repair verb share.

One implementation keeps the repair contract and the drift verdict from forking:
``--render`` rewrites the given path, compare mode prints the verdict it holds.
"""

from __future__ import annotations

import pathlib

from scripts.walk_primitives import read_file_text


def run(path: pathlib.Path, generated: str, argv: list[str], *, verdict: str, live: str) -> int:
    """Rewrite ``path`` with ``--render``, or report whether it differs from ``generated``.

    The path is a parameter, never a module constant: a caller can aim the render at a copy,
    which is how the repair gate proves the verb writes the document it was given.
    """
    committed = read_file_text(path) if path.exists() else ""
    if "--render" in argv:
        if committed != generated:
            path.write_text(generated, encoding="utf-8")
            print(f"rewrote {path.name}")
        else:
            print(f"{path.name} is already live")
        return 0
    if committed != generated:
        print(f"{path.name}: {verdict}")
        return 1
    print(f"{path.name} {live}")
    return 0
