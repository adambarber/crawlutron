"""Build, smoke, and publish one multi-arch image index per release version.

Buildx cannot load a multi-arch build, so each platform is built, loaded, and
smoked from the host before any push; the published index is then read back.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import sys
from collections.abc import Mapping, Sequence

from utils.paths import REPO_ROOT


def _setup_paths() -> pathlib.Path:
    """Expose the test support package and return repo root."""
    _repo_root = REPO_ROOT
    sys.path.insert(0, str(_repo_root / "tests"))
    return _repo_root


_setup_paths()

from scripts.release._common import (
    IMAGE_NAME as _IMAGE_NAME,
)
from scripts.release._common import (
    _git_rev_parse,
    _require_env,
    _run,
    is_stable_semver,
    published_refs,
    registry_login,
    registry_targets,
)
from scripts.release.image_manifest import (
    Document,
    _format_digest_chain,
    _manifest_digest_chain,
    _manifest_platforms,
    _manifest_sources,
    _platform_gap,
)
from scripts.release.image_smoke import _smoke_image, _smoke_name
from tests._support._image_types import _HasCookies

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


def dockerfile_path() -> str:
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


def _assert_checkout_matches_tag(native_version: str, root: pathlib.Path | None = None) -> None:
    """Refuse unless HEAD is the release tag's peeled commit, printing both SHAs."""
    tag = f"{_IMAGE_NAME}-v{native_version}"
    repository_root = REPO_ROOT if root is None else root
    tagged = _git_rev_parse(f"{tag}^{{commit}}", repository_root)
    checkout = _git_rev_parse("HEAD", repository_root)
    if tagged is None:
        print(
            f"release tag {tag} does not resolve in this checkout (HEAD {checkout or 'unresolvable'})",
            file=sys.stderr,
        )
        sys.exit(4)
    if checkout is None:
        print(f"checkout HEAD does not resolve (tag {tag} peels to {tagged})", file=sys.stderr)
        sys.exit(4)
    if tagged != checkout:
        print(f"tag {tag} peels to {tagged}, checkout is {checkout}", file=sys.stderr)
        sys.exit(4)


def _docker_login(repository_owner: str) -> None:
    """Log in to every configured registry through the one shared door."""
    registry_login(repository_owner, registries=_registries, run=_run, read_env=_require_env)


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
            dockerfile_path(),
            ".",
        ],
        capture=True,
        timeout=None,
    )
    if build_result.returncode != 0:
        print(f"Docker build failed for {platform}: {build_result.stderr}", file=sys.stderr)
        sys.exit(3)


def _local_image(native_version: str, platform: str) -> str:
    """A local-only tag for one platform; it never becomes a release reference."""
    arch = platform.rsplit("/", 1)[-1]
    return f"{_IMAGE_NAME}-platform:{native_version.lower()}-{arch}"


def _generate_sbom(image: str, path: pathlib.Path) -> None:
    """Scan one platform image with syft; the workflow attests the first platform's file."""
    syft = shutil.which("syft")
    if syft is None:
        print("syft is not installed; the workflow installs it before this script runs", file=sys.stderr)
        sys.exit(3)
    result = _run(
        [syft, image, "-o", f"cyclonedx-json={path}"],
        capture=True,
        timeout=None,
    )
    if result.returncode != 0:
        print(f"SBOM generation failed: {result.stderr}", file=sys.stderr)
        sys.exit(3)


def sbom_path(platform: str) -> pathlib.Path:
    """The per-platform SBOM file named after its architecture."""
    arch = platform.rsplit("/", 1)[-1]
    return pathlib.Path(f"{_IMAGE_NAME}-sbom-{arch}.cdx.json")


def _push_image(image: str) -> None:
    """Push one per-platform image; a refusal aborts before any index exists."""
    push_result = _run(["docker", "push", image], capture=True, timeout=None)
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
    push = _run(["docker", "manifest", "push", "--purge", reference], capture=True, timeout=None)
    if push.returncode != 0:
        print(f"Manifest push failed for {reference}: {push.stderr}", file=sys.stderr)
        sys.exit(4)


def _manifest_document(reference: str, *, subject: str = "Published manifest") -> Document:
    """The raw manifest document a reference serves, read back via imagetools inspect."""
    result = _run(
        ["docker", "buildx", "imagetools", "inspect", "--raw", reference],
        capture=True,
    )
    if result.returncode != 0:
        print(f"{subject} inspection failed: {result.stderr}", file=sys.stderr)
        sys.exit(4)
    document: Document = json.loads(result.stdout)
    return document


def _served_platforms(reference: str) -> frozenset[str]:
    """The platforms the registry actually serves for a reference, read back raw."""
    return _manifest_platforms(_manifest_document(reference))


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


