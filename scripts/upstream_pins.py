"""Upstream pin resolution: every `gh` call the pin tooling makes lives here.

Kept apart from the offline registry logic so `pin_verify check` never imports a
network path and the vendorer has one place to stub an upstream response.
"""

from __future__ import annotations

import json
import shutil
import subprocess

from scripts.pin_grammar import SHA, latest_stable_tag


def gh_value(endpoint: str) -> object | None:
    """One `gh api` response, or None when gh is absent or the call failed."""
    executable = shutil.which("gh")
    if executable is None:
        return None
    result = subprocess.run(
        [executable, "api", endpoint],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        return None
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        return None


def gh_json(endpoint: str) -> dict[str, object] | None:
    data = gh_value(endpoint)
    return data if isinstance(data, dict) else None


def gh_items(endpoint: str) -> list[object] | None:
    data = gh_value(endpoint)
    return data if isinstance(data, list) else None


def _object(value: object, key: str) -> dict[str, object] | None:
    nested = value.get(key) if isinstance(value, dict) else None
    return nested if isinstance(nested, dict) else None


def peel_to_commit(dependency: str, version: str) -> str | None:
    """The commit a `v<version>` tag resolves to, peeling an annotated tag once."""
    ref = gh_json(f"repos/{dependency}/git/ref/tags/v{version}")
    obj = _object(ref, "object")
    sha, kind = obj.get("sha") if obj else None, obj.get("type") if obj else None
    if not isinstance(sha, str) or not isinstance(kind, str):
        return None
    if kind == "tag":
        tag = gh_json(f"repos/{dependency}/git/tags/{sha}")
        peeled = _object(tag, "object")
        sha = peeled.get("sha") if peeled else None
        if not isinstance(sha, str):
            return None
    if not SHA.fullmatch(sha) or gh_json(f"repos/{dependency}/commits/{sha}") is None:
        return None
    return sha


def latest_version(dependency: str) -> str | None:
    """Latest stable upstream tag from the tag list, not a bundle-style release."""
    items = gh_items(f"repos/{dependency}/tags?per_page=100") or []
    tags = [item["name"] for item in items if isinstance(item, dict) and isinstance(item.get("name"), str)]
    tag = latest_stable_tag(tags)
    return tag.removeprefix("v") if tag else None
