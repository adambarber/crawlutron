"""Load the TOML policy file into the settings env mapping, refusing with named reasons.

The file is a front-end to ``CrawlerSettings.from_mapping``: every accepted key maps to a
``CRAWLUTRON_<FIELD>`` name, and the file validates its own schema_version.
"""

from __future__ import annotations

import difflib
import hashlib
import pathlib
import tomllib
from collections.abc import Mapping
from typing import NamedTuple

from crawlutron.config.env_reader_keys import RECOGNIZED_ENV_NAMES
from crawlutron.config.file_read import read_bytes
from crawlutron.config.policy_path import PolicyPathRefusal, PolicyRefusal, ensure_policy_path_text
from crawlutron.config.settings_shapes import (
    BrowserFields,
    CoreFields,
    OpsFields,
    PersistenceFields,
    PolicyFields,
    ReceiptFields,
    RetentionFields,
    SearchFields,
)
from crawlutron.console import redacted_text
from crawlutron.models.crawl_policy import POLICY_SCHEMA_VERSION
from crawlutron.vocabulary.limits import MAX_HTTP_TIMEOUT_SECONDS, MAX_RETRIES

PARSE_ERROR = "policy_file_parse_error"
SCHEMA_REFUSAL = "policy_file_schema_refusal"
BOUND_REFUSAL = "policy_file_bound_refusal"
MISSING = "policy_file_missing"


class PolicyKey(NamedTuple):
    """One accepted policy-file key and the settings field it feeds."""

    table: str
    key: str
    field: str
    env_name: str
    kind: str
    bounds: tuple[int, int] | None
    example: str


class PolicyFile(NamedTuple):
    """The validated file and the env mapping it contributes."""

    path: pathlib.Path
    sha256: str
    schema_version: str
    mapping: Mapping[str, str]


class _RefusalMeta(NamedTuple):
    """The structured attributes one refusal carries beside its reason."""

    key_path: str = ""
    accepted: tuple[str, ...] = ()
    nearest: str | None = None
    example: str = ""


class PolicyFileRefusal(PolicyRefusal):
    """One named refusal carrying the path, key path, accepted set, nearest spelling and example."""

    def __init__(
        self, reason: str, detail: str, meta: _RefusalMeta | None = None, *, path: str | None = None
    ) -> None:
        rendered = f"{reason}: {detail}" if path is None else f"{reason}: {path}: {detail}"
        super().__init__(redacted_text(rendered))
        resolved = _RefusalMeta() if meta is None else meta
        self.reason = reason
        self.detail = redacted_text(detail)
        self.path = None if path is None else redacted_text(path)
        self.key_path = redacted_text(resolved.key_path)
        self.accepted = tuple(redacted_text(item) for item in resolved.accepted)
        self.nearest = None if resolved.nearest is None else redacted_text(resolved.nearest)
        self.example = redacted_text(resolved.example)


def _env_name(field_name: str) -> str:
    """The conventional CRAWLUTRON_<FIELD> home for a settings field."""
    return f"CRAWLUTRON_{field_name.upper()}"


_ROSTER_ORDER = ("hosts", "ports", "robots", "limits")
_ACCEPTED_BY_PATH: Mapping[tuple[str, str], tuple[str, str, str, tuple[int, int] | None, str]] = {
    ("hosts", "allowed"): ("allowed_hosts", "list[str]", 'allowed = ["example.com"]', None, "hosts.allowed"),
    ("hosts", "denied"): ("denied_hosts", "list[str]", 'denied = ["ads.example.com"]', None, "hosts.denied"),
    ("ports", "allowed"): ("allowed_ports", "list[port]", "allowed = [80, 443]", (1, 65535), "ports.allowed"),
    ("ports", "denied"): ("denied_ports", "list[port]", "denied = [6379]", (1, 65535), "ports.denied"),
    ("robots", "respect"): ("respect_robots", "bool", "respect = true", None, "robots.respect"),
    ("limits", "timeout_seconds"): (
        "default_timeout_seconds",
        "int",
        "timeout_seconds = 30",
        (1, MAX_HTTP_TIMEOUT_SECONDS),
        "limits.timeout_seconds",
    ),
    ("limits", "max_retries"): (
        "default_max_retries",
        "int",
        "max_retries = 5",
        (0, MAX_RETRIES),
        "limits.max_retries",
    ),
}
_TABLE_KEYS: Mapping[str, tuple[str, ...]] = {
    table: tuple(key for tbl, key in _ACCEPTED_BY_PATH if tbl == table) for table in _ROSTER_ORDER
}
_TOP_LEVEL_KEYS: tuple[str, ...] = ("hosts", "limits", "ports", "robots", "schema_version")
_TABLE_EXAMPLES: Mapping[str, str] = {
    "hosts": 'allowed = ["example.com"]',
    "ports": "allowed = [80, 443]",
    "robots": "respect = true",
    "limits": "timeout_seconds = 30",
    "schema_version": f'schema_version = "{POLICY_SCHEMA_VERSION}"',
}
_SHAPES = (
    CoreFields,
    PolicyFields,
    PersistenceFields,
    BrowserFields,
    SearchFields,
    RetentionFields,
    ReceiptFields,
    OpsFields,
)
_SETTINGS_FIELDS = frozenset(name for shape in _SHAPES for name in shape.__annotations__)
_ACCEPTED_FIELDS = frozenset(spec[0] for spec in _ACCEPTED_BY_PATH.values())
_ACCEPTED_ENV_NAMES = frozenset(_env_name(name) for name in _ACCEPTED_FIELDS)
_HATCHES: Mapping[str, str] = {
    "allow_private_targets": "CRAWLUTRON_ALLOW_PRIVATE_TARGETS",
    "workers": "CRAWLUTRON_WORKERS",
}


