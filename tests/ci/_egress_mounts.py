"""Bind-mount directories for the egress test stack: scratch-hosted and container-writable."""

from __future__ import annotations

import posixpath
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from os import scandir
from os.path import samefile
from pathlib import Path

from tests.chokepoint_paths import REPO_ROOT


@dataclass(frozen=True)
class ContainerTarget:
    """A container mount target with its canonical POSIX spelling and original raw text."""

    canonical: str
    raw: str = field(compare=False)

    @classmethod
    def parse(cls, raw: str) -> ContainerTarget:
        """Normalize the mount path with posixpath.normpath and collapse a leading double slash."""
        normalized = posixpath.normpath(raw)
        if normalized.startswith("//"):
            normalized = "/" + normalized.lstrip("/")
        return cls(normalized, raw)


@dataclass(frozen=True)
class ScratchBindMount:
    """One app bind mount relocated into scratch by compose interpolation env vars."""

    name: str
    compose_dir_env: str
    default_relative: str
    container_target: ContainerTarget


_CACHE_MOUNT = ScratchBindMount("cache", "COMPOSE_CACHE_DIR", "./cache", ContainerTarget.parse("/app/cache"))
_LOGS_MOUNT = ScratchBindMount("logs", "COMPOSE_LOGS_DIR", "./logs", ContainerTarget.parse("/app/logs"))
#: The app bind mounts relocated off the checkout for the egress test stack.
SCRATCH_BIND_MOUNTS: tuple[ScratchBindMount, ...] = (_CACHE_MOUNT, _LOGS_MOUNT)

#: The host directories docker-compose.yml bind-mounts over the image's own.
BIND_MOUNTS = tuple(mount.name for mount in SCRATCH_BIND_MOUNTS)

#: Compose interpolation variables that relocate the bind mounts off the checkout.
COMPOSE_CACHE_DIR_ENV = _CACHE_MOUNT.compose_dir_env
COMPOSE_LOGS_DIR_ENV = _LOGS_MOUNT.compose_dir_env

#: Modes and entry budget for repairing bind-mount trees before container start.
BIND_MOUNT_DIR_MODE = 0o777
BIND_MOUNT_FILE_MODE = 0o666
#: 5x ContentCache's 10,000-entry default (test-support cap; production cap gate scans src only).
BIND_MOUNT_ENTRY_LIMIT = 50_000


def bind_mount_env(root: Path) -> dict[str, str]:
    """Compose interpolation env placing the app's cache/log bind mounts under root."""
    return {mount.compose_dir_env: str(root / mount.name) for mount in SCRATCH_BIND_MOUNTS}


def _checkout_contains(root: Path) -> bool:
    """Whether root resolves to the checkout, using nearest existing ancestor same-file identity."""
    try:
        candidate = root.expanduser().resolve(strict=False)
        while not candidate.exists():
            candidate = candidate.parent
        while True:
            if samefile(candidate, REPO_ROOT):
                return True
            parent = candidate.parent
            if parent == candidate:
                return False
            candidate = parent
    except OSError:
        return True


def refuse_checkout_mount_root(root: Path) -> None:
    """Refuse bind mounts under the checkout: test runs must never write repo cache/logs."""
    if _checkout_contains(root):
        raise ValueError(f"egress bind mounts must live outside the checkout: {root}")


def stack_mount_env(root: Path, base: Mapping[str, str]) -> dict[str, str]:
    """Prepare scratch bind mounts and return compose env with an auto-allocated ingress port."""
    prepare_bind_mounts(root)
    return {**base, "COMPOSE_HOST_PORT": "", **bind_mount_env(root)}


def _repair_bind_mount_entries(mount: Path) -> None:
    """Repair entry modes; skip symlinks and bound total entries (scandir streams)."""
    pending = [mount]
    seen = 0
    while pending:
        directory = pending.pop()
        try:
            with scandir(directory) as entries:
                for entry in entries:
                    seen += 1
                    if seen > BIND_MOUNT_ENTRY_LIMIT:
                        raise RuntimeError(f"bind mount {mount} exceeds {BIND_MOUNT_ENTRY_LIMIT} entries")
                    if entry.is_symlink():
                        continue
                    entry_path = Path(entry.path)
                    if entry.is_dir(follow_symlinks=False):
                        entry_path.chmod(BIND_MOUNT_DIR_MODE)
                        pending.append(entry_path)
                    elif entry.is_file(follow_symlinks=False):
                        entry_path.chmod(BIND_MOUNT_FILE_MODE)
        except OSError as error:
            raise RuntimeError(
                f"bind mount {mount} cannot read {directory}: {type(error).__name__}"
            ) from error


