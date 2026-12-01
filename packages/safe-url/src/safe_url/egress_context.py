"""Deployment vocabulary injected by the app; the library keeps no app literals."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import safe_url.process_state as process_state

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

# The current context, initially the library default.
_DEFAULT_CONTEXT = _LIBRARY_DEFAULT_CONTEXT


def default_egress_context() -> EgressContext:
    """The context installed by the embedding app, or the library default."""
    return _DEFAULT_CONTEXT


def configure_egress_context(context: EgressContext) -> None:
    """Install one immutable context for the whole library."""
    global _DEFAULT_CONTEXT
    _DEFAULT_CONTEXT = context


def _reset_egress_context() -> None:
    """Restore the library default context (no injected decision)."""
    global _DEFAULT_CONTEXT
    _DEFAULT_CONTEXT = _LIBRARY_DEFAULT_CONTEXT


def _has_egress_context_state() -> bool:
    """Whether an injected context (non-library-default) is currently installed."""
    return _DEFAULT_CONTEXT is not _LIBRARY_DEFAULT_CONTEXT


process_state.register(__name__, _reset_egress_context, _has_egress_context_state)


__all__ = [
    "DEFAULT_PRIVATE_TARGET_ENV",
    "EgressContext",
    "configure_egress_context",
    "default_egress_context",
]
