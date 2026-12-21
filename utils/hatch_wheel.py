"""Shared Hatch wheel target lookup for member manifests."""

from __future__ import annotations

from collections.abc import Mapping


def hatch_wheel_target(manifest: Mapping[str, object]) -> Mapping[str, object] | None:
    """The ``[tool.hatch.build.targets.wheel]`` table from a parsed manifest, or None."""
    node: object = manifest
    for key in ("tool", "hatch", "build", "targets", "wheel"):
        if not isinstance(node, Mapping):
            return None
        node = node.get(key)
        if node is None:
            return None
    return node if isinstance(node, Mapping) else None