def prepare_bind_mounts(root: Path) -> None:
    """Create and repair bind-mount trees: files 0666, dirs 0777.
    Symlink entries and symlink mount paths are skipped by contract.
    """
    refuse_checkout_mount_root(root)
    for name in BIND_MOUNTS:
        mount = root / name
        try:
            info = mount.stat(follow_symlinks=False)
        except FileNotFoundError:
            mount.mkdir(parents=True, exist_ok=True)
            info = mount.stat(follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode):
            continue
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError(f"bind mount path {mount} is not a directory")
        mount.chmod(BIND_MOUNT_DIR_MODE)
        _repair_bind_mount_entries(mount)


class ComposeVolumeSyntax(StrEnum):
    """The compose volume grammar an entry was written in."""

    SHORT = "short"
    LONG = "long"


class ComposeMountType(StrEnum):
    """The mount type a long-syntax compose volume declares."""

    BIND = "bind"
    VOLUME = "volume"
    TMPFS = "tmpfs"
    CLUSTER = "cluster"
    NPIPE = "npipe"
    IMAGE = "image"


class ComposeVolumeOption(StrEnum):
    """The closed vocabulary of short-syntax compose volume options."""

    RO = "ro"
    RW = "rw"
    SELINUX_SHARED = "z"
    SELINUX_PRIVATE = "Z"
    NOCOPY = "nocopy"
    CACHED = "cached"
    DELEGATED = "delegated"
    CONSISTENT = "consistent"
    RPRIVATE = "rprivate"
    PRIVATE = "private"
    RSHARED = "rshared"
    SHARED = "shared"
    RSLAVE = "rslave"
    SLAVE = "slave"


@dataclass(frozen=True)
class ShortVolumeBinding:
    """A parsed short-syntax compose volume binding."""

    source: str | None
    target: ContainerTarget
    options: tuple[ComposeVolumeOption, ...]
    read_only: bool


@dataclass(frozen=True)
class LongVolumeBinding:
    """A parsed long-syntax compose volume binding."""

    mount_type: ComposeMountType
    source: str | None
    target: ContainerTarget
    read_only: bool


type ComposeVolumeBinding = ShortVolumeBinding | LongVolumeBinding


class ComposeVolumeError(ValueError):
    """A compose volume entry that is not valid short or long syntax."""


class ComposeDollarKind(StrEnum):
    """How compose treats a dollar sign by the character that follows it."""

    LITERAL = "literal"
    ESCAPED = "escaped"
    BRACED = "braced"
    NAMED = "named"


def _compose_dollar_kind(following: str) -> ComposeDollarKind:
    """Classify one dollar sign from its following character (or empty at the end)."""
    if following == "$":
        return ComposeDollarKind.ESCAPED
    if following == "{":
        return ComposeDollarKind.BRACED
    if following == "_" or "A" <= following <= "Z" or "a" <= following <= "z":
        return ComposeDollarKind.NAMED
    return ComposeDollarKind.LITERAL


def _require_literal_target(target: str) -> None:
    index = 0
    while index < len(target):
        if target.startswith("$${", index):
            raise ComposeVolumeError(
                f"compose volume target {target!r} contains an escaped interpolation brace"
            )
        if target[index] == "$":
            kind = _compose_dollar_kind(target[index + 1] if index + 1 < len(target) else "")
            if kind is ComposeDollarKind.BRACED or kind is ComposeDollarKind.NAMED:
                raise ComposeVolumeError(f"compose volume target {target!r} must be a literal container path")
            index += 2 if kind is ComposeDollarKind.ESCAPED else 1
        else:
            index += 1


def _consume_dollar_char(spec: str, index: int, current: list[str], depth: int) -> tuple[int, int, str]:
    """Consume one dollar character and return its lookahead, depth and buffer state."""
    following = spec[index] if index < len(spec) else ""
    kind = _compose_dollar_kind(following)
    if kind is ComposeDollarKind.ESCAPED or kind is ComposeDollarKind.BRACED:
        current.append(following)
        return index + 1, depth + (1 if kind is ComposeDollarKind.BRACED else 0), ""
    if following:
        return index + 1, depth, following
    return index, depth, ""


