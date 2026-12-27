"""Deployment compliance audit: project the invariant suite onto resolved configuration.

Configuration only: the report says what the deployment would do, never that the
live network was probed. The report is unsigned until a signing key home exists.
"""

from __future__ import annotations

import inspect

from crawlutron.config.env import get_env_text
from crawlutron.config.env_reader_keys import ENV_KEY_PREFIX, RECOGNIZED_ENV_NAMES
from crawlutron.config.policy_file import (
    PolicyFile,
    PolicyFileRefusal,
    accepted_field_names,
    load_policy_file,
    process_hatches,
    refused_field_homes,
)
from crawlutron.config.policy_path import PolicyPathRefusal, resolve_policy_path
from crawlutron.config.settings_cache import configuration_from_policy
from crawlutron.console import redacted_text
from crawlutron.safety.json_safe import redacted_projection
from crawlutron.transport.decompression import decompress_body
from crawlutron.vocabulary.limits import DEFAULT_MAX_CONTENT_LENGTH_BYTES, MAX_CONTENT_LENGTH_BYTES
from safe_url.host_policy import HostPolicy, allow_private_targets
from safe_url.url_redaction import redacted_marker

_INVARIANT_SSRF = "tests/transport/test_ssrf.py::TestSSRFProtection::test_admission_blocks_private_targets"
_INVARIANT_HOST_POLICY = (
    "tests/invariants/test_host_policy_entry_points.py::"
    "test_host_policy_entry_table_and_undeclared_delta_match_ast_discovery"
)
_INVARIANT_ROBOTS = (
    "tests/transport/test_robots_policy_consolidation.py::"
    "test_respect_false_does_not_fetch_robots_even_when_discovery_requests_it"
)
_INVARIANT_DECOMPRESSION = "tests/transport/test_decompression.py::test_cap_is_required_keyword"
_INVARIANT_REDACTION = (
    "tests/invariants/test_secret_redaction_single_homing.py::"
    "test_secret_redaction_is_single_homed_in_url_redaction"
)
_INVARIANT_ROSTER = (
    "tests/invariants/test_env_knob_manifest.py::test_the_committed_manifest_is_the_live_render"
)
_INVARIANT_POLICY = "tests/test_policy_file.py::test_five_failure_classes_have_five_distinct_first_tokens"
_INVARIANT_SETTINGS = (
    "tests/invariants/test_settings_reader_parity.py::test_every_settings_field_is_returned_by_a_wired_reader"
)

_SSRF_KNOB = "CRAWLUTRON_ALLOW_PRIVATE_TARGETS"
_HOST_POLICY_KNOBS = (
    "CRAWLUTRON_ALLOWED_HOSTS",
    "CRAWLUTRON_DENIED_HOSTS",
    "CRAWLUTRON_ALLOWED_PORTS",
    "CRAWLUTRON_DENIED_PORTS",
)
_ROBOTS_KNOB = "CRAWLUTRON_RESPECT_ROBOTS"
_POLICY_KNOB = "CRAWLUTRON_POLICY_FILE"
_NAMED_KNOBS = frozenset((_SSRF_KNOB, *_HOST_POLICY_KNOBS, _ROBOTS_KNOB, _POLICY_KNOB))


def _check(
    name: str,
    status: str,
    detail: str,
    invariant: str,
    knobs: tuple[str, ...] = (),
) -> dict[str, object]:
    """One audit row: name, status, detail, invariant citation and covered knobs."""
    return {"name": name, "status": status, "detail": detail, "invariant": invariant, "knobs": list(knobs)}


def _hatches() -> dict[str, str]:
    """The process hatch settings, sorted by setting name."""
    return dict(sorted(process_hatches().items()))


def _masked_value(value: object) -> object:
    """Recursively redact diagnostics in a projected settings value."""
    if isinstance(value, str):
        return redacted_text(value)
    if isinstance(value, (list, tuple)):
        return [_masked_value(item) for item in value]
    return value


def _project_settings(settings: object) -> dict[str, object]:
    """Project resolved settings, masking secret fields and nested URL credentials."""
    return {name: _masked_value(value) for name, value in redacted_projection(settings).items()}


def _policy_info() -> tuple[dict[str, object], PolicyFile | None]:
    """The configured policy file's path and digest (loaded once), or a structured refusal."""
    raw = get_env_text("CRAWLUTRON_POLICY_FILE")
    try:
        target = resolve_policy_path(raw)
    except PolicyPathRefusal as refusal:
        return {
            "status": "refused",
            "path": None,
            "reason": refusal.reason,
            "key_path": "path",
            "accepted": [],
            "nearest": None,
            "example": "",
            "detail": redacted_text(str(refusal)),
        }, None
    if target is None:
        return {"status": "unset", "path": None, "sha256": None}, None
    try:
        loaded = load_policy_file(target)
    except (PolicyFileRefusal, PolicyPathRefusal) as refusal:
        return {
            "status": "refused",
            "path": redacted_text(str(getattr(refusal, "path", None) or target)),
            "reason": refusal.reason,
            "key_path": getattr(refusal, "key_path", "path"),
            "accepted": list(getattr(refusal, "accepted", ())),
            "nearest": getattr(refusal, "nearest", None),
            "example": getattr(refusal, "example", ""),
            "detail": redacted_text(str(refusal)),
        }, None
    return {
        "status": "loaded",
        "path": redacted_text(str(loaded.path)),
        "sha256": loaded.sha256,
        "schema_version": loaded.schema_version,
    }, loaded


