"""Keyless-sign every digest of a published image: the index and each platform.

A signature on the index does not travel with the platform manifests a runtime
pulls by digest, so this signs what the registry actually holds.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from scripts.release._common import _require_env, _run
from scripts.walk_primitives import read_file_text

#: Only a root release publishes an image; every component tag shares its commit.
_ROOT_TAG_PREFIX = "crawlutron-v"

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


def image_reference(tag: str, repository: str) -> str | None:
    """The image one release tag published, or None when the tag published none."""
    if not tag.startswith(_ROOT_TAG_PREFIX):
        return None
    version = tag[len(_ROOT_TAG_PREFIX) :].lower().replace("+", "-")
    return f"ghcr.io/{repository}:{version}"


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


def digests(reference: str) -> tuple[str, ...]:
    """Every digest to sign for one tag: the index first, then its platforms."""
    return tuple(dict.fromkeys((_index_digest(reference), *_platform_digests(_raw_index(reference)))))


def main() -> int:
    repository = _repository()
    reference = os.environ.get("IMAGE", "") or image_reference(_require_env("TAG"), repository)
    if reference is None:
        print("this release tag publishes no image; nothing to sign")
        return 0
    host = reference.split("/", 1)[0]
    if not _require_registry_config(host):
        return 3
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
    print(f"keyless signatures pushed for {len(targets)} digest(s) of {reference}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