def _split_interpolation_char(
    spec: str,
    ch: str,
    index: int,
    current: list[str],
    depth: int,
    operator_allowed: list[bool],
    colon_fault: list[bool],
) -> tuple[int, int, str]:
    """Apply one character inside a braced interpolation and return updated scan state."""
    if ch == ":":
        if operator_allowed and operator_allowed[-1] and index < len(spec):
            operator = spec[index]
            if operator in "-+?":
                operator_allowed[-1] = False
                current.extend((ch, operator))
                return index + 1, depth, ""
            colon_fault[-1] = True
            current.append(ch)
            return index + 1, depth, operator
        colon_fault[-1] = True
        current.append(ch)
        return index, depth, ""
    if ch == "{":
        depth += 1
        operator_allowed.append(False)
        colon_fault.append(False)
    elif ch == "}":
        depth -= 1
        operator_allowed.pop()
        if colon_fault.pop():
            raise ComposeVolumeError(f"compose volume entry {spec!r} has a colon inside interpolation")
    current.append(ch)
    return index, depth, ""


def _split_short_fields(spec: str) -> list[str]:
    fields: list[str] = []
    current: list[str] = []
    separators = depth = index = 0
    buffered = ""
    operator_allowed: list[bool] = []
    colon_fault: list[bool] = []
    while index < len(spec) or buffered:
        if buffered:
            ch, buffered = buffered, ""
        else:
            ch, index = spec[index], index + 1
        if ch == "$":
            current.append(ch)
            previous_depth = depth
            index, depth, buffered = _consume_dollar_char(spec, index, current, depth)
            if depth > previous_depth:
                operator_allowed.append(True)
                colon_fault.append(False)
            continue
        if depth > 0:
            index, depth, buffered = _split_interpolation_char(
                spec, ch, index, current, depth, operator_allowed, colon_fault
            )
            continue
        if ch == ":":
            if (
                not fields
                and len(current) == 1
                and current[0].isascii()
                and current[0].isalpha()
                and index < len(spec)
            ):
                next_ch = spec[index]
                index += 1
                if next_ch in "/\\":
                    current.extend((ch, next_ch))
                    continue
                buffered = next_ch
            if separators == 2:
                raise ComposeVolumeError(f"compose volume entry {spec!r} has too many colons")
            if not current:
                raise ComposeVolumeError(f"compose volume entry {spec!r} has an empty section")
            fields.append("".join(current))
            current, separators = [], separators + 1
            continue
        current.append(ch)
    if depth:
        raise ComposeVolumeError(f"compose volume entry {spec!r} has an unterminated interpolation")
    if not current:
        if fields:
            raise ComposeVolumeError(f"compose volume entry {spec!r} has a trailing empty section")
        raise ComposeVolumeError(f"compose volume entry {spec!r} has an empty section")
    fields.append("".join(current))
    return fields


def _parse_short_options(spec: str, text: str) -> tuple[tuple[ComposeVolumeOption, ...], bool]:
    options: list[ComposeVolumeOption] = []
    read_only = False
    parts = text.split(",")
    for position, option in enumerate(parts):
        if not option:
            kind = "a trailing empty option" if position == len(parts) - 1 else "an empty option"
            raise ComposeVolumeError(f"compose volume entry {spec!r} has {kind}")
        try:
            parsed = ComposeVolumeOption(option)
        except ValueError:
            raise ComposeVolumeError(f"compose volume entry {spec!r} has unknown option {option!r}") from None
        options.append(parsed)
        if parsed is ComposeVolumeOption.RO:
            read_only = True
        elif parsed is ComposeVolumeOption.RW:
            read_only = False
    return tuple(options), read_only


def _parse_short_volume(spec: str) -> ShortVolumeBinding:
    fields = _split_short_fields(spec)
    source = fields[0] if len(fields) > 1 else None
    target = fields[1] if len(fields) > 1 else fields[0]
    options: tuple[ComposeVolumeOption, ...] = ()
    read_only = False
    if len(fields) == 3:
        options, read_only = _parse_short_options(spec, fields[2])
    _require_literal_target(target)
    return ShortVolumeBinding(source, ContainerTarget.parse(target), options, read_only)


