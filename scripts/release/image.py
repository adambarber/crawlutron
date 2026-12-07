"""Build, smoke, and publish one multi-arch image index per release version.

Buildx cannot load a multi-arch build, so each platform is built, loaded, and
smoked from the host before any push; the published index is then read back.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence

from utils.paths import REPO_ROOT


def _setup_paths() -> pathlib.Path:
    """Expose the test support package and return repo root."""
    _repo_root = REPO_ROOT
    sys.path.insert(0, str(_repo_root / "tests"))
    return _repo_root


_setup_paths()

from scripts.release._common import _require_env, _run
from scripts.release.image_manifest import (
    Document,
    _manifest_platforms,
    _manifest_sources,
    _platform_gap,
)
from tests._support._image_types import _HasCookies

#: The image name every registry publishes under.
_IMAGE_NAME = "crawlutron"

#: Every platform the release publishes; the index must list exactly these.
PLATFORMS = ("linux/amd64", "linux/arm64")

#: The console script that names the deployable service app.
_SERVICE_SCRIPT = "crawlutron-service"


def _declares_service_script(directory: pathlib.Path) -> bool:
    """True if this member's manifest declares the service console script."""
    from scripts.release._common import _project

    if not (directory / "pyproject.toml").is_file():
        return False
    scripts = _project(directory).get("scripts")
    return isinstance(scripts, dict) and _SERVICE_SCRIPT in scripts


def _dockerfile_path() -> str:
    """The Dockerfile owned by the app that declares the service console script.

    Derived from the member manifests, so the image is built from the file the
    deploying app owns and a hand-typed path can never point at a stale copy.
    """
    from scripts.release._common import _expand, _manifest, _members

    root = REPO_ROOT
    owners = [
        directory
        for pattern in _members(_manifest(root))
        for directory in _expand(root, pattern)
        if _declares_service_script(directory)
    ]
    if len(owners) != 1 or not (owners[0] / "Dockerfile").is_file():
        raise SystemExit(f"expected one service app owning a Dockerfile, found {sorted(owners)}")
    return (owners[0] / "Dockerfile").relative_to(root).as_posix()


async def _get_cookie_names(context: _HasCookies, target: str) -> list[str]:
    """Get cookie names with proper type hints."""
    cookies = await context.cookies(target)
    return [c["name"] for c in cookies]


async def _get_cookie_jar(context: _HasCookies, target: str) -> dict[str, str]:
    """Get cookie jar with proper type hints."""
    cookies = await context.cookies(target)
    return {c["name"]: c["value"] for c in cookies}


def _validate_env() -> tuple[str, str]:
    native_version = os.environ.get("NATIVE_VERSION", "")
    if not native_version:
        print("root not released; image entrypoint no-op")
        sys.exit(0)
    repository_owner = _require_env("GITHUB_REPOSITORY_OWNER")
    _require_env("DOCKERHUB_USERNAME")
    _require_env("DOCKERHUB_TOKEN")
    return native_version, repository_owner


def _docker_login(repository_owner: str) -> None:
    """Log in to every configured registry; each token arrives on stdin, never argv."""
    if os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
        print("pull_request event: no registry login, so no fork path can push")
        return
    for host, _namespace, username_env, token_env in _registries(repository_owner):
        username = _require_env(username_env)
        login_result = _run(
            ["docker", "login", host, "--password-stdin", "-u", username],
            capture=True,
            input=_require_env(token_env),
        )
        if login_result.returncode != 0:
            print(f"Docker login failed for {host}: {login_result.stderr}", file=sys.stderr)
            sys.exit(3)


def _build_image(image: str, platform: str) -> None:
    """Build one platform and load it into the daemon so the host can smoke it."""
    build_result = _run(
        [
            "docker",
            "buildx",
            "build",
            "--platform",
            platform,
            "--target",
            "runtime",
            "--load",
            "--tag",
            image,
            "--file",
            _dockerfile_path(),
            ".",
        ],
        capture=True,
    )
    if build_result.returncode != 0:
        print(f"Docker build failed for {platform}: {build_result.stderr}", file=sys.stderr)
        sys.exit(3)


def _local_image(native_version: str, platform: str) -> str:
    """A local-only tag for one platform; it never becomes a release reference."""
    arch = platform.rsplit("/", 1)[-1]
    return f"{_IMAGE_NAME}-platform:{native_version.lower()}-{arch}"


def _smoke_name(platform: str) -> str:
    """The container name used while smoking one platform."""
    return f"{_IMAGE_NAME}-smoke-{platform.rsplit('/', 1)[-1]}"


def _run_container(name: str, image: str) -> None:
    _run(["docker", "rm", "-f", name], capture=True)
    docker_run = _run(
        [
            "docker",
            "run",
            "-d",
            "--name",
            name,
            "-e",
            "CRAWLUTRON_HOST=0.0.0.0",
            "-e",
            "CRAWLUTRON_EGRESS_PROXY_URL=",
            "-p",
            "8765:8765",
            image,
        ],
        capture=True,
    )
    if docker_run.returncode != 0:
        print(f"Docker run failed: {docker_run.stderr}", file=sys.stderr)
        sys.exit(3)


