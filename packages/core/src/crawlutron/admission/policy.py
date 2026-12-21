"""Pure gate edge: read_policy is total and side-effect free (no I/O, no
network/DB); validate_wire_policy rejects with the wire error code.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

from pydantic import ValidationError

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_policy_limits import CrawlPolicyLimits
from crawlutron.models.json_value import JsonValue
from crawlutron.vocabulary.limits import DEFAULT_MAX_PAGES
from safe_url.redaction_outcome import contains_redacted_marker

if TYPE_CHECKING:
    from crawlutron.config.settings import CrawlerSettings

__all__ = [
    "DEFAULT_MAX_PAGES",
    "DiscoveryFlags",
    "PolicyLike",
    "PolicyTier",
    "discovery_flags",
    "read_policy",
    "stored_policy",
    "validate_wire_policy",
]

# Keyed on the model's own field names (test_every_model_field_names_a_code keeps
# it so): a field with no code reports a bare invalid_policy, not which part.
ERROR_CODE_BY_FIELD: dict[str, str] = {
    "schema_version": "invalid_policy",
    "strategies": "invalid_policy_strategies",
    "extraction": "invalid_policy_extraction",
    "limits": "invalid_policy_limits",
    "headers": "invalid_policy_headers",
    "credentials": "invalid_policy_credentials",
    "request_profile": "invalid_policy_profile",
    "browser_profile": "invalid_policy_profile",
    "discovery": "invalid_policy_profile",
    "chunking": "invalid_policy_chunking",
    "scope": "invalid_policy",
    "css_selector": "invalid_policy",
    "xpath": "invalid_policy",
}


class DiscoveryFlags(NamedTuple):
    """Which discovery channels a policy turns on."""

    robots: bool
    sitemaps: bool
    feeds: bool


def discovery_flags(policy: CrawlPolicy) -> DiscoveryFlags:
    """Resolve the policy's discovery channels once, absence included.
    Every channel defaults to off (``true`` alone turns one on), so an absent
    block, an explicit ``{"discovery": {}}``, and a pre-field stored row all mean fetch nothing.
    """
    discovery = policy.discovery
    if discovery is None:
        return DiscoveryFlags(False, False, False)
    return DiscoveryFlags(discovery.robots, discovery.sitemaps, discovery.feeds)


@dataclass(frozen=True, slots=True)
class PolicyTier:
    """A deployment's answer for limit fields a caller may omit, resolved once so an
    omitted field is the same number on the API and job paths (threading settings
    made it optional per site, so /v1/crawl honored the default but /v1/jobs did not).
    """

    timeout_seconds: int
    max_retries: int
    respect_robots: bool

    @classmethod
    def model_defaults(cls) -> PolicyTier:
        """The tier a policy gets with no deployment opinion: the model's own.
        A named value rather than ``None``, so "nobody stated a tier" and
        "the deployment said the model's defaults" cannot be confused; a default is a tier value too.
        """
        limits = CrawlPolicyLimits()
        return cls(
            timeout_seconds=limits.timeout_seconds,
            max_retries=limits.max_retries,
            respect_robots=limits.respect_robots,
        )

    @classmethod
    def from_settings(cls, settings: CrawlerSettings) -> PolicyTier:
        """The deployment's numbers, as the settings chokepoint resolved them -- no
        re-clamping: ``from_mapping`` is the single bound, by the deployment's own
        authority, not the model's per-request bound; that invariant is now a constants check.
        """
        return cls(
            timeout_seconds=int(settings.default_timeout_seconds),
            max_retries=int(settings.default_max_retries),
            respect_robots=bool(settings.respect_robots),
        )


def _stated_policy(model: CrawlPolicy, *, drop_unset: frozenset[str]) -> dict[str, JsonValue]:
    """The model's values with the named limits kept only where the caller stated them:
    a validated model materializes defaults, and ``limits.model_fields_set`` is the
    one record of omission, so a tier fills them without overwriting a stated value.
    """
    dumped = model.model_dump()
    stated = model.limits.model_fields_set
    limits = {key: value for key, value in dumped["limits"].items() if key not in drop_unset or key in stated}
    return {**dumped, "limits": limits}


def _with_omitted_defaults(raw: dict[str, JsonValue], tier: PolicyTier | None) -> dict[str, JsonValue]:
    """Fill the caller's omitted fields, leaving every stated value alone.
    Non-mapping fields pass through so the model reports its own shape error
    ("limits" not a mapping used to raise into a 500); setdefault on a copy, never the caller's dict.
    """
    # Absent needs the operator tier applied; present-but-wrong-shape is a caller
    # error the model reports. Collapsing the two skipped both.
    if tier is None or (raw.get("limits") is not None and not isinstance(raw["limits"], Mapping)):
        return raw
    raw_limits = raw.get("limits")
    limits: dict[str, JsonValue] = dict(raw_limits) if isinstance(raw_limits, dict) else {}
    for key, default in (
        ("timeout_seconds", tier.timeout_seconds),
        ("max_retries", tier.max_retries),
        ("respect_robots", tier.respect_robots),
    ):
        limits.setdefault(key, default)
    return {**raw, "limits": limits}


def _code_for(exc: ValidationError) -> str:
    """The API error code for a validation failure, derived from its location.
    Deepest mapped location wins, so a bad ``limits.max_depth`` beats a top-level
    error. ``strategies`` ranks its two codes rather than returning early, keeping "deepest wins" true.
    """
    ranked: list[tuple[int, str]] = []
    for detail in exc.errors():
        loc = detail["loc"]
        field = str(loc[0]) if loc else ""
        if loc[0:2] == ("policy", "strategies") or (field == "strategies" and detail["type"] == "enum"):
            code = (
                "invalid_policy_strategy"
                if detail["type"] == "enum" and isinstance(detail.get("input"), str)
                else "invalid_policy_strategies"
            )
        elif field in ERROR_CODE_BY_FIELD:
            code = ERROR_CODE_BY_FIELD[field]
        elif loc[-1:] == ("strategies",) and len(loc) > 1:
            # The model's own list guards: empty chain vs wrong shape.
            code = "invalid_policy_strategies"
        elif loc[-1:] == ("limits",) and len(loc) > 1 or loc == ("policy", "limits"):
            code = "invalid_policy_limits"
        elif loc[-1:] in (("max_pages",), ("max_depth",)) and len(loc) > 1:
            code = "invalid_policy_limits"
        else:
            continue
        ranked.append((len(loc), code))
    return max(ranked)[1] if ranked else "invalid_policy"


def _without(raw: dict[str, JsonValue], path: list[JsonValue]) -> dict[str, JsonValue] | None:
    """``raw`` with ``path`` removed, or ``None`` when it is not there.
    Pure and copy-on-write along the path, so a repair cannot mutate the payload
    the API echoes back; only path mappings copy, so a large block pays for the path, not the tree.
    """
    chain: list[dict[str, JsonValue]] = [raw]
    node: JsonValue = raw
    for part in path[:-1]:
        node = node.get(part) if isinstance(node, dict) and isinstance(part, str) else None
        if not isinstance(node, dict):
            return None
        chain.append(node)
    leaf = path[-1]
    holder = chain[-1]
    if not isinstance(leaf, str) or leaf not in holder:
        return None
    rebuilt: dict[str, JsonValue] = {key: value for key, value in holder.items() if key != leaf}
    for mapping, part in reversed(list(zip(chain[:-1], path[:-1], strict=True))):
        rebuilt = {**mapping, part: rebuilt} if isinstance(part, str) else {**mapping, str(part): rebuilt}
    return rebuilt


def _drop_rejected(raw: dict[str, JsonValue], exc: ValidationError) -> dict[str, JsonValue] | None:
    """The policy with every location the model rejected removed, deepest first: a
    bad ``limits.max_retries`` drops the retry bound, not the whole limits block.
    A list-index location drops the whole list (elements renumber); ``None`` signals nothing was removable.
    """
    candidate = raw
    dropped = False
    for detail in sorted(exc.errors(), key=lambda item: -len(item["loc"])):
        loc: list[JsonValue] = list(detail["loc"])
        if not loc:
            continue
        if any(isinstance(part, int) for part in loc[1:]):
            loc = loc[:-1]
        if not loc:
            continue
        trimmed = _without(candidate, loc)
        if trimmed is not None:
            candidate, dropped = trimmed, True
    return candidate if dropped else None


#: What the read edge accepts: a policy already through :func:`read_policy`, or
#: the raw mapping a request payload carries -- two forms, never ``Any``.
PolicyLike = CrawlPolicy | dict[str, JsonValue]


def _detach_refused_scope(candidate: dict[str, JsonValue]) -> tuple[dict[str, JsonValue], str | None]:
    """Split off a stated ``scope`` the model refuses, so the repair loop cannot delete it.

    Deleting a restriction ``widens`` a crawl, unlike deleting a bound: an unparseable
    stored scope must be carried and refused at the door. Empty is the legacy repair.
    """
    declared = candidate.get("scope")
    rest = {key: value for key, value in candidate.items() if key != "scope"}
    if declared is None:
        return rest, None
    text = declared if isinstance(declared, str) else str(declared)
    if not text.strip():
        return rest, None
    try:
        CrawlPolicy.model_validate({"scope": text})
    except ValidationError:
        return rest, text
    return candidate, None


def _policy_input(raw: PolicyLike | None) -> CrawlPolicy | dict[str, JsonValue] | None:
    """``raw`` as the one of three things a policy edge can act on: a model (handed
    straight back -- re-validating one used to reject it as "invalid_policy"), a
    mapping to validate, or ``None`` (where the total read and refusing wire edges differ).
    """
    if isinstance(raw, CrawlPolicy):
        return raw
    return raw if isinstance(raw, dict) else None


def _refuse_redacted_credentials(raw: dict[str, JsonValue]) -> None:
    """A marker credential in a reloaded row is a policy that cannot be honored:
    the repair loop would silently drop it and resume with no auth. Fail typed --
    the caller must re-supply the credential (the at-rest law's reload side)."""
    credentials = raw.get("credentials")
    if not isinstance(credentials, Mapping):
        return
    for key, value in credentials.items():
        if isinstance(value, Mapping):
            for field in ("token", "username", "password"):
                secret = value.get(field)
                if isinstance(secret, str) and contains_redacted_marker(secret):
                    raise ValueError(
                        f"credentials[{key}].{field}: redacted marker is not a live"
                        " credential -- re-supply the credential to resume"
                    ) from None


def read_policy(raw: PolicyLike | None, tier: PolicyTier | None = None) -> CrawlPolicy:
    """Read edge: every input resolves to a policy, repairing what failed, except
    a redacted credential marker -- that raises, because a marker is not a live
    secret. Repair is field-scoped; rejected bounds drop, a refused scope is carried.
    """
    resolved = _policy_input(raw)
    if isinstance(resolved, CrawlPolicy):
        if tier is None:
            return resolved
        resolved = _stated_policy(resolved, drop_unset=frozenset(PolicyTier.__dataclass_fields__))
    if isinstance(resolved, dict):
        _refuse_redacted_credentials(resolved)
    elif resolved is None:
        # Nothing supplied is the empty policy's answer, not the model's raw 0.
        resolved = {}
    candidate = _with_omitted_defaults(resolved, tier)
    candidate, carried_scope = _detach_refused_scope(candidate)
    policy = CrawlPolicy.model_validate({"limits": {"max_pages": DEFAULT_MAX_PAGES}})
    for _ in range(len(CrawlPolicy.model_fields)):
        # A stated value (0 or valid positive) stands; absent or repair-dropped
        # max_pages, and a non-mapping limits, resolve to the default cap (never 0).
        _limits = candidate.get("limits")
        if not isinstance(_limits, Mapping):
            candidate = {**candidate, "limits": {"max_pages": DEFAULT_MAX_PAGES}}
        elif "max_pages" not in _limits:
            candidate = {**candidate, "limits": {**_limits, "max_pages": DEFAULT_MAX_PAGES}}
        try:
            policy = CrawlPolicy.model_validate(candidate)
            break
        except ValidationError as exc:
            trimmed = _drop_rejected(candidate, exc)
            if trimmed is None:
                break
            candidate = trimmed
    if carried_scope is None:
        return policy
    # ``model_copy`` skips validation on purpose: this is the row's own stated text,
    # handed on so the door refuses it, never a value the read edge invented.
    return policy.model_copy(update={"scope": carried_scope})


def stored_policy(policy: PolicyLike | None, tier: PolicyTier | None = None) -> dict[str, JsonValue]:
    """The write edge, mirroring :func:`read_policy` in the other direction; a
    stored row keeps the model's own dump because ``CrawlJobState`` is JSON,
    and a row tier resolves omitted limits before the dump, never a default as stated.
    """
    return read_policy(policy, tier).model_dump()


def validate_wire_policy(raw: PolicyLike | None, tier: PolicyTier | None = None) -> CrawlPolicy:
    """Validate a caller's policy, rejecting with the code the API contracts for.
    Every rule is the model's own: per-field codes derive from where the model
    reports the error; a model without a tier returns as-is, with one its omitted limits resolve.
    """
    resolved = _policy_input(raw)
    if isinstance(resolved, CrawlPolicy):
        if tier is None:
            return resolved
        dropped = frozenset(PolicyTier.__dataclass_fields__) | {"max_pages"}
        resolved = _stated_policy(resolved, drop_unset=dropped)
    if not isinstance(resolved, dict):
        raise ValueError("invalid_policy") from None
    raw_limits = resolved.get("limits")
    if raw_limits is not None and not isinstance(raw_limits, Mapping):
        # A caller sent a non-mapping limits: hand the value to the model untouched
        # so it reports the shape, which lands on invalid_policy_limits.
        try:
            return CrawlPolicy.model_validate(_with_omitted_defaults(resolved, tier))
        except ValidationError as exc:
            raise ValueError(_code_for(exc)) from None
    limits = dict(raw_limits) if isinstance(raw_limits, dict) else {}
    # Only an ABSENT page cap takes the default: a stated 0 is the model's no-cap
    # meaning, and a negative is refused by the model (ge=0), never rewritten.
    if "max_pages" not in limits:
        limits["max_pages"] = DEFAULT_MAX_PAGES
    # A body cap absent at the wire edge means "scale with RAM" (the model's
    # own None): an explicit 0 stays 0 -- the consumer reads truthiness either way.
    limits.setdefault("max_content_length_bytes", 0)
    try:
        return CrawlPolicy.model_validate(_with_omitted_defaults({**resolved, "limits": limits}, tier))
    except ValidationError as exc:
        raise ValueError(_code_for(exc)) from None
