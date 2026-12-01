"""Build, smoke-test, and push a container image for the release version.

This replaces the `image` job from release.yml. The SBOM is generated here
(pre-push, rehearsable) and published by the workflow's attest-sbom step.
"""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
import sys

from utils.paths import REPO_ROOT


def _setup_paths() -> pathlib.Path:
    """Expose the test support package and return repo root."""
    _repo_root = REPO_ROOT
    sys.path.insert(0, str(_repo_root / "tests"))
    return _repo_root


_setup_paths()

from scripts.release._common import _require_env, _run
from tests._support._image_types import _HasCookies

SBOM_PATH = pathlib.Path("crawlutron-sbom.cdx.json")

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
    return native_version, repository_owner


def _docker_login() -> None:
    github_actor = _require_env("GITHUB_ACTOR")
    github_token = _require_env("GITHUB_TOKEN")
    login_result = _run(
        [
            "docker",
            "login",
            "ghcr.io",
            "--password-stdin",
            "-u",
            github_actor,
        ],
        capture=True,
        input=github_token,
    )
    if login_result.returncode != 0:
        print(f"Docker login failed: {login_result.stderr}", file=sys.stderr)
        sys.exit(3)


def _build_image(image: str) -> None:
    build_result = _run(
        [
            "docker",
            "build",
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
        print(f"Docker build failed: {build_result.stderr}", file=sys.stderr)
        sys.exit(3)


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


def _generate_sbom(image: str) -> None:
    """Scan the loaded image with syft; the workflow attests the file post-push."""
    syft = shutil.which("syft")
    if syft is None:
        print("syft is not installed; the workflow installs it before this script runs", file=sys.stderr)
        sys.exit(3)
    result = subprocess.run(
        [syft, image, "-o", f"cyclonedx-json={SBOM_PATH}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        print(f"SBOM generation failed: {result.stderr}", file=sys.stderr)
        sys.exit(3)


def _push_image(image: str) -> str:
    """Push the smoke-passed image and return its registry digest."""
    push_result = _run(["docker", "push", image], capture=True)
    if push_result.returncode != 0:
        print(f"Docker push failed: {push_result.stderr}", file=sys.stderr)
        sys.exit(4)

    digest_result = _run(
        [
            "docker",
            "buildx",
            "imagetools",
            "inspect",
            image,
            "--format",
            "{{.Manifest.Digest}}",
        ],
        capture=True,
    )
    if digest_result.returncode != 0:
        print(f"Attestation digest lookup failed: {digest_result.stderr}", file=sys.stderr)
        sys.exit(4)
    return digest_result.stdout.strip()


def _export_outputs(digest: str) -> None:
    """Hand the digest and SBOM path to the workflow's attest step."""
    github_output = os.environ.get("GITHUB_OUTPUT")
    if not github_output:
        print("GITHUB_OUTPUT is required so the SBOM attestation can address the push")
        sys.exit(2)
    with open(github_output, "a", encoding="utf-8") as out:
        out.write(f"digest={digest}\n")
        out.write(f"sbom-path={SBOM_PATH}\n")


_STABLE_SEMVER = re.compile(r"\d+\.\d+\.\d+")


def _is_stable_semver(native_version: str) -> bool:
    """True only for a stable X.Y.Z release: no prerelease or local segment."""
    return _STABLE_SEMVER.fullmatch(native_version) is not None


def _image_tags(native_version: str, repository_owner: str) -> tuple[str, ...]:
    """OCI image references for a released version.

    A stable X.Y.Z release returns the version ref and :latest; a prerelease or
    local version returns the version ref only, so it never moves :latest.
    """
    tag = native_version.lower().replace("+", "-")
    base = f"ghcr.io/{repository_owner}/crawlutron:{tag}"
    if _is_stable_semver(native_version):
        return (base, f"ghcr.io/{repository_owner}/crawlutron:latest")
    return (base,)


def _image_tag(native_version: str, repository_owner: str) -> str:
    """The OCI image reference for a released version."""
    return _image_tags(native_version, repository_owner)[0]


def main() -> int:
    native_version, repository_owner = _validate_env()
    images = _image_tags(native_version, repository_owner)
    name = "crawlutron-smoke"

    _docker_login()
    _build_image(images[0])

    try:
        _smoke_image(name, images[0], native_version)
    finally:
        _run(["docker", "rm", "-f", name], capture=True)

    _generate_sbom(images[0])
    for extra in images[1:]:
        tag_result = _run(["docker", "tag", images[0], extra], capture=True)
        if tag_result.returncode != 0:
            print(f"Docker tag failed: {tag_result.stderr}", file=sys.stderr)
            sys.exit(3)
    digest = _push_image(images[0])
    for image in images[1:]:
        digest = _push_image(image)
    _export_outputs(digest)
    print(f"image built, smoked, SBOMed, and pushed: {images[0]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