def _wait_for_health(name: str) -> None:
    health_passed = False
    for _ in range(60):
        result = _run(
            ["curl", "--noproxy", "*", "-fsS", "http://127.0.0.1:8765/health"],
            capture=True,
        )
        if result.returncode == 0:
            health_passed = True
            break
        _run(["sleep", "1"], capture=True)

    if not health_passed:
        inspect = _run(
            ["docker", "inspect", "-f", "{{.State.Status}} {{.State.ExitCode}}", name],
            capture=True,
        )
        logs = _run(["docker", "logs", name], capture=True)
        print("Smoke failed: health check timed out", file=sys.stderr)
        print(f"inspect: {inspect.stdout}", file=sys.stderr)
        print(f"logs: {logs.stdout}", file=sys.stderr)
        sys.exit(3)


def _check_ready() -> None:
    ready_result = _run(
        ["curl", "--noproxy", "*", "-fsS", "http://127.0.0.1:8765/ready"],
        capture=True,
    )
    if ready_result.returncode != 0:
        print("Smoke failed: /ready not accessible", file=sys.stderr)
        sys.exit(3)


def _exec_python_probe(name: str, probe: str) -> tuple[int, str, str]:
    """Run a Python probe inside the container and return (exit_code, stdout, stderr)."""
    result = _run(
        [
            "docker",
            "exec",
            name,
            "/app/.venv/bin/python",
            "-c",
            probe,
        ],
        capture=True,
    )
    return result.returncode, result.stdout, result.stderr


def _check_baked_version(name: str, native_version: str) -> None:
    code, out, err = _exec_python_probe(
        name,
        "from importlib.metadata import version; print(version('crawlutron'))",
    )
    if code != 0:
        print(f"Smoke failed: could not bake version: {err}", file=sys.stderr)
        sys.exit(3)

    baked_version = out.strip()
    if baked_version != native_version:
        msg = f"Smoke failed: version mismatch: baked={baked_version}, expected={native_version}"
        print(msg, file=sys.stderr)
        sys.exit(3)


def _check_baked_proxy(name: str) -> None:
    """Verify the in-process loopback proxy starts and accepts a TCP connection."""
    probe = (
        "from crawlutron.config.settings_cache import get_cached_settings;"
        "from crawlutron.transport.egress_proxy_runtime import egress_proxy_url;"
        "from safe_url import HostPolicy;"
        "import socket;"
        "settings = get_cached_settings();"
        "assert settings.egress_proxy_url == '', "
        "f'Expected empty egress_proxy_url, got {settings.egress_proxy_url}';"
        "policy = HostPolicy.from_settings(settings);"
        "url = egress_proxy_url(policy=policy, settings=settings);"
        "assert url.startswith('http://127.0.0.1:'), "
        "f'Proxy URL not loopback: {url}';"
        "port = int(url.split(':')[-1]);"
        "s = socket.create_connection(('127.0.0.1', port), timeout=2);"
        "s.close();"
        "print(url)"
    )
    code, out, err = _exec_python_probe(name, probe)
    if code != 0:
        print(f"Smoke failed: baked proxy check failed: {err}", file=sys.stderr)
        if out:
            print(f"stdout: {out}", file=sys.stderr)
        sys.exit(3)


def _smoke_image(name: str, image: str, native_version: str) -> None:
    _run_container(name, image)
    _wait_for_health(name)
    _check_ready()
    _check_baked_version(name, native_version)
    _check_baked_proxy(name)


