"""Admitted policy surface for the Makefile contract suite.

The shared AdmissionPolicy governs waiver admission; this suite admits none,
so only the rule ids its findings name are declared here.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class RuleId(StrEnum):
    MAKEFILE_HOOK_IDS_RESOLVE = "makefile-hook-ids-resolve"
    MAKEFILE_NO_GATE_RESTATED = "makefile-no-gate-restated"
    CI_REQUIRED_AGGREGATE = "ci-required-aggregate"
    JSCPD_SINGLE_HOOK = "jscpd-single-hook"


@dataclass(frozen=True)
class Finding:
    rule: RuleId
    target: str
    line: int
    message: str
