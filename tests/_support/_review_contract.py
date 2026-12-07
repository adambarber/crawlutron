"""Typed contract for the advisory review scripts, on the declared test support surface."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Annotated, Final, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    field_validator,
)

VERDICTS: Final[frozenset[str]] = frozenset({"APPROVE", "REQUEST_CHANGES"})
SEVERITIES: Final[frozenset[str]] = frozenset({"P0", "P1", "P2", "P3"})
CONFIDENCES: Final[frozenset[str]] = frozenset({"High", "Medium", "Low"})

_STRICT = ConfigDict(extra="forbid", strict=True, frozen=True)


def _refuse_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("must be a non-empty string")
    return value


NonEmptyStr = Annotated[str, Field(min_length=1), AfterValidator(_refuse_blank)]
CommitSha = Annotated[str, StringConstraints(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
NonNegativeInt = Annotated[int, Field(ge=0)]
PositiveLine = Annotated[int, Field(ge=1)]


def _member_of(value: str, allowed: frozenset[str], label: str) -> str:
    if value not in allowed:
        raise ValueError(f"invalid {label}: {value}")
    return value


class ProbeResultRecord(BaseModel):
    """One probe's recorded evidence, written by the probes job."""

    model_config = _STRICT

    name: NonEmptyStr
    argv: list[str]
    exit_code: int
    duration_ms: NonNegativeInt
    stdout_path: NonEmptyStr
    stderr_path: NonEmptyStr
    stdout_sha256: Sha256
    stderr_sha256: Sha256


def probe_exit_code(record: ProbeResultRecord) -> int:
    return record.exit_code


class StructuralDiffData(BaseModel):
    """The data envelope of the structural-diff probe."""

    model_config = _STRICT

    base_sha: CommitSha
    head_sha: CommitSha
    changed_files: list[str]
    diff: str


class GateOutcome(BaseModel):
    """One CI job's reported conclusion and status."""

    model_config = _STRICT

    conclusion: str | None
    status: str | None


class CiGatesData(BaseModel):
    """The data envelope of the ci-gates probe."""

    model_config = _STRICT

    run_id: Annotated[str, StringConstraints(pattern=r"^[0-9]+$")]
    gates: dict[str, GateOutcome]


class InvariantsData(BaseModel):
    """The data envelope of the invariants probe."""

    model_config = _STRICT

    passed: bool
    tests: list[str]


class StructuralDiffArtifact(BaseModel):
    """The structural-diff probe artifact, tagged by its name."""

    model_config = _STRICT

    name: Literal["structural-diff"]
    result: ProbeResultRecord
    data: StructuralDiffData


class CiGatesArtifact(BaseModel):
    """The ci-gates probe artifact, tagged by its name."""

    model_config = _STRICT

    name: Literal["ci-gates"]
    result: ProbeResultRecord
    data: CiGatesData


class InvariantsArtifact(BaseModel):
    """The invariants probe artifact, tagged by its name."""

    model_config = _STRICT

    name: Literal["invariants"]
    result: ProbeResultRecord
    data: InvariantsData


type ProbeArtifact = Annotated[
    StructuralDiffArtifact | CiGatesArtifact | InvariantsArtifact,
    Field(discriminator="name"),
]
PROBE_ARTIFACT_ADAPTER: Final[TypeAdapter[ProbeArtifact]] = TypeAdapter(ProbeArtifact)


def structural_changed_files(artifact: ProbeArtifact | None) -> tuple[str, ...]:
    """Read the changed-file list from a structural-diff artifact, else nothing."""
    if not isinstance(artifact, StructuralDiffArtifact):
        return ()
    return tuple(artifact.data.changed_files)


class VerdictFinding(BaseModel):
    """One source-grounded review finding."""

    model_config = _STRICT

    file: NonEmptyStr
    line: PositiveLine
    severity: str
    rule: NonEmptyStr
    rationale: NonEmptyStr
    confidence: str

    @field_validator("file")
    @classmethod
    def _repository_relative(cls, value: str) -> str:
        path = PurePosixPath(value)
        if path.is_absolute() or not path.parts or ".." in path.parts or "\\" in value:
            raise ValueError("finding file must be a repository-relative path")
        return value

    @field_validator("severity")
    @classmethod
    def _known_severity(cls, value: str) -> str:
        return _member_of(value, SEVERITIES, "severity")

    @field_validator("confidence")
    @classmethod
    def _known_confidence(cls, value: str) -> str:
        return _member_of(value, CONFIDENCES, "confidence")


class Verdict(BaseModel):
    """A validated automated-review verdict."""

    model_config = _STRICT

    verdict: str
    findings: list[VerdictFinding]
    summary: NonEmptyStr

    @field_validator("verdict")
    @classmethod
    def _known_verdict(cls, value: str) -> str:
        return _member_of(value, VERDICTS, "verdict value")


@dataclass(frozen=True, slots=True)
class AgentDefinition:
    """One review agent's model, prompt, probes, and severity threshold."""

    name: str
    model: str
    prompt: str
    probes: tuple[str, ...]
    severity_threshold: str


@dataclass(frozen=True, slots=True)
class ProbeDefinition:
    """One allowlisted probe command and its description."""

    name: str
    command: str
    description: str


@dataclass(frozen=True, slots=True)
class RoutingRule:
    """A path or label rule that selects a registered agent."""

    selector: str
    agent: str


@dataclass(frozen=True, slots=True)
class ReviewRegistry:
    """The complete review policy loaded from one TOML registry."""

    default_agent: str
    agents: dict[str, AgentDefinition]
    probes: dict[str, ProbeDefinition]
    path_rules: tuple[RoutingRule, ...]
    label_rules: tuple[RoutingRule, ...]
