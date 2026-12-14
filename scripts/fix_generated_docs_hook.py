"""Render every machine-derived document before the gates run.

The documents are pure functions of the tree, so rendering is always safe and
never needs a decision. Running this first stops a rebase leaving a stale render.
"""

from __future__ import annotations

import sys

from scripts.env_knob_walk import DOC as ENV_KNOBS_MANIFEST
from scripts.env_knob_walk import render as render_env_knobs
from scripts.gen_gate_exemptions import render as render_exemptions
from scripts.git_files import run_git
from scripts.module_graph import build_graph, mermaid
from scripts.walk_primitives import read_file_text
from utils.paths import REPO_ROOT

_RENDERERS = {
    "docs/gate-exemption-live.md": render_exemptions,
    "docs/module-graph.md": lambda: f"```mermaid\n{mermaid(build_graph()[0])}\n```\n",
    # A committed module, not a document: production imports it, so it renders like one.
    ENV_KNOBS_MANIFEST.relative_to(REPO_ROOT).as_posix(): render_env_knobs,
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


def _stage(drifted: list[str]) -> None:
    """Stage the repairs: pre-commit refuses an unstaged one, so the tree must carry it."""
    if run_git("add", "--", *drifted) is None:
        raise RuntimeError("git add failed: the regenerated documents stay unstaged")


def main(argv: list[str]) -> int:
    """Render, then stage each document that had drifted."""
    del argv
    drifted = _render_all()
    if not drifted:
        print("generated documents match the tree")
        return 0
    try:
        _stage(drifted)
    except (OSError, RuntimeError) as exc:
        print(f"generated documents regenerated but not staged: {exc}")
        return 1
    print("generated documents regenerated and staged: " + ", ".join(drifted))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
