"""Manifest and dependency derivation helpers moved out of _ci_contract.py to hold the file-size gate."""

from __future__ import annotations

import ast
import fnmatch
import pathlib
import re
import tomllib
from pathlib import Path

import yaml

from tests._walk_primitives import discovered_files, read_file_text
from tests.chokepoint_paths import REPO_ROOT
from utils.paths import workspace_package_dirs, workspace_project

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


def _crawlutron_deps_group(base: pathlib.Path = REPO_ROOT) -> tuple[list[str], list[str]]:
    """The crawlutron-deps group's (patterns, exclude-patterns) from dependabot.yml."""
    updates = dependabot_document(base / ".github" / "dependabot.yml").get("updates")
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
            patterns = group.get("patterns", [])
            excludes = group.get("exclude-patterns", [])
            if not isinstance(patterns, list) or not isinstance(excludes, list):
                raise AssertionError("crawlutron-deps patterns/exclude-patterns must be lists")
            return [str(p) for p in patterns], [str(e) for e in excludes]
    raise AssertionError("dependabot.yml declares no crawlutron-deps group")


def crawlutron_deps_exclude_patterns(base: pathlib.Path = REPO_ROOT) -> list[str]:
    """The crawlutron-deps exclude-patterns from dependabot.yml."""
    _, excludes = _crawlutron_deps_group(base)
    return excludes


def coverage_source_pkgs(path: Path) -> list[str]:
    """The committed [tool.coverage.run].source_pkgs from a pyproject manifest."""
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    source_pkgs = data.get("tool", {}).get("coverage", {}).get("run", {}).get("source_pkgs", [])
    assert isinstance(source_pkgs, list), "source_pkgs must be a list"
    return [str(pkg) for pkg in source_pkgs]


def console_scripts(distribution: str) -> dict[str, str]:
    """Every console script one installed wheel declares, as ``{name: target}``."""
    import importlib.metadata

    return {
        entry.name: entry.value
        for entry in importlib.metadata.distribution(distribution).entry_points
        if entry.group == "console_scripts"
    }


def _dev_pin(prefix: str, missing: str) -> str:
    data = tomllib.loads((SERVICE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    dev_deps = data.get("project", {}).get("optional-dependencies", {}).get("dev", [])
    for dep in dev_deps:
        if str(dep).startswith(prefix):
            return str(dep)
    raise AssertionError(missing)


def mutmut_dev_pin() -> str:
    """The mutmut pin from [project.optional-dependencies] dev, derived from the manifest."""
    return _dev_pin("mutmut==", "mutmut==<version> not found in [project.optional-dependencies] dev")


def twine_dev_pin() -> str:
    """The twine pin from [project.optional-dependencies] dev, derived from the manifest.

    The single source of truth for the pinned twine used by every release-time
    twine check; no second version literal may appear anywhere else.
    """
    return _dev_pin("twine==", "twine==<version> not found in [project.optional-dependencies] dev")


_PIN_EXACT = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([^;\s#]+)")


def _normalize_name(name: str) -> str:
    """PEP 503 normalization: lowercase, collapse runs of -/_/. to a single -."""
    return re.sub(r"[-_.]+", "-", name.strip()).strip("-").lower()


def manifest_exact_pins(base: pathlib.Path = REPO_ROOT) -> dict[str, tuple[str, str]]:
    """Exact name==version pins from every manifest; conflicts fail closed."""
    pins: dict[str, tuple[str, str]] = {}
    for directory in workspace_package_dirs(base).values():
        manifest = directory.relative_to(base).as_posix() or "."
        project = workspace_project(directory)
        lists: list[list[str]] = []
        deps = project.get("dependencies")
        if isinstance(deps, list):
            lists.append([str(dep) for dep in deps])
        optionals = project.get("optional-dependencies")
        if isinstance(optionals, dict):
            for group in optionals.values():
                if isinstance(group, list):
                    lists.append([str(dep) for dep in group])
        for deps in lists:
            for dep in deps:
                name, sep, version = dep.partition("==")
                if not sep:
                    continue
                name = name.split("[", 1)[0].strip()
                version = version.split(";", 1)[0].strip()
                if name and version:
                    key = _normalize_name(name)
                    if key in pins:
                        prior_version, prior_manifest = pins[key]
                        if prior_version != version:
                            raise AssertionError(
                                f"{key} pinned to {prior_version} in {prior_manifest} "
                                f"and {version} in {manifest}: conflicting exact pins "
                                "for one distribution across manifests"
                            )
                        continue
                    pins[key] = (version, manifest)
    return pins


def uv_lock_pins(base: pathlib.Path = REPO_ROOT) -> dict[str, str]:
    """Exact ``name==version`` pins from uv.lock [[package]] entries.

    Multiple lock entries for one normalized name are a defect: report them
    instead of silently taking the first. Fails closed naming the distribution.
    """
    data = tomllib.loads(read_file_text(base / "uv.lock"))
    pins: dict[str, str] = {}
    for pkg in data.get("package", []) or []:
        if not isinstance(pkg, dict):
            continue
        name = pkg.get("name")
        version = pkg.get("version")
        if not (isinstance(name, str) and isinstance(version, str)):
            continue
        key = _normalize_name(name)
        if key in pins and pins[key] != version:
            raise AssertionError(
                f"uv.lock holds {name} at {pins[key]} and {version}: "
                "multiple lock entries for one distribution"
            )
        pins[key] = version
    return pins


def grouped_pin_names(base: pathlib.Path = REPO_ROOT) -> frozenset[str]:
    """Exact-manifest-pin distributions that dependabot groups into the bulk bump.

    A distribution is grouped when it matches a group pattern and is not
    excluded. Derived from dependabot.yml, never hand-listed.
    """
    patterns, excludes = _crawlutron_deps_group(base)
    grouped: set[str] = set()
    for name in manifest_exact_pins(base):
        if any(fnmatch.fnmatchcase(name, pat) for pat in patterns):
            if not any(fnmatch.fnmatchcase(name, ex) for ex in excludes):
                grouped.add(name)
    return frozenset(grouped)


def ci_contract_surface_files(base: pathlib.Path = REPO_ROOT) -> tuple[pathlib.Path, ...]:
    """tests/ci/*.py plus each workspace member's tests/test_public_api.py."""
    files: list[pathlib.Path] = []
    ci_dir = base / "tests" / "ci"
    if ci_dir.is_dir():
        files.extend(sorted(discovered_files(ci_dir, "*.py")))
    for directory in workspace_package_dirs(base).values():
        candidate = directory / "tests" / "test_public_api.py"
        if candidate.is_file():
            files.append(candidate)
    return tuple(sorted(set(files)))


def grouped_exact_literals_in_surface(
    base: pathlib.Path = REPO_ROOT,
) -> list[tuple[pathlib.Path, int, str]]:
    """Exact-version string literals for grouped distributions in the CI surface.

    Every string constant (docstrings included) is scanned for ``Name==version``;
    a hit whose normalized name is grouped is reported as (file, line, literal).
    """
    grouped = grouped_pin_names(base)
    findings: list[tuple[pathlib.Path, int, str]] = []
    for path in ci_contract_surface_files(base):
        tree = ast.parse(read_file_text(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for match in _PIN_EXACT.finditer(node.value):
                    name = match.group(1).split("[", 1)[0].strip()
                    literal = match.group(0)
                    if _normalize_name(name) in grouped:
                        findings.append((path, node.lineno, literal))
    return findings
