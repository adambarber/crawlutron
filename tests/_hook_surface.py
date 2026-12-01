"""The declared enforcement surface a config-level ``exclude`` must not hide (#1284).

Split out of ``tests/_ci_contract.py`` to hold the file-size gate. It reads the
surface constants from there, so the derivation still has one source.
"""

from __future__ import annotations

import re

import yaml

from tests._ci_contract import DOCKER_IMAGES, ENFORCEMENT_INPUTS


def _hook_surface() -> tuple[str, ...]:
    """The paths the hooks must see: every declared enforcement input, at the repository
    root and under each image root (the two layouts ``scripts/gate`` resolves)."""
    paths: list[str] = []
    for name in ENFORCEMENT_INPUTS:
        paths.append(name)
        paths.extend(f"{image}/{name}" for image in DOCKER_IMAGES)
    return tuple(paths)


def _assert_no_config_exclude(config: str) -> None:
    """Refuse a config-level ``exclude`` that hides the surface its hooks must judge.

    A denylist only catches the spellings someone thought of, so the test is DERIVED: the
    compiled pattern runs over the declared enforcement surface and any hit is a defect.
    """
    document = yaml.safe_load(config)
    assert isinstance(document, dict), "the pre-commit config must be a mapping"
    exclude = document.get("exclude")
    if exclude is None:
        return
    assert isinstance(exclude, str), "the pre-commit config exclude must be a string pattern"
    assert exclude.strip(), "the pre-commit config exclude must not be blank"
    pattern = re.compile(exclude)
    surface = _hook_surface()
    assert surface, "the enforcement surface is empty: the exclusion check would pass vacuously"
    hidden = [path for path in surface if pattern.search(path)]
    assert not hidden, (
        f"config exclude={exclude!r} hides {len(hidden)} of {len(surface)} declared enforcement inputs "
        f"(first: {hidden[0]!r}). A commit weakening a gate would then run no hook for it; "
        "a config-level exclude may match only paths outside the gate surface"
    )