def _roster() -> tuple[PolicyKey, ...]:
    """The accepted keys in table order, one row per short file key."""
    rows: list[PolicyKey] = []
    for table in _ROSTER_ORDER:
        for key in _TABLE_KEYS[table]:
            field_name, kind, example, bounds, _path = _ACCEPTED_BY_PATH[(table, key)]
            rows.append(
                PolicyKey(
                    table=table,
                    key=key,
                    field=field_name,
                    env_name=_env_name(field_name),
                    kind=kind,
                    bounds=bounds,
                    example=example,
                )
            )
    return tuple(rows)


_ROSTER = _roster()


def accepted_key_roster() -> tuple[PolicyKey, ...]:
    """The loader's own walk of every accepted key, env home, kind, bound and example."""
    return _ROSTER


def accepted_field_names() -> frozenset[str]:
    """The settings field names the policy file may declare."""
    return _ACCEPTED_FIELDS


def process_hatches() -> Mapping[str, str]:
    """The process hatch settings the policy file refuses, mapped to their env homes."""
    return dict(_HATCHES)


def refused_field_homes() -> dict[str, str]:
    """Settings fields the file refuses, each mapped to its conventional env home."""
    return {name: _env_name(name) for name in sorted(_SETTINGS_FIELDS - _ACCEPTED_FIELDS)}


def _refusal(
    reason: str,
    path: pathlib.Path,
    detail: str,
    *,
    key_path: str = "",
    accepted: tuple[str, ...] = (),
    nearest: str | None = None,
    example: str = "",
) -> PolicyFileRefusal:
    """Build one refusal with the path field and its structured attributes."""
    meta = _RefusalMeta(key_path=key_path, accepted=accepted, nearest=nearest, example=example)
    return PolicyFileRefusal(reason, detail, meta, path=str(path))


def _unknown_refusal(
    path: pathlib.Path,
    key_path: str,
    bad_key: str,
    accepted: tuple[str, ...],
    example: str,
) -> PolicyFileRefusal:
    """A schema refusal naming the accepted set, nearest spelling and one example line."""
    nearest = next(iter(difflib.get_close_matches(bad_key, list(accepted), n=1, cutoff=0.6)), None)
    trail = f"did you mean {nearest!r}? " if nearest is not None else ""
    detail = f"unknown key {key_path!r}; accepted: {', '.join(accepted)}; {trail}example: {example}"
    return _refusal(
        SCHEMA_REFUSAL,
        path,
        detail,
        key_path=key_path,
        accepted=tuple(accepted),
        nearest=nearest,
        example=example,
    )


def _forbidden_refusal(path: pathlib.Path, key_path: str, key: str) -> PolicyFileRefusal | None:
    """Refuse a sizing knob, process hatch, secret or other non-policy setting by env home."""
    if key in _HATCHES:
        env_home = _HATCHES[key]
        return _refusal(
            SCHEMA_REFUSAL,
            path,
            f"{key_path!r} is a process hatch and cannot live in the policy file; "
            f"set it in the environment as {env_home}",
            key_path=key_path,
            example=f"{env_home}=1",
        )
    if key in _SETTINGS_FIELDS and key not in _ACCEPTED_FIELDS:
        env_home = _env_name(key)
        category = "secret" if _looks_secret(key) else "sizing or operational setting"
        return _refusal(
            SCHEMA_REFUSAL,
            path,
            f"{key_path!r} is a {category} and cannot live in the policy file; "
            f"its environment home is {env_home}",
            key_path=key_path,
            example=f"{env_home}=...",
        )
    env_candidate = _env_name(key)
    if env_candidate in RECOGNIZED_ENV_NAMES and env_candidate not in _ACCEPTED_ENV_NAMES:
        return _refusal(
            SCHEMA_REFUSAL,
            path,
            f"{key_path!r} is an environment-only knob and cannot live in the policy file; "
            f"its environment home is {env_candidate}",
            key_path=key_path,
            example=f"{env_candidate}=...",
        )
    return None


