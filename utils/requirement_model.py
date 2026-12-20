"""Typed requirement records for internal pin parsing."""

from __future__ import annotations

import enum
from dataclasses import dataclass


class RequirementOperator(enum.Enum):
    """The two internal-pin operators the release render rewrites."""

    GE = ">="
    EQ = "=="


@dataclass(frozen=True)
class Requirement:
    """One parsed internal pin in a requirement string."""

    name: str
    operator: RequirementOperator
    version: str
    version_start: int
    version_end: int
