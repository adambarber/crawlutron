"""Manifest-list helpers: which architectures a published index must serve.

The served platform set is read from the registry's own manifest document and
every gap is named, so a build that silently lost an architecture is caught.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

#: A parsed image-manifest document, either an index or a single-image manifest.
type Document = Mapping[str, object]

_SEPARATOR = "/"
_UNKNOWN = "unknown"


def _manifest_platforms(document: Document) -> frozenset[str]:
    """The os/arch pairs an index serves; attestation manifests are not platforms."""
    manifests = document.get("manifests")
    if not isinstance(manifests, list):
        return frozenset()
    found: set[str] = set()
    for entry in manifests:
        if not isinstance(entry, Mapping):
            continue
        platform = entry.get("platform")
        if not isinstance(platform, Mapping):
            continue
        os_name, arch = platform.get("os"), platform.get("architecture")
        if not isinstance(os_name, str) or not isinstance(arch, str):
            continue
        if _UNKNOWN in (os_name, arch):
            continue
        found.add(f"{os_name}{_SEPARATOR}{arch}")
    return frozenset(found)


def _platform_gap(served: frozenset[str], expected: Sequence[str]) -> str:
    """The diagnostic naming what an index is missing and what it must not carry."""
    wanted = frozenset(expected)
    parts: list[str] = []
    if missing := sorted(wanted - served):
        parts.append(f"is missing {', '.join(missing)}")
    if extra := sorted(served - wanted):
        parts.append(f"carries undeclared {', '.join(extra)}")
    return "; ".join(parts)


def _arch_reference(reference: str, platform: str) -> str:
    """The per-platform staging reference inside the tag's own repository.

    Requires a tagged reference: an untagged one splits at its port and renames the repository.
    """
    repository, separator, tag = reference.rpartition(":")
    arch = platform.rsplit(_SEPARATOR, 1)[-1]
    return f"{repository}{separator}{tag}-{arch}"


def _manifest_sources(reference: str, platforms: Sequence[str]) -> tuple[str, ...]:
    """The staging refs an index for `reference` assembles, all in its own registry."""
    return tuple(_arch_reference(reference, platform) for platform in platforms)