def _looks_secret(key: str) -> bool:
    """Whether a settings field name is a secret home (key, token, secret, encryption key)."""
    return key.endswith(("_api_key", "_secret", "_token", "_encryption_key"))


def _scan_forbidden(path: pathlib.Path, node: object, prefix: str = "") -> None:
    """Walk the parsed tree refusing any forbidden key wherever it was placed."""
    if not isinstance(node, Mapping):
        return
    for key, value in node.items():
        key_text = str(key)
        key_path = f"{prefix}.{key_text}" if prefix else key_text
        refusal = _forbidden_refusal(path, key_path, key_text.lower())
        if refusal is not None:
            raise refusal
        _scan_forbidden(path, value, key_path)


def _schema_type_refusal(
    path: pathlib.Path, key_path: str, expected: str, value: object, example: str
) -> PolicyFileRefusal:
    """A wrong-type value names what was expected and one valid example line."""
    return _refusal(
        SCHEMA_REFUSAL,
        path,
        f"{key_path!r} must be {expected}, not {type(value).__name__}; example: {example}",
        key_path=key_path,
        example=example,
    )


def _bound_refusal(path: pathlib.Path, key_path: str, value: object, lo: int, hi: int) -> PolicyFileRefusal:
    """An out-of-range value names its accepted range, never clamped."""
    return _refusal(
        BOUND_REFUSAL,
        path,
        f"{key_path}={value} is outside {lo}..{hi}; use a value between {lo} and {hi}",
        key_path=key_path,
        accepted=(f"{lo}..{hi}",),
        example=f"{key_path.rsplit('.', 1)[-1]} = {lo}",
    )


def _validate_list_strings(path: pathlib.Path, key_path: str, value: object, example: str) -> list[str]:
    if not isinstance(value, list):
        raise _schema_type_refusal(path, key_path, "a list of strings", value, example)
    result: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise _schema_type_refusal(path, f"{key_path}[{index}]", "a string", item, example)
        result.append(item)
    return result


def _validate_list_ports(path: pathlib.Path, key_path: str, value: object, example: str) -> list[int]:
    if not isinstance(value, list):
        raise _schema_type_refusal(path, key_path, "a list of port numbers", value, example)
    result: list[int] = []
    for index, item in enumerate(value):
        item_path = f"{key_path}[{index}]"
        if isinstance(item, bool) or not isinstance(item, int):
            raise _schema_type_refusal(path, item_path, "a port number", item, example)
        if not 1 <= item <= 65535:
            raise _bound_refusal(path, item_path, item, 1, 65535)
        result.append(item)
    return result


def _validate_bool(path: pathlib.Path, key_path: str, value: object, example: str) -> bool:
    if not isinstance(value, bool):
        raise _schema_type_refusal(path, key_path, "a boolean", value, example)
    return value


