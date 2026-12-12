"""Keyless-sign every digest of a published image: the index and each platform.

A signature on the index does not travel with the platform manifests a runtime
pulls by digest, so this signs what the registry actually holds.
"""

from __future__ import annotations

import json
import os
import sys

from scripts.release._common import _require_env, _run

#: Only a root release publishes an image; every component tag shares its commit.
_ROOT_TAG_PREFIX = "crawlutron-v"

_DIGEST_PREFIX = "sha256:"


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
    return tuple(str(entry["digest"]) for entry in entries if isinstance(entry, dict) and "digest" in entry)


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
    """One keyless sign, authenticated to the registry when a token is in scope.

    The keyless identity is the run's OIDC token; registry credentials only
    authorize the signature push, so cosign reads them rather than a login.
    """
    command = ["cosign", "sign", "--yes"]
    username, password = os.environ.get("GHCR_USERNAME", ""), os.environ.get("GHCR_TOKEN", "")
    if username and password:
        command += ["--registry-username", username, "--registry-password", password]
    return [*command, f"{reference}@{digest}"]


def digests(reference: str) -> tuple[str, ...]:
    """Every digest to sign for one tag: the index first, then its platforms."""
    return tuple(dict.fromkeys((_index_digest(reference), *_platform_digests(_raw_index(reference)))))


def main() -> int:
    reference = os.environ.get("IMAGE", "") or image_reference(
        _require_env("TAG"), os.environ.get("GITHUB_REPOSITORY", "adambarber/crawlutron")
    )
    if reference is None:
        print("this release tag publishes no image; nothing to sign")
        return 0
    targets = digests(reference)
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
