"""Scratch site fixtures shared by the renderer and build tests."""

from __future__ import annotations

import pathlib

FRONT = """slug = {slug}
quadrant = "{quadrant}"
order = {order}
title = {title}
summary = {summary}
"""


def _quoted(value: str) -> str:
    """One TOML basic string, with quotes and backslashes escaped."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def write_page(
    root: pathlib.Path,
    relative: str,
    *,
    slug: str,
    quadrant: str = "explanation",
    order: int = 1,
    title: str = "Example",
    summary: str = "An example page.",
    body: str = "Body.\n",
    extra: str = "",
) -> pathlib.Path:
    """Write one registry page with its front matter fenced by ``+++``."""
    path = root / "site" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    front = FRONT.format(
        slug=_quoted(slug),
        quadrant=quadrant,
        order=order,
        title=_quoted(title),
        summary=_quoted(summary),
    ).rstrip("\n")
    if extra:
        front = f"{front}\n{extra.rstrip()}"
    path.write_text(f"+++\n{front}\n+++\n\n{body}", encoding="utf-8")
    return path


def write_ledger(root: pathlib.Path, *rows: tuple[str, str]) -> pathlib.Path:
    """Write the retirement ledger rows a scratch build reads for classification."""
    path = root / "docs" / "retirement-ledger.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(f'[[document]]\npath = "{entry}"\nstatus = "{status}"\n\n' for entry, status in rows)
    path.write_text(body, encoding="utf-8")
    return path


def write_asset(
    root: pathlib.Path, name: str = "site.css", text: str = "body { color: #fff; }\n"
) -> pathlib.Path:
    """Write one stylesheet or image asset under ``site/assets``."""
    path = root / "site" / "assets" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def site_root(root: pathlib.Path) -> pathlib.Path:
    """A minimal published site: an index page, its stylesheet, and its ledger row."""
    root.mkdir(parents=True, exist_ok=True)
    write_page(root, "index.md", slug="index", order=0, title="Home", body="# Home\n\nWelcome.\n")
    write_asset(root)
    write_ledger(root, ("site/index.md", "published"))
    return root
