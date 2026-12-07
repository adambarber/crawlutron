"""The TestPyPI build-skip decision: one pure door, fail-closed."""

from __future__ import annotations

import argparse
import http.client
import tomllib
from collections.abc import Callable, Mapping
from pathlib import Path
from urllib.parse import quote, urlparse


def _load_manifest(path: Path) -> dict[str, object]:
    """One parsed manifest: the module's single raw-filesystem read site."""
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _section(table: dict[str, object], key: str) -> dict[str, object]:
    """One nested table of a manifest, or an empty table when the key is absent."""
    value = table.get(key)
    return value if isinstance(value, dict) else {}


def _member_patterns(table: dict[str, object]) -> list[str]:
    """The `[tool.uv.workspace].members` patterns a root manifest declares."""
    members = _section(_section(_section(table, "tool"), "uv"), "workspace").get("members") or []
    return [item for item in members if isinstance(item, str)] if isinstance(members, list) else []


def _member_manifests(root: Path, patterns: list[str]) -> list[Path]:
    """The root manifest, then one manifest path per declared member pattern."""
    manifests = [root / "pyproject.toml"]
    for pattern in patterns:
        base, _, leaf = pattern.rpartition("/")
        manifests.extend(sorted((root / base).glob(f"{leaf}/pyproject.toml")))
    return manifests


def declared_versions(root: Path) -> dict[str, str]:
    """Every distribution this checkout would publish, from the workspace members."""
    table = _load_manifest(root / "pyproject.toml")
    versions: dict[str, str] = {}
    for path in _member_manifests(root, _member_patterns(table)):
        project = _section(_load_manifest(path), "project")
        name = project.get("name")
        version = project.get("version")
        if isinstance(name, str) and isinstance(version, str):
            versions[name] = version
    return versions


def should_skip(versions: Mapping[str, str], present: Callable[[str, str], bool]) -> bool:
    """Skip only when every declared distribution already exists at its version."""
    return bool(versions) and all(present(name, version) for name, version in versions.items())


def probe_index(connection: http.client.HTTPConnection, name: str, version: str) -> bool:
    """One exchange on an anchored connection; a miss is not a crash."""
    path = f"/pypi/{quote(name, safe='')}/{quote(version, safe='')}/json"
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        response.read()
        return response.status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def index_present(name: str, version: str, base_url: str) -> bool:
    """Index probe over HTTPS only; the transport is never downgraded."""
    parsed = urlparse(base_url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("the index URL must be https with a host")
    connection = http.client.HTTPSConnection(parsed.hostname, port=parsed.port, timeout=10)
    return probe_index(connection, name, version)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index-url", default="https://test.pypi.org")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args()
    versions = declared_versions(args.root)
    skip = should_skip(
        versions, lambda name, version: index_present(name, version, args.index_url.rstrip("/"))
    )
    print("true" if skip else "false")


if __name__ == "__main__":
    main()
