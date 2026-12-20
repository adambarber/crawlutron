"""Governance for the BuildKit pin recorded in the one version registry."""

from __future__ import annotations

import tomllib
from collections.abc import Callable, Collection
from pathlib import Path

DEPENDENCY = "moby/buildkit"
TABLE = "buildkit"
FIELDS = ("version", "tag_object", "commit", "tree")
ALLOWED_TABLES = frozenset(("actions", "pairs", "buildkit", "outdated_waivers"))
_HEX_DIGITS = frozenset("0123456789abcdef")

BuildKitPin = tuple[str, str, str, str]


def pin_version(pin: BuildKitPin) -> str:
    """The declared vX.Y.Z version of one BuildKit pin."""
    return pin[0]


def pin_tag_object(pin: BuildKitPin) -> str:
    """The annotated tag object SHA of one BuildKit pin."""
    return pin[1]


def pin_commit(pin: BuildKitPin) -> str:
    """The peeled commit SHA of one BuildKit pin."""
    return pin[2]


def pin_tree(pin: BuildKitPin) -> str:
    """The peeled tree SHA of one BuildKit pin."""
    return pin[3]


def _is_sha(value: str) -> bool:
    """True for exactly 40 lowercase hexadecimal characters."""
    return len(value) == 40 and all(character in _HEX_DIGITS for character in value)


def _is_version(value: str) -> bool:
    """True for a stable vX.Y.Z version with no prerelease suffix."""
    if not value.startswith("v"):
        return False
    parts = value[1:].split(".")
    if len(parts) != 3:
        return False
    return all(part and all("0" <= character <= "9" for character in part) for part in parts)


def _root_errors(data: object, label: str) -> list[str]:
    """Top-level schema: the registry is a table with only the allowed tables."""
    if not isinstance(data, dict):
        return [f"{label}: registry root must be a table"]
    errors: list[str] = []
    for key in sorted(data, key=str):
        if key not in ALLOWED_TABLES:
            errors.append(f"{label}: unexpected top-level table [{key}]")
    return errors


def _value_errors(field: str, value: str, label: str) -> list[str]:
    """Per-field format checks: vX.Y.Z version and 40-hex SHA values."""
    if field == "version":
        if _is_version(value):
            return []
        return [f"{label}: [{TABLE}] version {value!r} must be vX.Y.Z without prerelease"]
    if _is_sha(value):
        return []
    return [f"{label}: [{TABLE}] {field} {value!r} must be a 40-hex commit SHA"]


def _field_errors(table: dict[str, object], label: str) -> tuple[list[str], BuildKitPin | None]:
    """Field presence, extra-field, type and value checks for the BuildKit table."""
    errors: list[str] = []
    for field in sorted(key for key in table if key not in FIELDS):
        errors.append(f"{label}: [{TABLE}] has unknown field {field}")
    for field in FIELDS:
        if field not in table:
            errors.append(f"{label}: [{TABLE}] missing field {field}")
    strings: dict[str, str] = {}
    for field in FIELDS:
        if field not in table:
            continue
        value = table[field]
        if not isinstance(value, str):
            errors.append(f"{label}: [{TABLE}] field {field} must be a string")
            continue
        strings[field] = value
        errors.extend(_value_errors(field, value, label))
    if errors:
        return errors, None
    return [], (
        strings["version"],
        strings["tag_object"],
        strings["commit"],
        strings["tree"],
    )


def _extract_pin(data: object, label: str) -> tuple[BuildKitPin | None, list[str]]:
    """Validate the registry schema and return its BuildKit pin when sound."""
    errors = _root_errors(data, label)
    if not isinstance(data, dict):
        return None, errors
    raw = data.get(TABLE)
    if raw is None:
        errors.append(f"{label}: missing [{TABLE}] table")
        return None, errors
    if not isinstance(raw, dict):
        errors.append(f"{label}: [{TABLE}] must be a table")
        return None, errors
    field_errors, pin = _field_errors(raw, label)
    errors.extend(field_errors)
    return pin, errors


def registry_errors(data: object, *, label: str = "versions.toml") -> list[str]:
    """Exact schema errors for the registry and its [buildkit] table."""
    return _extract_pin(data, label)[1]


def load_pin(path: Path) -> BuildKitPin:
    """Validate the registry at path and return its BuildKit pin."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    pin, errors = _extract_pin(data, path.name)
    if pin is None:
        raise ValueError(errors[0])
    return pin


def upstream_errors(
    pin: BuildKitPin,
    resolve: Callable[[str, str], tuple[str, str, str] | None],
    *,
    label: str = "versions.toml",
) -> list[str]:
    """Compare the pin to the resolver's annotated tag, commit and tree."""
    version = pin_version(pin)
    resolved = resolve(DEPENDENCY, version.removeprefix("v"))
    if resolved is None:
        return [f"{label}: {DEPENDENCY} {version}: cannot resolve annotated tag upstream"]
    tag_object, commit, tree = resolved
    errors: list[str] = []
    if tag_object != pin_tag_object(pin):
        errors.append(
            f"{label}: {DEPENDENCY} {version} tag_object upstream {tag_object}, "
            f"registry says {pin_tag_object(pin)}"
        )
    if commit != pin_commit(pin):
        errors.append(
            f"{label}: {DEPENDENCY} {version} commit upstream {commit}, registry says {pin_commit(pin)}"
        )
    if tree != pin_tree(pin):
        errors.append(f"{label}: {DEPENDENCY} {version} tree upstream {tree}, registry says {pin_tree(pin)}")
    return errors


def _parse_numeric_version(value: str) -> tuple[int, ...] | None:
    """Finite numeric dotted version parsing with a bounded digit count."""
    text = value[1:] if value.startswith("v") else value
    if len(text) > 64:
        return None
    parts = text.split(".")
    for part in parts:
        if not part or not part.isascii() or not part.isdigit():
            return None
    return tuple(int(part) for part in parts)


def outdated_errors(
    data: object,
    latest_of: Callable[[str], str | None],
    *,
    waived: Collection[str],
    line: int,
    label: str = "versions.toml",
) -> list[str]:
    """Schema first, waiver suppresses freshness only, then latest stale check."""
    pin, errors = _extract_pin(data, label)
    if pin is None:
        return errors
    if DEPENDENCY in waived:
        return []
    version = pin_version(pin)
    latest = latest_of(DEPENDENCY)
    where = f"{label}:{line}: {DEPENDENCY}"
    if latest is None:
        return [f"{where} cannot determine latest stable version"]
    current = _parse_numeric_version(version)
    newest = _parse_numeric_version(latest)
    if current is None or newest is None:
        return [f"{where} has unparseable version pair {version!r}/{latest!r}"]
    if newest > current:
        return [f"{where} is outdated: registry {version}, latest {latest}"]
    return []
