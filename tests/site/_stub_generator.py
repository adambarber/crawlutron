"""A generator stub whose rendered page the registry tests control, standing in for a real renderer.

The registry resolves a ``binding.generator`` by importing it, so this module is a real
generator with a real ``render(root)``: it reads the page it owns out of the tree it renders.
"""

from __future__ import annotations

import pathlib

from scripts.walk_primitives import read_file_text

STUB = "stub-page.md"


def render(root: pathlib.Path) -> str:
    """The whole page text this stub owns, front matter included."""
    return read_file_text(root / STUB)