def _parse_long_read_only(entry: Mapping[str, object]) -> bool:
    if "read_only" not in entry:
        return False
    raw = entry["read_only"]
    if isinstance(raw, bool):
        return raw
    folded = raw.casefold() if isinstance(raw, str) else ""
    if folded in {"true", "yes", "on"}:
        return True
    if folded in {"false", "no", "off"}:
        return False
    raise ComposeVolumeError(
        "compose volume long syntax read_only must be a boolean or one of "
        f"true/yes/on/false/no/off, got {raw!r}"
    )


def _parse_long_volume(entry: Mapping[str, object]) -> LongVolumeBinding:
    raw_type = entry.get("type")
    if not isinstance(raw_type, str):
        raise ComposeVolumeError("compose volume long syntax requires type as a string")
    try:
        mount_type = ComposeMountType(raw_type)
    except ValueError:
        raise ComposeVolumeError(f"compose volume long syntax has unknown type {raw_type!r}") from None
    raw_target = entry.get("target")
    if not isinstance(raw_target, str):
        raise ComposeVolumeError("compose volume long syntax requires target as a string")
    if not raw_target:
        raise ComposeVolumeError("compose volume long syntax target must not be empty")
    _require_literal_target(raw_target)
    source: str | None = None
    if "source" in entry:
        raw_source = entry["source"]
        if not isinstance(raw_source, str):
            raise ComposeVolumeError(
                f"compose volume long syntax source must be a string, got {type(raw_source).__name__}"
            )
        if not raw_source:
            raise ComposeVolumeError("compose volume long syntax source must not be empty")
        source = raw_source
    if mount_type is ComposeMountType.BIND and source is None:
        raise ComposeVolumeError("compose volume long syntax bind mount requires a source")
    return LongVolumeBinding(
        mount_type, source, ContainerTarget.parse(raw_target), _parse_long_read_only(entry)
    )


def parse_compose_volume(entry: object) -> ComposeVolumeBinding:
    """Parse one compose volume entry in short or long syntax before interpolation.

    Stricter than Compose on options and interpolation colons; bare single-letter colon
    forms parse as source:target where Compose reads an anonymous drive-relative target.
    """
    if isinstance(entry, str):
        return _parse_short_volume(entry)
    if isinstance(entry, Mapping):
        return _parse_long_volume(entry)
    raise ComposeVolumeError(f"compose volume entry must be a string or mapping, got {type(entry).__name__}")


def scratch_mount_targets(documents: Mapping[str, object]) -> frozenset[ContainerTarget]:
    """Validate managed bind mounts and return the canonical targets declared."""
    expected_sources = {
        mount.container_target: f"${{{mount.compose_dir_env}:-{mount.default_relative}}}"
        for mount in SCRATCH_BIND_MOUNTS
    }
    found: set[ContainerTarget] = set()
    for file_name, document in documents.items():
        if not isinstance(document, Mapping):
            raise AssertionError(f"{file_name}: compose document must be a mapping")
        raw_services = document.get("services")
        if raw_services is None:
            raw_services = {}
        if not isinstance(raw_services, Mapping):
            raise AssertionError(f"{file_name}: compose services must be a mapping")
        for service, definition in raw_services.items():
            if not isinstance(definition, Mapping):
                raise AssertionError(f"{file_name}: service {service!r} must be a mapping")
            raw_volumes = definition.get("volumes")
            if raw_volumes is None:
                continue
            if not isinstance(raw_volumes, list):
                raise AssertionError(f"{file_name}: service {service!r} volumes must be a list")
            for index, entry in enumerate(raw_volumes):
                where = f"{file_name}: service {service!r} volumes[{index}]"
                try:
                    binding = parse_compose_volume(entry)
                except ComposeVolumeError as error:
                    raise ComposeVolumeError(f"{where}: {error}") from error
                expected_source = expected_sources.get(binding.target)
                if expected_source is None:
                    continue
                if isinstance(binding, LongVolumeBinding) and binding.mount_type is not ComposeMountType.BIND:
                    raise AssertionError(
                        f"{where}: {binding.target.canonical} long syntax must be type bind, "
                        f"got {binding.mount_type.value}"
                    )
                if binding.source != expected_source:
                    raise AssertionError(
                        f"{where}: {binding.target.raw} binds {binding.source!r}, not {expected_source!r}"
                    )
                found.add(binding.target)
    missing = sorted(target.canonical for target in set(expected_sources) - found)
    if missing:
        raise AssertionError(f"compose files missing scratch bind mounts for {', '.join(missing)}")
    return frozenset(found)
