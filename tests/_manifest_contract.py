"""Manifest and dependency derivation helpers moved out of _ci_contract.py to hold the file-size gate."""

from __future__ import annotations

import tomllib
from pathlib import Path

import yaml

from tests.chokepoint_paths import REPO_ROOT

SERVICE_ROOT = REPO_ROOT


def safe_url_dependencies() -> tuple[str, ...]:
    """safe-url's hard dependencies from its manifest."""
    with (SERVICE_ROOT / "packages" / "safe-url" / "pyproject.toml").open("rb") as handle:
        project = tomllib.load(handle).get("project")
    if not isinstance(project, dict):
        raise AssertionError("safe-url [project] table is not a mapping")
    deps = project.get("dependencies")
    if not isinstance(deps, list):
        raise AssertionError("safe-url [project].dependencies must be a list")
    return tuple(map(str, deps))


def dependabot_document(path: Path = SERVICE_ROOT / ".github" / "dependabot.yml") -> dict[object, object]:
    """The dependabot config, parsed once."""
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise AssertionError(f"{path.name} is not a dependabot config")
    return document


def crawlutron_deps_exclude_patterns() -> list[str]:
    """The crawlutron-deps exclude-patterns from dependabot.yml."""
    updates = dependabot_document().get("updates")
    if not isinstance(updates, list):
        raise AssertionError("dependabot.yml must declare updates")
    for update in updates:
        if not isinstance(update, dict):
            continue
        groups = update.get("groups")
        if not isinstance(groups, dict):
            continue
        group = groups.get("crawlutron-deps")
        if isinstance(group, dict):
            patterns = group.get("exclude-patterns")
            if not isinstance(patterns, list):
                raise AssertionError("crawlutron-deps exclude-patterns must be a list")
            return list(patterns)
    raise AssertionError("dependabot.yml declares no crawlutron-deps group")


def mutmut_dev_pin() -> str:
    """The mutmut pin from [project.optional-dependencies] dev, derived from the manifest."""
    data = tomllib.loads((SERVICE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    dev_deps = data.get("project", {}).get("optional-dependencies", {}).get("dev", [])
    for dep in dev_deps:
        if str(dep).startswith("mutmut=="):
            return str(dep)
    raise AssertionError("mutmut==<version> not found in [project.optional-dependencies] dev")
