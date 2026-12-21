"""Upstream pin resolution: every `gh` call the pin tooling makes lives here.

Kept apart from the offline registry logic so `pin_verify check` never imports a
network path and the vendorer has one place to stub an upstream response.
"""

from __future__ import annotations

import json
import shutil
import subprocess

from scripts.pin_grammar import is_commit_sha, latest_stable_tag
from utils.upstream_failures import NOT_FOUND, RATE_LIMITED, UNAVAILABLE, UpstreamError

GH_API_TIMEOUT_SECONDS = 8


def _classify(stderr: str) -> str:
    """Map gh's stderr to the outcome it represents, never to a verdict about data."""
    lowered = stderr.lower()
    if "rate limit" in lowered or "abuse detection" in lowered:
        return RATE_LIMITED
    if "http 404" in lowered or "not found" in lowered:
        return NOT_FOUND
    return UNAVAILABLE


def _excerpt(stderr: str) -> str:
    """The first line of gh's stderr, so a 4 KB auth banner cannot bury the report."""
    return stderr.strip().splitlines()[0] if stderr.strip() else "no stderr"


def gh_api(endpoint: str) -> object | None:
    """One `gh api` response; raises UpstreamError when the call produced no answer.

    The distinction matters at the call site: a missing manifest (None) is a fact
    about the pinned repository, while a failed fetch is a fact about this run.
    """
    executable = shutil.which("gh")
    if executable is None:
        raise UpstreamError(UNAVAILABLE, "gh is not on PATH")
    try:
        result = subprocess.run(
            [executable, "api", endpoint],
            capture_output=True,
            text=True,
            timeout=GH_API_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise UpstreamError(
            UNAVAILABLE, f"gh api {endpoint} timed out after {GH_API_TIMEOUT_SECONDS}s"
        ) from None
    if result.returncode != 0:
        raise UpstreamError(_classify(result.stderr), _excerpt(result.stderr))
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        raise UpstreamError(UNAVAILABLE, f"gh api {endpoint} returned non-JSON") from None


def gh_value(endpoint: str) -> object | None:
    """One `gh api` response, or None when gh is absent or the call failed."""
    try:
        return gh_api(endpoint)
    except UpstreamError:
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
    if not is_commit_sha(sha) or gh_json(f"repos/{dependency}/commits/{sha}") is None:
        return None
    return sha


def resolve_annotated_tag_tree(dependency: str, version: str) -> tuple[str, str, str] | None:
    """Resolve an annotated tag to (tag_object, commit, tree), failing closed on any mismatch."""
    tag_name = version if version.startswith("v") else f"v{version}"
    ref = gh_json(f"repos/{dependency}/git/ref/tags/{tag_name}")
    ref_object = _object(ref, "object")
    tag_object = ref_object.get("sha") if ref_object else None
    if (
        ref_object is None
        or ref_object.get("type") != "tag"
        or not isinstance(tag_object, str)
        or not is_commit_sha(tag_object)
    ):
        return None
    tag = gh_json(f"repos/{dependency}/git/tags/{tag_object}")
    tag_object_payload = _object(tag, "object")
    if not isinstance(tag, dict) or tag.get("tag") != tag_name:
        return None
    commit = tag_object_payload.get("sha") if tag_object_payload else None
    if (
        tag_object_payload is None
        or tag_object_payload.get("type") != "commit"
        or not isinstance(commit, str)
        or not is_commit_sha(commit)
    ):
        return None
    commit_payload = gh_json(f"repos/{dependency}/commits/{commit}")
    if not isinstance(commit_payload, dict) or commit_payload.get("sha") != commit:
        return None
    commit_object = _object(commit_payload, "commit")
    tree_object = _object(commit_object, "tree") if commit_object else None
    tree = tree_object.get("sha") if tree_object else None
    if not isinstance(tree, str) or not is_commit_sha(tree):
        return None
    return tag_object, commit, tree


def latest_version(dependency: str) -> str | None:
    """Latest stable upstream tag from the tag list, not a bundle-style release."""
    items = gh_items(f"repos/{dependency}/tags?per_page=100") or []
    tags = [item["name"] for item in items if isinstance(item, dict) and isinstance(item.get("name"), str)]
    tag = latest_stable_tag(tags)
    return tag.removeprefix("v") if tag else None
