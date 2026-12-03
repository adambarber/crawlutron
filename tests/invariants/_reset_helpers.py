"""Helper for finding modules that hand-copy the reset_process_state/has_process_state pair."""

from __future__ import annotations

import ast

from tests.chokepoint_paths import APP_ROOT, REPO_ROOT


def _hand_copied_pair_offenders() -> list[str]:
    """App modules defining reset_process_state/has_process_state at module level.

    The pair lives once, in ``safe_url.process_state``; every owner
    registers private closures with the registry instead of exporting a copy.
    """
    offenders: list[str] = []
    for path in sorted(APP_ROOT.rglob("*.py")):
        if path.name == "process_state.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
        hit = names & {"reset_process_state", "has_process_state"}
        if hit:
            offenders.append(f"{path.relative_to(REPO_ROOT)}: {sorted(hit)}")
    return offenders
