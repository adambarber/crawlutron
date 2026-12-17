"""Which hosts a crawl may reach, independent of any one URL."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from functools import lru_cache
from urllib.parse import urlparse

import safe_url.process_state as process_state
from safe_url.address_class import AddressClass, classify
from safe_url.egress_context import EgressContext, default_egress_context
from safe_url.host_canonical import punycode_host
from safe_url.port_policy import PortPolicy
from safe_url.url_redaction import redacted_marker


def _normalize_policy_host(host: str) -> str:
    value = host.strip().lower().rstrip(".")
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    try:
        return punycode_host(value)
    except UnicodeError:
        return value


def _policy_host_entry(entry: str) -> str:
    value = entry.strip()
    if not value:
        return ""
    parsed = urlparse(value if "://" in value else f"//{value}")
    host = parsed.hostname or value.split("/", 1)[0].split(":", 1)[0]
    host = host.removeprefix("*.")
    return _normalize_policy_host(host)


@lru_cache(maxsize=256)
def _policy_hosts(raw: str) -> tuple[str, ...]:
    return tuple(entry for item in raw.split(",") if (entry := _policy_host_entry(item)))


#: Spelling variants that enable the private-target escape hatch.
_ON_SPELLINGS = frozenset({"1", "true", "yes", "on"})

#: The env name and raw value together form the cache key.
_PRIVATE_TARGET_CACHE: dict[tuple[str, str | None], bool] = {}


@dataclass(frozen=True)
class HostPolicy:
    allowed_hosts: tuple[str, ...]
    denied_hosts: tuple[str, ...]
    context: EgressContext = field(default_factory=default_egress_context)
    #: The destination-port policy; address class and host policy answer *where*.
    ports: PortPolicy = field(default_factory=PortPolicy)

    @classmethod
    def unrestricted(cls, *, context: EgressContext | None = None) -> HostPolicy:
        return cls((), (), context=context or default_egress_context())

    @classmethod
    def from_strings(
        cls,
        allowed_hosts: str,
        denied_hosts: str,
        *,
        context: EgressContext | None = None,
        allowed_ports: str = "",
        denied_ports: str = "",
    ) -> HostPolicy:
        return cls(
            _policy_hosts(allowed_hosts),
            _policy_hosts(denied_hosts),
            context=context or default_egress_context(),
            ports=PortPolicy.from_strings(allowed_ports, denied_ports),
        )

    @classmethod
    def from_settings(cls, settings: object, *, context: EgressContext | None = None) -> HostPolicy:
        return cls.from_strings(
            str(getattr(settings, "allowed_hosts", "") or ""),
            str(getattr(settings, "denied_hosts", "") or ""),
            context=context,
            allowed_ports=str(getattr(settings, "allowed_ports", "") or ""),
            denied_ports=str(getattr(settings, "denied_ports", "") or ""),
        )

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "allowed_hosts",
            tuple(_policy_host_entry(entry) for entry in self.allowed_hosts if _policy_host_entry(entry)),
        )
        object.__setattr__(
            self,
            "denied_hosts",
            tuple(_policy_host_entry(entry) for entry in self.denied_hosts if _policy_host_entry(entry)),
        )


def host_policy_reason(host: str, *, policy: HostPolicy) -> str | None:
    """Why this host is refused, or None when the policy admits it. Hosts here are
    admitted values (punycode via admission) or already-normalized config entries."""
    if any(host == entry or host.endswith(f".{entry}") for entry in policy.denied_hosts):
        return "host_denied"
    if policy.allowed_hosts and not any(
        host == entry or host.endswith(f".{entry}") for entry in policy.allowed_hosts
    ):
        return "host_not_allowed"
    return None


def _parse_private_target_env(raw: str | None, *, env_name: str) -> bool:
    """Parse the raw env value into a private-target decision.

    Garbage warns and falls back to the default; unset/on/off parse cleanly.
    """
    if raw is None or not raw.strip():
        return False
    lowered = raw.strip().lower()
    if lowered in _ON_SPELLINGS:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    logging.getLogger("safe_url.host_policy").warning(
        "invalid_bool_env for %s (using default %r)",
        env_name,
        False,
        extra={"env_name": env_name, "env_value": redacted_marker(), "fallback": False},
    )
    return False


def _private_target_warning(*, env_name: str) -> str:
    return (
        f"SSRF private-target guard DISABLED by {env_name}: "
        "caller-supplied URLs may now reach private, loopback, and link-local "
        "addresses, including cloud metadata endpoints. Unset it, or set it to 0, "
        "outside local development."
    )


def _decide_private_targets(context: EgressContext | None = None) -> bool:
    """Read the escape hatch through the app's typed decision, or its env name.

    The injected decision memoizes its own raw-read; the generic path keys on
    the env name and raw value so an unchanged pair skips work.
    """
    ctx = context if context is not None else default_egress_context()
    if ctx.private_target_decision is not None:
        return ctx.private_target_decision()
    env_name = ctx.private_target_env
    raw = os.environ.get(env_name)
    key = (env_name, raw)
    if key not in _PRIVATE_TARGET_CACHE:
        decision = _parse_private_target_env(raw, env_name=env_name)
        _PRIVATE_TARGET_CACHE[key] = decision
        if decision:
            logging.getLogger("safe_url.host_policy").warning(
                _private_target_warning(env_name=env_name),
                extra={"env_name": env_name, "env_value": redacted_marker()},
            )
    return _PRIVATE_TARGET_CACHE[key]


def allow_private_targets(*, context: EgressContext | None = None) -> bool:
    """Memoized read of the private-target escape hatch (inverted default).

    Host verdicts are a pure function of the host and never go stale; the env
    decision memo warns once per distinct value, not per call.
    """
    return _decide_private_targets(context)


def reset_private_target_memo() -> None:
    """Drop the memoized env decision (tests that count parse calls).

    Host verdicts are a pure function of the host and never go stale, so the
    verdict memo deliberately is not touched here.
    """
    _PRIVATE_TARGET_CACHE.clear()


def _reset_host_verdict_memo() -> None:
    """Drop the bounded host-verdict cache; the key omits the ``classify`` identity."""
    _host_is_public.cache_clear()


def _reset() -> None:
    """Drop both memos (registry route, conftest)."""
    reset_private_target_memo()
    _reset_host_verdict_memo()


def _has() -> bool:
    """Whether an env decision is memoized right now."""
    return bool(_PRIVATE_TARGET_CACHE)


process_state.register(__name__, _reset, _has)


@lru_cache(maxsize=8192)
def _host_is_public(host: str, context: EgressContext) -> bool:
    """SSRF verdict for one canonical host under one immutable context.

    The bounded memo caps attacker-influenced host floods from growing memory.
    """
    if host in context.private_hosts:
        return False
    if "%" in host:
        # A zone id is never a routable target: refuse unconditionally rather
        # than trust the stdlib's range answer, which has moved between versions.
        return False
    # A host that is not an address is a name, judged against ``is_public_ip_value``
    # once the resolver answers; only a literal IP in a rejected range is refused.
    return classify(host) in (AddressClass.NOT_AN_ADDRESS, AddressClass.PUBLIC)


def host_egress_reason(host: str, *, context: EgressContext | None = None) -> str | None:
    """Why this host may not be reached, or None when the SSRF guard admits it.

    Separate from ``host_policy_reason``: that asks "on the list?", this "can we leave?".
    The list check runs first, so an unlisted-but-private host answers ``host_not_allowed``.
    """
    ctx = context if context is not None else default_egress_context()
    if allow_private_targets(context=ctx) or _host_is_public(host, ctx):
        return None
    return "private_network_target"


__all__ = [
    "HostPolicy",
    "allow_private_targets",
    "host_egress_reason",
    "host_policy_reason",
    "reset_private_target_memo",
]