def _resolve_configuration(
    policy: dict[str, object],
    loaded: PolicyFile | None,
) -> tuple[object | None, HostPolicy | None, str | None, str | None]:
    """Resolve settings and host policy from the one loaded policy file, or a named refusal."""
    if policy["status"] == "refused":
        return None, None, None, None
    try:
        settings = configuration_from_policy(loaded).settings
    except ValueError as error:
        return None, None, redacted_text(f"settings_invalid: {error}"), None
    try:
        host_policy = HostPolicy.from_settings(settings)
    except ValueError as error:
        detail = redacted_text(f"settings_invalid: {error}")
        return None, None, detail, "host_policy"
    return settings, host_policy, None, None


def _ssrf_check(allow_private: bool, hatch_env: str) -> dict[str, object]:
    """The private-target guard projection, failing by name when the hatch is on."""
    if allow_private:
        return _check(
            "ssrf_private_targets",
            "fail",
            f"private-target guard disabled by {hatch_env}; caller URLs may reach private, "
            "loopback, and link-local addresses",
            _INVARIANT_SSRF,
            (hatch_env,),
        )
    return _check(
        "ssrf_private_targets",
        "ok",
        f"private-target guard active ({hatch_env} unset or off)",
        _INVARIANT_SSRF,
        (hatch_env,),
    )


def _decompression_check() -> dict[str, object]:
    """The structural decompression guard and derived defaults, never a hardcoded number."""
    param = inspect.signature(decompress_body).parameters.get("max_output_bytes")
    required = (
        param is not None
        and param.default is inspect.Parameter.empty
        and param.kind is inspect.Parameter.KEYWORD_ONLY
    )
    bounds_ok = 0 < DEFAULT_MAX_CONTENT_LENGTH_BYTES <= MAX_CONTENT_LENGTH_BYTES
    guard = "required keyword" if required else "not a required keyword"
    detail = (
        f"decompress_body max_output_bytes is {guard}; "
        f"default per-body cap {DEFAULT_MAX_CONTENT_LENGTH_BYTES} bytes; "
        f"hard ceiling {MAX_CONTENT_LENGTH_BYTES} bytes"
    )
    status = "ok" if required and bounds_ok else "fail"
    return _check("decompression_cap", status, detail, _INVARIANT_DECOMPRESSION)


def _policy_check(policy: dict[str, object]) -> dict[str, object]:
    """The policy file projection: loaded, unset, or a named refusal verdict."""
    status = policy["status"]
    if status == "refused":
        detail = f"{policy['reason']}: {policy['detail']}"
        return _check("policy_file", "fail", detail, _INVARIANT_POLICY, (_POLICY_KNOB,))
    if status == "loaded":
        detail = f"loaded schema {policy['schema_version']} sha256 {policy['sha256']}"
        return _check("policy_file", "ok", detail, _INVARIANT_POLICY, (_POLICY_KNOB,))
    return _check(
        "policy_file",
        "ok",
        "no policy file configured (CRAWLUTRON_POLICY_FILE unset)",
        _INVARIANT_POLICY,
        (_POLICY_KNOB,),
    )


def _host_policy_check(
    host_policy: HostPolicy | None,
    settings_error: str | None,
    failed_check: str | None,
) -> dict[str, object]:
    """Counts from the resolved host policy, or a named failure or unresolved row."""
    if host_policy is not None:
        detail = f"{len(host_policy.allowed_hosts)} allowed, {len(host_policy.denied_hosts)} denied"
        return _check("host_policy", "ok", detail, _INVARIANT_HOST_POLICY, _HOST_POLICY_KNOBS)
    if failed_check == "host_policy":
        detail = (
            "invalid_port_config: CRAWLUTRON_ALLOWED_PORTS and CRAWLUTRON_DENIED_PORTS "
            "must be comma-separated ports in 1..65535"
        )
        return _check("host_policy", "fail", detail, _INVARIANT_HOST_POLICY, _HOST_POLICY_KNOBS)
    return _check(
        "host_policy",
        "unresolved",
        "settings unavailable; the policy file or environment was refused",
        _INVARIANT_HOST_POLICY,
        _HOST_POLICY_KNOBS,
    )