def _assert_source_manifest_identity(local: str, source: str) -> None:
    """Refuse when the served per-platform manifest differs from the local built image.

    Compares the manifest config+layer digest chain (not tags, not config-only
    image ID). A mismatch means the registry is not serving the image that was
    built and pushed.
    """
    local_document = _manifest_document(local, subject="Local image manifest")
    served_document = _manifest_document(source)
    try:
        local_chain = _manifest_digest_chain(local_document)
    except ValueError as exc:
        print(
            f"Local image manifest for {source} is not a comparable single-platform manifest: {exc}",
            file=sys.stderr,
        )
        sys.exit(4)
    try:
        served_chain = _manifest_digest_chain(served_document)
    except ValueError as exc:
        print(
            f"Published manifest for {source} is not a comparable single-platform manifest: {exc}",
            file=sys.stderr,
        )
        sys.exit(4)
    if local_chain != served_chain:
        print(
            "Published image manifest digest chain mismatch for "
            f"{source}: expected {_format_digest_chain(local_chain)}; "
            f"served {_format_digest_chain(served_chain)}",
            file=sys.stderr,
        )
        sys.exit(4)


def _assert_published_source_identities(local: Mapping[str, str], sources: Sequence[str]) -> None:
    """Every per-platform source ref must serve the same manifest chain as its local image."""
    for platform, source in zip(local, sources, strict=True):
        _assert_source_manifest_identity(local[platform], source)


def _publish(images: tuple[str, ...], local: dict[str, str]) -> dict[str, str]:
    """Push every platform for every target, then read each published index digest."""
    sources = {image: _manifest_sources(image, tuple(local)) for image in images}
    for image in images:
        for platform, source in zip(local, sources[image], strict=True):
            _stage_image(local[platform], source)
            _push_image(source)
    for image in images:
        _publish_manifest(image, sources[image])
        _assert_index_platforms(image)
        _assert_published_source_identities(local, sources[image])
    return {image: _index_digest(image) for image in images}


def _attestation_subjects(
    references: tuple[str, ...], digests: Mapping[str, str]
) -> tuple[dict[str, str], ...]:
    """The unique (repository name, index digest) subjects to attest, in published order."""
    seen: set[tuple[str, str]] = set()
    subjects: list[dict[str, str]] = []
    for reference in references:
        repository = reference.rsplit(":", 1)[0]
        digest = digests[reference]
        if (repository, digest) not in seen:
            seen.add((repository, digest))
            subjects.append({"name": repository, "digest": digest})
    return tuple(subjects)


def _export_outputs(digests: Mapping[str, str], sbom_path: pathlib.Path, references: tuple[str, ...]) -> None:
    """Hand every published ref, attestation subject and SBOM path to the workflow."""
    github_output = os.environ.get("GITHUB_OUTPUT")
    if not github_output:
        print("GITHUB_OUTPUT is required so the SBOM attestation can address the push")
        sys.exit(2)
    subjects = _attestation_subjects(references, digests)
    with open(github_output, "a", encoding="utf-8") as out:
        out.write(f"sbom-path={sbom_path}\n")
        out.write(f"refs={json.dumps(list(references))}\n")
        out.write(f"subjects={json.dumps(list(subjects))}\n")


#: Every registry the release publishes to, as (host, namespace, username env, token env).
def _registries(repository_owner: str) -> tuple[tuple[str, str, str, str], ...]:
    """Every configured registry, read from the one shared roster."""
    return registry_targets(repository_owner)


def _is_stable_semver(native_version: str) -> bool:
    """True only for a stable X.Y.Z release: no prerelease or local segment."""
    return is_stable_semver(native_version)


def _image_tags(native_version: str, repository_owner: str) -> tuple[str, ...]:
    """OCI image references for a released version, one per registry and tag.

    The one shared ``published_refs`` formula; a stable X.Y.Z release returns the
    version ref and :latest, a prerelease or local version returns the version ref only.
    """
    return published_refs(native_version, repository_owner, registries=_registries)


def _image_tag(native_version: str, repository_owner: str) -> str:
    """The OCI image reference for a released version."""
    return _image_tags(native_version, repository_owner)[0]


def main() -> int:
    if "--login-only" in sys.argv[1:]:
        _docker_login(_require_env("GITHUB_REPOSITORY_OWNER"))
        return 0
    native_version, repository_owner = _validate_env()
    images = _image_tags(native_version, repository_owner)
    local = {platform: _local_image(native_version, platform) for platform in PLATFORMS}

    _docker_login(repository_owner)
    _assert_checkout_matches_tag(native_version)
    for platform in PLATFORMS:
        _build_image(local[platform], platform)
    for platform in PLATFORMS:
        try:
            _smoke_image(_smoke_name(platform), local[platform], native_version)
        finally:
            _run(["docker", "rm", "-f", _smoke_name(platform)], capture=True)
    for platform in PLATFORMS:
        _generate_sbom(local[platform], sbom_path(platform))

    digests = _publish(images, local)
    _export_outputs(digests, sbom_path(PLATFORMS[0]), images)
    print(f"image built, smoked, SBOMed, and published for {', '.join(PLATFORMS)}: {', '.join(images)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
