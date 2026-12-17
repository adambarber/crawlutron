"""Common utilities for release scripts."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path

from scripts.git_files import run_git
from utils.paths import REPO_ROOT

UV = "uv"

#: Default per-call deadline in seconds; long operations pass None or a longer bound explicitly.
DEFAULT_RUN_TIMEOUT_SECONDS = 600
#: Return code ``_run`` reports when a command exceeds its deadline.
TIMEOUT_RETURN_CODE = 124
#: Prefix ``_run`` puts on the stderr it synthesizes for a missed deadline.
TIMEOUT_STDERR_PREFIX = "timed out after "

#: The published image name every release surface names; one literal, one owner.
IMAGE_NAME = "crawlutron"

# Pinned twine door: dev extra pins twine; version locked in uv.lock.
# Routes every release-time twine check through this door instead of uvx.
TWINE = [UV, "run", "--extra", "dev", "twine"]


#: One registry target: its host, its namespace, and the env vars holding its identity.
RegistryTarget = tuple[str, str, str, str]
Registries = Callable[[str], tuple[RegistryTarget, ...]]
Runner = Callable[..., subprocess.CompletedProcess[str]]
EnvReader = Callable[[str], str]


def _run(
    cmd: list[str],
    *,
    capture: bool = True,
    check: bool = False,
    env: dict[str, str] | None = None,
    input: str | None = None,
    cwd: Path | None = None,
    timeout: float | None = DEFAULT_RUN_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess[str]:
    """Run a command in the repo root or ``cwd``; a missed ``timeout`` is a named verdict."""
    try:
        return subprocess.run(
            cmd,
            cwd=str(cwd or REPO_ROOT),
            capture_output=capture,
            text=True,
            check=check,
            env=env,
            input=input,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            cmd,
            TIMEOUT_RETURN_CODE,
            "",
            f"{TIMEOUT_STDERR_PREFIX}{timeout}s: {shlex.join(cmd)}",
        )


def timed_out(result: subprocess.CompletedProcess[str]) -> bool:
    """Whether ``_run`` synthesized this non-zero result from a missed deadline."""
    return result.returncode == TIMEOUT_RETURN_CODE and result.stderr.startswith(TIMEOUT_STDERR_PREFIX)


def _require_env(var: str) -> str:
    """Get required environment variable or exit with error."""
    value = os.environ.get(var, "")
    if not value:
        print(f"ERROR: {var} environment variable is required", file=sys.stderr)
        sys.exit(2)
    return value


def _require_env_optional(var: str) -> str:
    """Get optional environment variable."""
    return os.environ.get(var, "")


def _release_credentials() -> tuple[str, str]:
    """The tag and token every release-attachment step needs."""
    return _require_env("TAG"), _require_env("GH_TOKEN")


def _gh_release_upload(tag: str, token: str, files: list[str], error: str) -> None:
    """Attach files to a release, refusing with a named error on failure."""
    result = _run(
        ["gh", "release", "upload", tag, *files, "--clobber"],
        capture=True,
        env={**os.environ, "GH_TOKEN": token},
    )
    if result.returncode != 0:
        print(f"{error}: {result.stderr}", file=sys.stderr)
        sys.exit(4)


def registry_targets(repository_owner: str) -> tuple[RegistryTarget, ...]:
    """Every registry the release publishes to, each with the env vars naming its identity.

    A target without a namespace is not a target; Docker Hub is dropped when the
    operator configured none, and ghcr always names the owner as its namespace.
    """
    entries: list[RegistryTarget] = [("ghcr.io", repository_owner, "GITHUB_ACTOR", "GITHUB_TOKEN")]
    if hub_namespace := os.environ.get("DOCKERHUB_USERNAME", ""):
        entries.append(("docker.io", hub_namespace, "DOCKERHUB_USERNAME", "DOCKERHUB_TOKEN"))
    return tuple(entries)


#: A stable release moves :latest; a prerelease or local build never does.
_STABLE_SEMVER = re.compile(r"\d+\.\d+\.\d+")


def is_stable_semver(version: str) -> bool:
    """True only for a stable X.Y.Z release: no prerelease or local segment."""
    return _STABLE_SEMVER.fullmatch(version) is not None


def image_version(tag: str) -> str | None:
    """The version an image-publishing root tag names, or None for another tag."""
    prefix = f"{IMAGE_NAME}-v"
    if not tag.startswith(prefix):
        return None
    return tag[len(prefix) :]


def published_refs(
    version: str,
    repository_owner: str,
    *,
    registries: Registries | None = None,
) -> tuple[str, ...]:
    """Every OCI image reference a release of ``version`` publishes, across every registry target.

    One formula feeds the push, the signer and the attester: the tag is normalized the
    same way for all three, and a stable release adds ``:latest`` once per registry.
    """
    roster = registries or registry_targets
    tag = version.lower().replace("+", "-")
    suffixes = (tag, "latest") if is_stable_semver(version) else (tag,)
    return tuple(
        f"{host}/{namespace}/{IMAGE_NAME}:{suffix}"
        for host, namespace, _username_env, _token_env in roster(repository_owner)
        for suffix in suffixes
    )


def missing_published_refs(published: tuple[str, ...], covered: tuple[str, ...]) -> tuple[str, ...]:
    """Published references absent from ``covered``; an empty tuple means complete coverage."""
    covered_set = set(covered)
    return tuple(reference for reference in published if reference not in covered_set)


def registry_login(
    repository_owner: str,
    *,
    registries: Registries,
    run: Runner,
    read_env: EnvReader,
) -> None:
    """Log in to every registry; each token arrives on stdin, never on argv.

    Cosign and docker push read the same config, so one door serves the build and
    the backfill that signs an image it never built.
    """
    if os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
        print("pull_request event: no registry login, so no fork path can push")
        return
    for host, _namespace, username_env, token_env in registries(repository_owner):
        login = run(
            ["docker", "login", host, "--password-stdin", "-u", read_env(username_env)],
            capture=True,
            input=read_env(token_env),
        )
        if login.returncode != 0:
            print(f"Docker login failed for {host}: {login.stderr}", file=sys.stderr)
            sys.exit(3)


def _manifest(root: Path = REPO_ROOT) -> dict[str, object]:
    return tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))


def _members(table) -> tuple[str, ...]:
    """The member patterns declared by the root workspace manifest."""
    workspace = table.get("tool", {}).get("uv", {}).get("workspace", {})
    return tuple(str(pattern) for pattern in workspace.get("members", ()))


def _expand(root: Path, pattern: str) -> tuple[Path, ...]:
    """The directories a member pattern names; a glob expands to its matches.

    An empty, self-referential, or absolute-equal-root pattern names nothing; any other
    absolute pattern, or one escaping the root, raises ``RuntimeError`` for the exit-3 contract.
    """
    if not pattern or (root / pattern).resolve() == root.resolve():
        return ()
    candidate = root / pattern
    if Path(pattern).is_absolute() or not candidate.resolve().is_relative_to(root.resolve()):
        raise RuntimeError(
            f"workspace member pattern must be a relative path inside the repository root: {pattern!r}"
        )
    if candidate.is_dir():
        return (candidate,)
    return tuple(sorted(path for path in root.glob(pattern) if path.is_dir()))


def _project(path: Path) -> dict[str, object]:
    return tomllib.loads((path / "pyproject.toml").read_text(encoding="utf-8"))["project"]


def _entry(root: Path, directory: Path) -> dict[str, str]:
    project = _project(directory)
    name = str(project["name"])
    return {
        "name": name,
        "selector": name,
        "version": str(project["version"]),
        "tag": f"{name}-v{project['version']}",
        "path": "." if directory == root else directory.relative_to(root).as_posix(),
    }


def roster(root: Path = REPO_ROOT) -> list[dict[str, str]]:
    """Root project plus every workspace member, name from each manifest."""
    table = _manifest(root)
    entries = [_entry(root, root)]
    for pattern in _members(table):
        entries.extend(_entry(root, member) for member in _expand(root, pattern))
    return entries


def _tags_at(root: Path = REPO_ROOT, target: str = "HEAD") -> frozenset[str]:
    """Tags pointing at ``target`` (a commit id or HEAD) through the hermetic git door."""
    listing = run_git("tag", "--points-at", target, root=root)
    if listing is None:
        raise RuntimeError(f"could not read the tags at {target}")
    return frozenset(listing.decode().split())


def _git_rev_parse(target: str, root: Path) -> str | None:
    """The commit a ref names in ``root``, or None when it cannot be resolved."""
    resolved = run_git("rev-parse", target, root=root)
    return resolved.decode().strip() if resolved is not None else None


def commit_at(head_sha: str, root: Path) -> str:
    """Resolve ``head_sha`` to a commit in ``root``; a name that is not one is refused."""
    resolved = run_git("rev-parse", "--verify", "--quiet", f"{head_sha}^{{commit}}", root=root)
    if not resolved:
        raise RuntimeError(f"HEAD_SHA {head_sha!r} names no commit in this checkout")
    return resolved.decode().strip()


def released(root: Path = REPO_ROOT, tag: str | None = None, at: str = "HEAD") -> list[dict[str, str]]:
    """Roster entries whose ``<name>-v<version>`` tag is released at ``at``."""
    tags = frozenset({tag}) if tag else _tags_at(root, at)
    entries = roster(root)
    return [entry for entry in entries if f"{entry['name']}-v{entry['version']}" in tags]


def selected_component(entries: list[dict[str, str]], tag: str | None = None) -> dict[str, str] | None:
    """Select exactly one released component; fail closed (None) when ambiguous."""
    if tag:
        matches = [entry for entry in entries if entry["tag"] == tag]
    else:
        matches = list(entries)
    return matches[0] if len(matches) == 1 else None
