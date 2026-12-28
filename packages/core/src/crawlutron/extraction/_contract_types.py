"""Contract result types (leaf module, no cross-imports)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ContractViolation:
    """One JSON-pointer violation with an exact path and message."""

    path: str
    message: str


@dataclass(frozen=True)
class ContractBlock:
    """One contract's per-result block: data, citations, validation."""

    data: dict[str, object]
    citations: dict[str, list[dict[str, str]]]
    validation: dict[str, object]
