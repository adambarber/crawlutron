"""Typed Docker Compose release oracle for the pre-interpolation volume differential (#2481)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from enum import Enum, IntEnum
from subprocess import CompletedProcess

import pytest

from tests._subprocess_helpers import run_cmd
from tests.chokepoint_paths import REPO_ROOT
from tests.ci._egress_mounts import (
    ComposeVolumeError,
    parse_compose_volume,
)

_DIGITS = "0123456789"


class ComposeVersionError(ValueError):
    """A Docker Compose version string is not a numeric dotted release."""


class UnsupportedComposeVersionError(ValueError):
    """A Docker Compose release has no differential expectation-table entry."""


class ComposeVersion(Enum):
    """Docker Compose releases carrying measured differential expectations."""

    PINNED_5_5_0 = (5, 5, 0)
    RUNNER_2_38_2 = (2, 38, 2)
    HOST_5_8_1 = (5, 8, 1)

    @property
    def parts(self) -> tuple[int, ...]:
        """The integer version tuple behind this release."""
        return self.value

    @property
    def text(self) -> str:
        """The dotted release spelling derived from ``parts``."""
        return ".".join(str(part) for part in self.parts)

    def __str__(self) -> str:
        return self.text

    @classmethod
    def parse(cls, raw: str) -> ComposeVersion:
        """Parse one live version into a supported release or refuse it by name."""
        parts = parse_version_parts(raw)
        try:
            return cls(parts)
        except ValueError:
            supported = ", ".join(member.text for member in cls)
            raise UnsupportedComposeVersionError(
                f"docker compose version {raw.strip()!r} is not in the differential "
                f"version-expectation table; supported releases: {supported}"
            ) from None


class DifferentialCase(IntEnum):
    """One differential row whose Compose outcome may vary by release."""

    ALIASES = 1
    OVERRIDE = 2
    BRACE_COLON = 3
    ESCAPED_BRACE = 4
    UNKNOWN_OPTION = 5
    TRAILING_EMPTY_OPTION = 6
    EMPTY_OPTION = 7
    DRIVE_RELATIVE = 8
    SINGLE_LETTER_BIND = 9
    LITERAL_DOLLARS = 10


@dataclass(frozen=True)
class ComposeReply:
    """The exact streams a Compose release emits for one differential row."""

    accepted: bool
    stderr: str
    stdout: str | None = None


@dataclass(frozen=True)
class VersionEvidence:
    """Where and when one release's expectations were measured."""

    observed_on: date
    source: str


@dataclass(frozen=True)
class VersionTable:
    """One release's measured differential expectations and their evidence."""

    evidence: VersionEvidence
    outcomes: Mapping[DifferentialCase, ComposeReply]


def parse_version_parts(raw: str) -> tuple[int, ...]:
    """Parse one dotted version string into its integer parts."""
    text = raw.strip()
    if not text:
        raise ComposeVersionError(f"docker compose version {raw!r} is not a numeric dotted release")
    segments = text.split(".")
    if any(not segment or any(char not in _DIGITS for char in segment) for segment in segments):
        raise ComposeVersionError(f"docker compose version {text!r} is not a numeric dotted release")
    return tuple(int(segment) for segment in segments)


def live_compose_version(done: CompletedProcess[str]) -> ComposeVersion:
    """Parse one ``docker compose version --short`` reply into a supported release."""
    if done.returncode != 0:
        raise ComposeVersionError(
            f"docker compose version --short exited {done.returncode}: {done.stderr.strip() or '<no output>'}"
        )
    return ComposeVersion.parse(done.stdout)


def live_version_process() -> CompletedProcess[str]:
    """Run the one sanctioned live Docker Compose version read."""
    return run_cmd(["docker", "compose", "version", "--short"], cwd=REPO_ROOT)


def assert_compose_reply(reply: ComposeReply, done: CompletedProcess[str]) -> None:
    """Assert one Compose reply against its version-specific expectation."""
    if reply.accepted:
        assert done.returncode == 0, done.stdout
        assert done.stderr == reply.stderr, done.stdout
        if done.stdout.strip():
            assert done.stdout.lstrip().startswith("{"), done.stdout
    else:
        assert done.returncode != 0, done.stdout
        if reply.stdout is not None:
            assert done.stdout == reply.stdout, done.stderr
        assert done.stderr == reply.stderr, done.stdout


_UNREFUSED_STDERR = 'service "app" refers to undefined volume localhost: invalid compose project\n'
_ESCAPED_BRACE_STDERR = "service volume services.app.volumes.[0] is missing a mount target\n"
_ACCEPTED = ComposeReply(accepted=True, stderr="")


def _outcomes(escaped_brace_refused: bool) -> Mapping[DifferentialCase, ComposeReply]:
    """One release's outcomes; only the escaped-brace refusal varies by release."""
    escaped = ComposeReply(False, _ESCAPED_BRACE_STDERR, "") if escaped_brace_refused else _ACCEPTED
    return {
        DifferentialCase.ALIASES: _ACCEPTED,
        DifferentialCase.OVERRIDE: _ACCEPTED,
        DifferentialCase.BRACE_COLON: ComposeReply(False, _UNREFUSED_STDERR, ""),
        DifferentialCase.ESCAPED_BRACE: escaped,
        DifferentialCase.UNKNOWN_OPTION: _ACCEPTED,
        DifferentialCase.TRAILING_EMPTY_OPTION: _ACCEPTED,
        DifferentialCase.EMPTY_OPTION: _ACCEPTED,
        DifferentialCase.DRIVE_RELATIVE: _ACCEPTED,
        DifferentialCase.SINGLE_LETTER_BIND: _ACCEPTED,
        DifferentialCase.LITERAL_DOLLARS: _ACCEPTED,
    }


_VERSION_TABLES: dict[ComposeVersion, VersionTable] = {
    ComposeVersion.PINNED_5_5_0: VersionTable(
        evidence=VersionEvidence(
            observed_on=date(2026, 12, 21),
            source="pinned Compose release; issue #2481 triage run 50776031904",
        ),
        outcomes=_outcomes(True),
    ),
    ComposeVersion.RUNNER_2_38_2: VersionTable(
        evidence=VersionEvidence(
            observed_on=date(2026, 12, 27),
            source="Nightly run 52090269769 on main d7aefc295: runner Docker Compose 2.38.2",
        ),
        outcomes=_outcomes(False),
    ),
    ComposeVersion.HOST_5_8_1: VersionTable(
        evidence=VersionEvidence(
            observed_on=date(2026, 12, 27),
            source="local host Docker Compose 5.8.1 measured by .scratch/2481-probe.py",
        ),
        outcomes=_outcomes(True),
    ),
}

VERSION_EXPECTATIONS: Mapping[ComposeVersion, VersionTable] = _VERSION_TABLES


def version_expectations(version: ComposeVersion) -> VersionTable:
    """Return the measured differential expectations for one supported release."""
    table = _VERSION_TABLES.get(version)
    if table is None:
        raise UnsupportedComposeVersionError(f"no differential expectation table for {version}")
    return table


def compose_expectation(version: ComposeVersion, case: DifferentialCase) -> ComposeReply:
    """Return one version-specific differential expectation."""
    return version_expectations(version).outcomes[case]


def _assert_parser_refusal(spec: str, expected: str) -> None:
    """Assert that the pre-interpolation parser refuses one spelling by name."""
    with pytest.raises(ComposeVolumeError) as caught:
        parse_compose_volume(spec)
    assert str(caught.value) == expected
