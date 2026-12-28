"""Manifest-list helpers: which architectures a published index must serve.

The served platform set is read from the registry's own manifest document and
every gap is named, so a build that silently lost an architecture is caught.

The per-platform publish identity is the manifest config+layer digest chain: the
served registry manifest for a pushed platform ref must name the same config and
layers as the local image that was built and pushed.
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


def _manifest_digest_chain(document: Document) -> tuple[str, tuple[str, ...]]:
    """The (config digest, layer digests) chain a single-platform manifest names.

    Refuses an index/list or a malformed manifest so a non-comparable document
    never passes as identity. A registry ref that serves an index is not a
    per-platform image ref.
    """
    if "manifests" in document:
        raise ValueError("manifest is an index or manifest list, not a single-platform image manifest")
    config = document.get("config")
    if not isinstance(config, Mapping):
        raise ValueError("manifest config is missing or not an object")
    config_digest = config.get("digest")
    if not isinstance(config_digest, str) or not config_digest:
        raise ValueError("manifest config digest is missing or not a string")
    layers = document.get("layers")
    if not isinstance(layers, list):
        raise ValueError("manifest layers are missing or not a list")
    layer_digests: list[str] = []
    for index, layer in enumerate(layers):
        if not isinstance(layer, Mapping):
            raise ValueError(f"manifest layer {index} is not an object")
        digest = layer.get("digest")
        if not isinstance(digest, str) or not digest:
            raise ValueError(f"manifest layer {index} digest is missing or not a string")
        layer_digests.append(digest)
    return config_digest, tuple(layer_digests)


def _format_digest_chain(chain: tuple[str, tuple[str, ...]]) -> str:
    """A stable, human-readable rendering of one config+layer digest chain."""
    config_digest, layer_digests = chain
    layers = ", ".join(layer_digests) if layer_digests else "<none>"
    return f"config={config_digest} layers=[{layers}]"
