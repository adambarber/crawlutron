"""Keyless-sign every digest of a published image: the index and each platform.

Published refs come from ``published_refs()``; only ``release-backfill.yml``'s
explicit ``IMAGE`` override replaces that roster, and ``release.yml`` never sets it.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from scripts.release._common import (
    _require_env,
    _run,
    image_version,
    missing_published_refs,
    published_refs,
    registry_targets,
)
from scripts.walk_primitives import read_file_text

_DIGEST_PREFIX = "sha256:"


#: The config keys docker itself reads as "this host has a credential".
_CREDENTIAL_KEYS = ("auths", "credHelpers")

#: Docker Hub's config key, whose auths row is never named "docker.io".
_HUB_ALIASES = frozenset({"docker.io", "index.docker.io"})
_HUB_CONFIG_KEY = "https://index.docker.io/v1/"


def _named_hosts(host: str) -> tuple[str, ...]:
    """The config keys that can name this registry's credential."""
    if host in _HUB_ALIASES:
        return (host, _HUB_CONFIG_KEY)
    return (host,)


def _require_registry_config(host: str) -> bool:
    """Whether the docker config holds a credential for that registry.

    The workflow's login step writes this file; a signer that demanded a token
    instead would fail on any runner that was already logged in.
    """
    configured = os.environ.get("DOCKER_CONFIG")
    root = Path(configured) if configured else Path.home() / ".docker"
    config = root / "config.json"
    try:
        document = json.loads(read_file_text(config))
    except (OSError, ValueError):
        document = {}
    settings = document if isinstance(document, dict) else {}
    if settings.get("credsStore"):
        return True
    for key in _CREDENTIAL_KEYS:
        entries = settings.get(key)
        if isinstance(entries, dict) and any(name in entries for name in _named_hosts(host)):
            return True
    print(f"no docker config for {host} in {config}: run the login step first", file=sys.stderr)
    return False


def _platform_digests(raw_index: str) -> tuple[str, ...]:
    """The platform manifest digests inside one multi-arch index, in document order.

    A single-arch tag is a manifest, not an index: it lists no ``manifests`` and
    this returns nothing, which is why the index digest is signed separately.
    """
    document = json.loads(raw_index)
    if not isinstance(document, dict):
        raise ValueError("an image index must be a JSON object")
    entries = document.get("manifests", [])
    if not isinstance(entries, list):
        raise TypeError("manifests must be a list")
    named: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict) or "digest" not in entry:
            raise ValueError("every index entry must name a digest")
        named.append(str(entry["digest"]))
    return tuple(named)


def _index_digest(reference: str) -> str:
    """The digest the tag resolves to, read from the registry rather than guessed."""
    result = _run(
        ["docker", "buildx", "imagetools", "inspect", "--format", "{{.Manifest.Digest}}", reference]
    )
    if result.returncode != 0:
        print(f"cannot resolve {reference}: {result.stderr}", file=sys.stderr)
        sys.exit(3)
    return result.stdout.strip()


def _raw_index(reference: str) -> str:
    """The index document, so the platform digests are read from the registry too."""
    result = _run(["docker", "buildx", "imagetools", "inspect", "--raw", reference])
    if result.returncode != 0:
        print(f"cannot read the index of {reference}: {result.stderr}", file=sys.stderr)
        sys.exit(3)
    return result.stdout


def _cosign_command(reference: str, digest: str) -> list[str]:
    """One keyless sign; the registry login in this job supplies the credential.

    No token goes on argv, where any process on the machine can read it.
    """
    return ["cosign", "sign", "--yes", f"{reference}@{digest}"]


def _repository() -> str:
    """The repository slug the run belongs to, read from its own identity."""
    return os.environ.get("GITHUB_REPOSITORY", "adambarber/crawlutron")


def _repository_owner() -> str:
    """The owner whose registry namespaces this release published under."""
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "")
    return owner or _repository().split("/", 1)[0]


def _published_references(version: str) -> tuple[str, ...] | None:
    """Every reference this release published, refusing a roster that cannot cover them."""
    references = published_refs(version, _repository_owner(), registries=registry_targets)
    if not references:
        print("refusing to sign: the registry roster names no published reference", file=sys.stderr)
        return None
    announced_raw = os.environ.get("PUBLISHED_REFS", "").strip()
    if not announced_raw:
        return references
    try:
        parsed = json.loads(announced_raw)
    except ValueError:
        parsed = None
    if not isinstance(parsed, list):
        print("refusing to sign: PUBLISHED_REFS is not a JSON list of references", file=sys.stderr)
        return None
    announced = tuple(str(item) for item in parsed)
    unsigned = missing_published_refs(announced, references)
    if unsigned:
        print(
            f"refusing to sign: published references with no signer registry target: {', '.join(unsigned)}",
            file=sys.stderr,
        )
        return None
    extra = missing_published_refs(references, announced)
    if extra:
        print(
            "refusing to sign: signer registry targets name references this release did not publish: "
            f"{', '.join(extra)}",
            file=sys.stderr,
        )
        return None
    return announced


def _references() -> tuple[str, ...] | None:
    """Resolve the references: a backfill-only override, a version, or a root tag.

    The ``IMAGE`` override exists for ``release-backfill.yml``'s operator input and
    is never set by ``release.yml``, whose published refs come from ``published_refs()``.
    """
    override = os.environ.get("IMAGE", "").strip()
    if override:
        return (override,)
    version_value = os.environ.get("VERSION", "").strip()
    if version_value:
        return _published_references(version_value)
    version = image_version(_require_env("TAG"))
    if version is None:
        print("this release tag publishes no image; nothing to sign")
        return ()
    return _published_references(version)


def digests(reference: str) -> tuple[str, ...]:
    """Every digest to sign for one tag: the index first, then its platforms."""
    return tuple(dict.fromkeys((_index_digest(reference), *_platform_digests(_raw_index(reference)))))


def main() -> int:
    references = _references()
    if references is None:
        return 3
    if not references:
        return 0
    for host in dict.fromkeys(reference.split("/", 1)[0] for reference in references):
        if not _require_registry_config(host):
            return 3
    signed_digests = 0
    completed: list[str] = []
    for reference in references:
        try:
            targets = digests(reference)
        except (ValueError, TypeError) as error:
            print(f"cannot read the digest list of {reference}: {error}", file=sys.stderr)
            return 3
        for digest in targets:
            if not digest.startswith(_DIGEST_PREFIX):
                print(f"refusing to sign {digest!r}: not a {_DIGEST_PREFIX} digest", file=sys.stderr)
                return 3
            result = _run(_cosign_command(reference, digest))
            if result.returncode != 0:
                print(f"cosign sign failed for {digest}: {result.stderr}", file=sys.stderr)
                return 4
            print(f"signed {reference}@{digest}")
            signed_digests += 1
        completed.append(reference)
    if len(completed) != len(references):
        print(
            f"refusing to report success: signed {len(completed)} of {len(references)} "
            "published reference(s)",
            file=sys.stderr,
        )
        return 3
    print(
        f"keyless signatures pushed: signed {len(completed)} of {len(references)} published "
        f"reference(s), {signed_digests} digest(s)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