def _robots_check(settings: object | None) -> dict[str, object]:
    """The robots policy projection, or unresolved when settings refused."""
    if settings is None:
        return _check(
            "robots_policy",
            "unresolved",
            "settings unavailable; the policy file or environment was refused",
            _INVARIANT_ROBOTS,
            (_ROBOTS_KNOB,),
        )
    return _check(
        "robots_policy",
        "ok",
        f"respect_robots={getattr(settings, 'respect_robots', None)}",
        _INVARIANT_ROBOTS,
        (_ROBOTS_KNOB,),
    )


def _env_roster_check(roster_names: list[str], hatch_count: int) -> dict[str, object]:
    """The derived operator roster row, citing the env-knob walk gate."""
    return _check(
        "operator_roster",
        "ok",
        f"{len(roster_names)} recognized env knobs, {hatch_count} process hatches",
        _INVARIANT_ROSTER,
    )


def _secret_redaction_check(
    settings: object | None, projection: dict[str, object] | None
) -> dict[str, object]:
    """Project the declared repr-hidden secret fields through the redaction door."""
    if settings is None or projection is None:
        return _check(
            "secret_redaction",
            "unresolved",
            "settings unavailable; the policy file or environment was refused",
            _INVARIANT_REDACTION,
        )
    specs = getattr(type(settings), "__dataclass_fields__", {})
    secret_fields = sorted(name for name, spec in specs.items() if not spec.repr)
    unmasked = [name for name in secret_fields if projection.get(name) != redacted_marker()]
    if not secret_fields or unmasked:
        detail = f"unmasked secret settings fields: {', '.join(unmasked) or 'none declared'}"
        return _check("secret_redaction", "fail", detail, _INVARIANT_REDACTION)
    return _check(
        "secret_redaction",
        "ok",
        f"{len(secret_fields)} secret settings fields masked",
        _INVARIANT_REDACTION,
    )


def _knob_row_name(knob: str) -> str:
    """The check row name derived from one environment knob."""
    return knob.lower().removeprefix("crawlutron_")


def _generic_knob_check(
    knob: str,
    projection: dict[str, object] | None,
    hatches: dict[str, str],
    field_keys: set[str],
) -> dict[str, object]:
    """One derived roster row: a projected settings field, hatch, or reader knob."""
    name = _knob_row_name(knob)
    if knob in field_keys:
        if projection is None:
            return _check(
                name,
                "unresolved",
                "settings unavailable; the policy file or environment was refused",
                _INVARIANT_SETTINGS,
                (knob,),
            )
        field_name = knob.removeprefix(ENV_KEY_PREFIX).lower()
        return _check(
            name,
            "ok",
            f"{field_name}={_masked_value(projection.get(field_name))!r}",
            _INVARIANT_SETTINGS,
            (knob,),
        )
    detail = (
        "process hatch outside settings fields"
        if knob in hatches.values()
        else "reader knob in the generated env manifest"
    )
    return _check(name, "ok", detail, _INVARIANT_ROSTER, (knob,))


def _settings_error_check(error: str) -> dict[str, object]:
    """The settings-resolution refusal row, naming the structured error."""
    return _check("settings_resolution", "fail", error, _INVARIANT_SETTINGS)


def audit_report() -> dict[str, object]:
    """Build the unsigned deployment-audit report from resolved configuration (no network)."""
    hatches = _hatches()
    roster_names = sorted(set(RECOGNIZED_ENV_NAMES) | set(hatches.values()))
    roster: dict[str, object] = {
        "count": len(roster_names),
        "names": roster_names,
        "hatches": hatches,
    }
    policy, loaded = _policy_info()
    allow_private = allow_private_targets()
    hatch_env = hatches.get("allow_private_targets", _SSRF_KNOB)
    settings, host_policy, settings_error, failed_check = _resolve_configuration(policy, loaded)
    projection = None if settings is None else _project_settings(settings)
    checks: list[dict[str, object]] = [
        _ssrf_check(allow_private, hatch_env),
        _decompression_check(),
        _policy_check(policy),
        _env_roster_check(roster_names, len(hatches)),
        _secret_redaction_check(settings, projection),
        _host_policy_check(host_policy, settings_error, failed_check),
        _robots_check(settings),
    ]
    if settings_error is not None:
        checks.append(_settings_error_check(settings_error))
    field_keys = {
        f"{ENV_KEY_PREFIX}{name.upper()}" for name in set(accepted_field_names()) | set(refused_field_homes())
    }
    for knob in roster_names:
        if knob not in _NAMED_KNOBS:
            checks.append(_generic_knob_check(knob, projection, hatches, field_keys))
    verdict = "PASS" if all(row["status"] == "ok" for row in checks) else "FAIL"
    return {
        "report": "crawlutron-audit-v1",
        "scope": "configuration-only: what the resolved deployment would do, not live network posture",
        "signed": False,
        "signature": None,
        "verdict": verdict,
        "operator_roster": roster,
        "policy_file": policy,
        "allow_private_targets": allow_private,
        "settings": projection,
        "checks": checks,
    }
