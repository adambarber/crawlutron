"""Render every machine-derived document before the gates run.

The documents are pure functions of the tree, so rendering is always safe and
never needs a decision. Running this first stops a rebase leaving a stale render.
"""

from __future__ import annotations

import sys

from scripts.gen_gate_exemptions import render as render_exemptions
from scripts.module_graph import build_graph, mermaid
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

_DOCS = ("docs/gate-exemption-live.md", "docs/module-graph.md")


def _render_graph() -> str:
    """The module graph document exactly as its generator writes it."""
    modules, _importers = build_graph()
    return f"```mermaid\n{mermaid(modules)}\n```\n"


_RENDERERS = {
    "docs/gate-exemption-live.md": render_exemptions,
    "docs/module-graph.md": _render_graph,
}


def _render_all() -> list[str]:
    """Rewrite each document that differs; return the ones that had drifted."""
    drifted: list[str] = []
    for relative, renderer in _RENDERERS.items():
        path = REPO_ROOT / relative
        rendered = renderer()
        committed = read_file_text(path) if path.exists() else ""
        if committed == rendered:
            continue
        path.write_text(rendered, encoding="utf-8")
        drifted.append(relative)
    return drifted


def main(argv: list[str]) -> int:
    """Render, then fail naming each document that had drifted."""
    del argv
    drifted = _render_all()
    if drifted:
        print("generated documents regenerated: " + ", ".join(drifted))
        return 1
    print("generated documents match the tree")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
