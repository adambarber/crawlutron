"""Docker image/tag ref validation for ``crawlutron up`` (private helper)."""

from __future__ import annotations

from crawlutron.safety.safe_regex import compile_bounded, match_bounded

_IMAGE_COMPONENT_RE = compile_bounded(r"[a-z0-9]+(?:[._-][a-z0-9]+)*")
_REGISTRY_LABEL_RE = compile_bounded(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_PORT_RE = compile_bounded(r"[0-9]{1,5}")
_TAG_RE = compile_bounded(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")


def _unsafe_ref_reason(flag: str, value: str) -> str | None:
    """Reject empty, option-shaped, control, DEL, C1 and whitespace refs."""
    if not value:
        return f"{flag} is empty"
    if value.startswith("-"):
        return f"{flag} is option-shaped (leading '-')"
    if any(ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F or ch.isspace() for ch in value):
        return f"{flag} contains control or whitespace characters"
    return None


def _valid_registry_host(host: str) -> bool:
    """Whether host is a dot-separated registry hostname (no empty labels)."""
    if not host:
        return False
    return all(match_bounded(_REGISTRY_LABEL_RE, label, op="fullmatch") for label in host.split("."))


def _valid_registry(component: str) -> bool:
    """Whether a leading component is a registry host with an optional ASCII port."""
    host, sep, port = component.partition(":")
    if not _valid_registry_host(host):
        return False
    if sep and (not match_bounded(_PORT_RE, port, op="fullmatch") or not 1 <= int(port) <= 65535):
        return False
    return bool(sep or "." in host or host == "localhost")


def _invalid_image_reason(value: str) -> str | None:
    """The refusal reason for an unsafe --image value, or None when Docker-safe."""
    unsafe = _unsafe_ref_reason("--image", value)
    if unsafe is not None:
        return unsafe
    parts = value.split("/")
    if any(not part for part in parts):
        return "--image has an empty path component"
    first = parts[0]
    start = 0
    if "." in first or ":" in first or first == "localhost":
        if len(parts) < 2 or not _valid_registry(first):
            return "--image registry must be host[:port]/name"
        start = 1
    if not all(match_bounded(_IMAGE_COMPONENT_RE, part, op="fullmatch") for part in parts[start:]):
        return "--image name has characters outside lowercase Docker-safe names"
    return None


def _invalid_tag_reason(value: str) -> str | None:
    """The refusal reason for an unsafe --tag value, or None when Docker-safe."""
    unsafe = _unsafe_ref_reason("--tag", value)
    if unsafe is not None:
        return unsafe
    if not match_bounded(_TAG_RE, value, op="fullmatch"):
        return "--tag does not match Docker tag grammar"
    return None


def docker_ref_refusal(image: str, tag: str | None) -> str | None:
    """The usage refusal for docker-mode refs, or None when both are accepted."""
    if tag is None:
        return "crawlutron up: --tag is required in docker mode\n"
    if tag == "latest":
        return "refusing to auto-deploy 'latest'; pass an explicit --tag\n"
    image_reason = _invalid_image_reason(image)
    if image_reason is not None:
        return (
            f"crawlutron up: {image_reason}; accepted --image shape is [registry[:port]/]name "
            "with lowercase Docker-safe characters, e.g. ghcr.io/adambarber/crawlutron --tag 1.2.3\n"
        )
    tag_reason = _invalid_tag_reason(tag)
    if tag_reason is not None:
        return (
            f"crawlutron up: {tag_reason}; accepted --tag shape is "
            "[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}, e.g. --tag 1.2.3\n"
        )
    return None