def _generate_sbom(image: str, path: pathlib.Path) -> None:
    """Scan one platform image with syft; the workflow attests the first platform's file."""
    syft = shutil.which("syft")
    if syft is None:
        print("syft is not installed; the workflow installs it before this script runs", file=sys.stderr)
        sys.exit(3)
    result = subprocess.run(
        [syft, image, "-o", f"cyclonedx-json={path}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        print(f"SBOM generation failed: {result.stderr}", file=sys.stderr)
        sys.exit(3)


def _sbom_path(platform: str) -> pathlib.Path:
    """The per-platform SBOM file named after its architecture."""
    arch = platform.rsplit("/", 1)[-1]
    return pathlib.Path(f"{_IMAGE_NAME}-sbom-{arch}.cdx.json")


def _push_image(image: str) -> None:
    """Push one per-platform image; a refusal aborts before any index exists."""
    push_result = _run(["docker", "push", image], capture=True)
    if push_result.returncode != 0:
        print(f"Docker push failed: {push_result.stderr}", file=sys.stderr)
        sys.exit(4)


def _stage_image(local: str, reference: str) -> None:
    """Point a per-platform registry reference at the locally loaded image."""
    tag_result = _run(["docker", "tag", local, reference], capture=True)
    if tag_result.returncode != 0:
        print(f"Docker tag failed: {tag_result.stderr}", file=sys.stderr)
        sys.exit(3)


def _publish_manifest(reference: str, sources: Sequence[str]) -> None:
    """Assemble the pushed platform images into one list, then publish it."""
    create = _run(["docker", "manifest", "create", "--amend", reference, *sources], capture=True)
    if create.returncode != 0:
        print(f"Manifest create failed for {reference}: {create.stderr}", file=sys.stderr)
        sys.exit(4)
    push = _run(["docker", "manifest", "push", "--purge", reference], capture=True)
    if push.returncode != 0:
        print(f"Manifest push failed for {reference}: {push.stderr}", file=sys.stderr)
        sys.exit(4)


def _served_platforms(reference: str) -> frozenset[str]:
    """The platforms the registry actually serves for a reference, read back raw."""
    result = _run(
        ["docker", "buildx", "imagetools", "inspect", "--raw", reference],
        capture=True,
    )
    if result.returncode != 0:
        print(f"Published manifest inspection failed: {result.stderr}", file=sys.stderr)
        sys.exit(4)
    document: Document = json.loads(result.stdout)
    return _manifest_platforms(document)


def _assert_index_platforms(reference: str) -> None:
    """The registry must serve exactly the declared platforms, or the release refuses."""
    gap = _platform_gap(_served_platforms(reference), PLATFORMS)
    if gap:
        print(f"Manifest {reference} {gap}", file=sys.stderr)
        sys.exit(4)


def _index_digest(reference: str) -> str:
    """The digest the attestation step signs: the published index, not a platform image."""
    digest_result = _run(
        [
            "docker",
            "buildx",
            "imagetools",
            "inspect",
            reference,
            "--format",
            "{{.Manifest.Digest}}",
        ],
        capture=True,
    )
    if digest_result.returncode != 0:
        print(f"Attestation digest lookup failed: {digest_result.stderr}", file=sys.stderr)
        sys.exit(4)
    return digest_result.stdout.strip()


def _publish(images: tuple[str, ...], local: dict[str, str]) -> str:
    """Push every platform for every target, then one index per tag."""
    sources = {image: _manifest_sources(image, tuple(local)) for image in images}
    for image in images:
        for platform, source in zip(local, sources[image], strict=True):
            _stage_image(local[platform], source)
            _push_image(source)
    for image in images:
        _publish_manifest(image, sources[image])
        _assert_index_platforms(image)
    return _index_digest(images[0])


def _export_outputs(digest: str, sbom_path: pathlib.Path) -> None:
    """Hand the digest and SBOM path to the workflow's attest step."""
    github_output = os.environ.get("GITHUB_OUTPUT")
    if not github_output:
        print("GITHUB_OUTPUT is required so the SBOM attestation can address the push")
        sys.exit(2)
    with open(github_output, "a", encoding="utf-8") as out:
        out.write(f"digest={digest}\n")
        out.write(f"sbom-path={sbom_path}\n")


_STABLE_SEMVER = re.compile(r"\d+\.\d+\.\d+")


def _is_stable_semver(native_version: str) -> bool:
    """True only for a stable X.Y.Z release: no prerelease or local segment."""
    return _STABLE_SEMVER.fullmatch(native_version) is not None


#: Every registry the release publishes to, as (host, namespace, username env, token env).
def _registries(repository_owner: str) -> tuple[tuple[str, str, str, str], ...]:
    """Every configured registry as (host, namespace, username env, token env).

    A target without a namespace is not a target; the entrypoint requires both.
    """
    entries = [("ghcr.io", repository_owner, "GITHUB_ACTOR", "GITHUB_TOKEN")]
    if hub_namespace := os.environ.get("DOCKERHUB_USERNAME", ""):
        entries.append(("docker.io", hub_namespace, "DOCKERHUB_USERNAME", "DOCKERHUB_TOKEN"))
    return tuple(entries)


def _image_tags(native_version: str, repository_owner: str) -> tuple[str, ...]:
    """OCI image references for a released version, one per registry and tag.

    A stable X.Y.Z release returns the version ref and :latest; a prerelease or
    local version returns the version ref only, so it never moves :latest.
    """
    tag = native_version.lower().replace("+", "-")
    suffixes = (tag, "latest") if _is_stable_semver(native_version) else (tag,)
    return tuple(
        f"{host}/{namespace}/{_IMAGE_NAME}:{suffix}"
        for host, namespace, _username_env, _token_env in _registries(repository_owner)
        for suffix in suffixes
    )


def _image_tag(native_version: str, repository_owner: str) -> str:
    """The OCI image reference for a released version."""
    return _image_tags(native_version, repository_owner)[0]


def main() -> int:
    native_version, repository_owner = _validate_env()
    images = _image_tags(native_version, repository_owner)
    local = {platform: _local_image(native_version, platform) for platform in PLATFORMS}

    _docker_login(repository_owner)
    for platform in PLATFORMS:
        _build_image(local[platform], platform)
    for platform in PLATFORMS:
        try:
            _smoke_image(_smoke_name(platform), local[platform], native_version)
        finally:
            _run(["docker", "rm", "-f", _smoke_name(platform)], capture=True)
    for platform in PLATFORMS:
        _generate_sbom(local[platform], _sbom_path(platform))

    digest = _publish(images, local)
    _export_outputs(digest, _sbom_path(PLATFORMS[0]))
    print(f"image built, smoked, SBOMed, and published for {', '.join(PLATFORMS)}: {images[0]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