def _validate_int(path: pathlib.Path, key_path: str, value: object, example: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _schema_type_refusal(path, key_path, "an integer", value, example)
    if not lo <= value <= hi:
        raise _bound_refusal(path, key_path, value, lo, hi)
    return value


def _validate_field(path: pathlib.Path, table: str, key: str, value: object) -> str:
    """Validate one accepted field and render it as the settings env string."""
    _field_name, kind, example, bounds, _path = _ACCEPTED_BY_PATH[(table, key)]
    key_path = f"{table}.{key}"
    if kind == "list[str]":
        return ",".join(_validate_list_strings(path, key_path, value, example))
    if kind == "list[port]":
        ports = _validate_list_ports(path, key_path, value, example)
        return ",".join(str(port) for port in ports)
    if kind == "bool":
        return "true" if _validate_bool(path, key_path, value, example) else "false"
    lo, hi = bounds if bounds is not None else (0, 0)
    return str(_validate_int(path, key_path, value, example, lo, hi))


def _validate_schema_version(path: pathlib.Path, raw: Mapping[str, object]) -> str:
    """The file validates its own schema_version against the model's current constant."""
    if "schema_version" not in raw:
        example = _TABLE_EXAMPLES["schema_version"]
        raise _refusal(
            SCHEMA_REFUSAL,
            path,
            f"schema_version is required; add {example}",
            key_path="schema_version",
            accepted=(POLICY_SCHEMA_VERSION,),
            example=example,
        )
    declared = raw["schema_version"]
    example = _TABLE_EXAMPLES["schema_version"]
    if not isinstance(declared, str):
        raise _schema_type_refusal(path, "schema_version", "a string", declared, example)
    if declared != POLICY_SCHEMA_VERSION:
        raise _refusal(
            SCHEMA_REFUSAL,
            path,
            f"stale schema_version: this build accepts {POLICY_SCHEMA_VERSION!r}; set {example}",
            key_path="schema_version",
            accepted=(POLICY_SCHEMA_VERSION,),
            example=example,
        )
    return declared


def _validate_table(path: pathlib.Path, table: str, value: object) -> Mapping[str, object]:
    """Each top-level policy table must be a TOML table with only its accepted keys."""
    if not isinstance(value, Mapping):
        raise _schema_type_refusal(path, table, "a table", value, f"[{table}]")
    keys = _TABLE_KEYS[table]
    for key in value:
        if str(key) not in keys:
            raise _unknown_refusal(path, f"{table}.{key}", str(key), keys, _TABLE_EXAMPLES[table])
    return value


def _parse_toml(path: pathlib.Path) -> tuple[str, str, Mapping[str, object]]:
    """Read bytes, hash them, and parse TOML with the parse-error refusal."""
    try:
        raw_bytes = read_bytes(path)
        text = raw_bytes.decode("utf-8")
    except OSError as error:
        raise _refusal(
            MISSING,
            path,
            f"cannot read policy file: {error}; point CRAWLUTRON_POLICY_FILE at an existing policy.toml",
        ) from error
    except UnicodeDecodeError as error:
        raise _refusal(PARSE_ERROR, path, f"policy file is not UTF-8: {error}") from error
    digest = hashlib.sha256(raw_bytes).hexdigest()
    try:
        parsed = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise _refusal(PARSE_ERROR, path, f"malformed TOML: {error}") from error
    return digest, text, parsed


def _existing_policy_target(path: str | pathlib.Path) -> pathlib.Path:
    """Validate path text, suffix and existence, refusing with the typed path or missing reason."""
    target = pathlib.Path(ensure_policy_path_text(str(path)))
    if target.suffix.lower() != ".toml":
        remedy = f"rename {target.name} to {target.stem}.toml"
        raise _refusal(
            SCHEMA_REFUSAL,
            target,
            f"policy files are TOML, not {target.suffix or 'extensionless'}; {remedy}",
            key_path="path",
            accepted=(".toml",),
            example=remedy,
        )
    try:
        present = target.is_file()
    except OSError as error:
        raise PolicyPathRefusal(
            f"expected a usable path: {error.strerror or error}; use an existing policy.toml"
        ) from error
    if not present:
        raise _refusal(
            MISSING,
            target,
            "policy file not found; point CRAWLUTRON_POLICY_FILE at an existing policy.toml or unset it",
            key_path="path",
            example=_TABLE_EXAMPLES["schema_version"],
        )
    return target


def load_policy_file(path: str | pathlib.Path) -> PolicyFile:
    """Load and validate one TOML policy file, refusing with its named reason."""
    target = _existing_policy_target(path)
    digest, _text, parsed = _parse_toml(target)
    if not isinstance(parsed, Mapping):
        raise _refusal(SCHEMA_REFUSAL, target, "the policy file must be a TOML table")
    schema_version = _validate_schema_version(target, parsed)
    for key, value in parsed.items():
        key_text = str(key)
        if key_text in _TOP_LEVEL_KEYS:
            continue
        if isinstance(value, Mapping):
            _scan_forbidden(target, value, key_text)
        else:
            refusal = _forbidden_refusal(target, key_text, key_text.lower())
            if refusal is not None:
                raise refusal
        raise _unknown_refusal(
            target,
            key_text,
            key_text,
            tuple(sorted(_TOP_LEVEL_KEYS)),
            'hosts = { allowed = ["example.com"] }',
        )
    mapping: dict[str, str] = {}
    for table in _ROSTER_ORDER:
        if table not in parsed:
            continue
        _scan_forbidden(target, parsed[table], table)
        table_values = _validate_table(target, table, parsed[table])
        for key in _TABLE_KEYS[table]:
            if key not in table_values:
                continue
            field_name, _kind, _example, _bounds, _path = _ACCEPTED_BY_PATH[(table, key)]
            mapping[_env_name(field_name)] = _validate_field(target, table, key, table_values[key])
    return PolicyFile(
        path=target,
        sha256=digest,
        schema_version=schema_version,
        mapping=mapping,
    )
