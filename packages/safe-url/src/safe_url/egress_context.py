"""Deployment vocabulary injected by the app; the library keeps no app literals.

The vocabulary is configuration installed once at the library boundary, not per-test state.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

DEFAULT_PRIVATE_TARGET_ENV = "SAFE_URL_ALLOW_PRIVATE_TARGETS"


def _normalize_private_host(raw: str) -> str:
    host = raw.strip().lower().rstrip(".")
    return host[1:-1] if host.startswith("[") and host.endswith("]") else host


@dataclass(frozen=True)
class EgressContext:
    """Private hosts, env name, and optional decision supplied by the embedder."""

    private_hosts: tuple[str, ...] = ("localhost",)
    private_target_env: str = DEFAULT_PRIVATE_TARGET_ENV
    private_target_decision: Callable[[], bool] | None = None

    def __post_init__(self) -> None:
        hosts: list[str] = []
        for raw in self.private_hosts:
            host = _normalize_private_host(raw)
            if host and host not in hosts:
                hosts.append(host)
        object.__setattr__(self, "private_hosts", tuple(hosts))


# The library default context, captured at import time before any app configures it.
_LIBRARY_DEFAULT_CONTEXT = EgressContext()

# The installed context, initially the library default. Installation is configuration,
# so it is deliberately NOT registered with the process-state family.
_DEFAULT_CONTEXT = _LIBRARY_DEFAULT_CONTEXT


def default_egress_context() -> EgressContext:
    """The context installed by the embedding app, or the library default."""
    return _DEFAULT_CONTEXT


def configure_egress_context(context: EgressContext) -> None:
    """Install one immutable context for the whole library; it survives every sweep."""
    global _DEFAULT_CONTEXT
    _DEFAULT_CONTEXT = context


__all__ = [
    "DEFAULT_PRIVATE_TARGET_ENV",
    "EgressContext",
    "configure_egress_context",
    "default_egress_context",
]
