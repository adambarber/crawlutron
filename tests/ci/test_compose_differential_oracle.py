"""Unit rows for the typed Docker Compose differential oracle (#2481)."""

from __future__ import annotations

from datetime import date
from subprocess import CompletedProcess

import pytest

from tests.ci import _compose_differential as cd
from tests.ci._compose_differential import (
    ComposeReply,
    ComposeVersion,
    DifferentialCase,
    UnsupportedComposeVersionError,
    assert_compose_reply,
    compose_expectation,
    live_compose_version,
    parse_version_parts,
    version_expectations,
)
from tests.ci._egress_mounts import ComposeVolumeError, parse_compose_volume


@pytest.mark.parametrize(
    "raw",
    ["5.5.0", "2.38.2", "5.8.1", "1.2.3", "42", "1.2.3.4"],
    ids=["pinned", "runner", "host", "triplet", "single", "quad"],
)
def test_parse_version_parts_accepts_numeric_dotted_versions(raw: str) -> None:
    """Numeric dotted versions parse into integer tuples."""
    assert parse_version_parts(raw) == tuple(int(part) for part in raw.split("."))


@pytest.mark.parametrize(
    "raw",
    ["", "abc", "1.", ".1", "1.2.x", "1.2.3-rc", "v5.5.0", "5..0"],
    ids=[
        "empty",
        "letters",
        "trailing-dot",
        "leading-dot",
        "letter-segment",
        "prerelease",
        "leading-v",
        "empty-segment",
    ],
)
def test_parse_version_parts_refuses_malformed_versions(raw: str) -> None:
    """Malformed versions raise the typed parse error with the exact message."""
    with pytest.raises(cd.ComposeVersionError) as caught:
        parse_version_parts(raw)
    expected = raw.strip() if raw.strip() else raw
    assert str(caught.value) == f"docker compose version {expected!r} is not a numeric dotted release"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("5.5.0", ComposeVersion.PINNED_5_5_0),
        ("2.38.2", ComposeVersion.RUNNER_2_38_2),
        ("5.8.1", ComposeVersion.HOST_5_8_1),
    ],
    ids=["pinned", "runner", "host"],
)
def test_compose_version_parse_supports_listed_releases(raw: str, expected: ComposeVersion) -> None:
    """Listed releases parse into their typed enum members."""
    assert ComposeVersion.parse(raw) is expected


@pytest.mark.parametrize("raw", ["1.2.3", "9.9.9"], ids=["unknown-triplet", "unknown-high"])
def test_compose_version_parse_refuses_unlisted_releases(raw: str) -> None:
    """Unlisted but valid releases refuse with the exact unsupported message."""
    with pytest.raises(UnsupportedComposeVersionError) as caught:
        ComposeVersion.parse(raw)
    assert str(caught.value) == (
        f"docker compose version {raw!r} is not in the differential version-expectation table; "
        "supported releases: 5.5.0, 2.38.2, 5.8.1"
    )


def test_live_compose_version_reads_successful_reply() -> None:
    """A successful version reply parses into the supported release it names."""
    done = CompletedProcess(["docker", "compose", "version", "--short"], 0, "2.38.2\n", "")
    assert live_compose_version(done) is ComposeVersion.RUNNER_2_38_2


def test_live_compose_version_refuses_nonzero_reply() -> None:
    """A failing version command refuses before any differential row runs."""
    done = CompletedProcess(["docker", "compose", "version", "--short"], 1, "", "boom")
    with pytest.raises(cd.ComposeVersionError) as caught:
        live_compose_version(done)
    assert str(caught.value) == "docker compose version --short exited 1: boom"


def test_live_compose_version_refuses_malformed_stdout() -> None:
    """Malformed version output refuses with the typed parse error."""
    done = CompletedProcess(["docker", "compose", "version", "--short"], 0, "nope", "")
    with pytest.raises(cd.ComposeVersionError):
        live_compose_version(done)


def test_live_compose_version_refuses_unlisted_stdout() -> None:
    """Unlisted version output refuses with the exact unsupported message."""
    done = CompletedProcess(["docker", "compose", "version", "--short"], 0, "9.9.9\n", "")
    with pytest.raises(UnsupportedComposeVersionError) as caught:
        live_compose_version(done)
    assert str(caught.value) == (
        "docker compose version '9.9.9' is not in the differential version-expectation table; "
        "supported releases: 5.5.0, 2.38.2, 5.8.1"
    )


def test_live_version_process_delegates_to_run_cmd(monkeypatch: pytest.MonkeyPatch) -> None:
    """The live version read uses the one sanctioned subprocess seam."""
    fake = CompletedProcess(["docker", "compose", "version", "--short"], 0, "5.5.0\n", "")

    def fake_run(cmd: list[str], *, cwd: object = None, **kwargs: object) -> CompletedProcess[str]:
        assert cmd == ["docker", "compose", "version", "--short"]
        return fake

    monkeypatch.setattr(cd, "run_cmd", fake_run)
    assert cd.live_version_process() is fake


def test_version_expectations_cover_every_supported_release() -> None:
    """Every supported release has a measured expectation table."""
    from tests.ci._compose_differential import VERSION_EXPECTATIONS

    assert set(VERSION_EXPECTATIONS) == set(ComposeVersion)


def test_version_expectations_cover_every_differential_case() -> None:
    """Every differential row has an expectation for every supported release."""
    for version in ComposeVersion:
        table = version_expectations(version)
        assert set(table.outcomes) == set(DifferentialCase)


def test_escaped_brace_expectation_branches_by_release() -> None:
    """Compose accepts escaped braces only on the runner release; the parser never does."""
    assert not compose_expectation(ComposeVersion.PINNED_5_5_0, DifferentialCase.ESCAPED_BRACE).accepted
    assert compose_expectation(ComposeVersion.RUNNER_2_38_2, DifferentialCase.ESCAPED_BRACE).accepted
    assert not compose_expectation(ComposeVersion.HOST_5_8_1, DifferentialCase.ESCAPED_BRACE).accepted


def test_brace_colon_refusal_is_identical_for_every_release() -> None:
    """The brace-colon refusal keeps one exact stderr across all releases."""
    expected = compose_expectation(ComposeVersion.PINNED_5_5_0, DifferentialCase.BRACE_COLON)
    for version in ComposeVersion:
        assert compose_expectation(version, DifferentialCase.BRACE_COLON) == expected


@pytest.mark.parametrize("version", list(ComposeVersion), ids=lambda item: item.name)
def test_parser_refusal_runs_for_every_supported_release(version: ComposeVersion) -> None:
    """The parser refuses the escaped-brace spelling for every supported release."""
    with pytest.raises(ComposeVolumeError) as caught:
        parse_compose_volume("./logs:/app/$${X")
    assert str(caught.value) == "compose volume target '/app/$${X' contains an escaped interpolation brace"


def test_assert_compose_reply_accepts_success() -> None:
    """An accepted reply checks the exact empty stderr and JSON-shaped stdout."""
    done = CompletedProcess(["docker", "compose", "config"], 0, '{\n  "services": {}\n}', "")
    reply = ComposeReply(accepted=True, stderr="")
    assert_compose_reply(reply, done)


def test_assert_compose_reply_refuses_exact_streams() -> None:
    """A refused reply checks both exact stdout and stderr."""
    done = CompletedProcess(["docker", "compose", "config"], 1, "", "boom\n")
    reply = ComposeReply(accepted=False, stderr="boom\n", stdout="")
    assert_compose_reply(reply, done)


def test_assert_compose_reply_rejects_wrong_refusal_streams() -> None:
    """Wrong refusal streams red the exact assertion."""
    done = CompletedProcess(["docker", "compose", "config"], 1, "x", "boom\n")
    reply = ComposeReply(accepted=False, stderr="boom\n", stdout="")
    with pytest.raises(AssertionError):
        assert_compose_reply(reply, done)


def test_version_evidence_records_date_and_source() -> None:
    """Each supported release carries dated, non-empty measurement evidence."""
    for version in ComposeVersion:
        evidence = version_expectations(version).evidence
        assert isinstance(evidence.observed_on, date)
        assert evidence.source


def _patch_live_version(monkeypatch: pytest.MonkeyPatch, output: str) -> tuple[object, object]:
    """Patch the live version reader and return the differential module."""
    import tests.ci._compose_differential as compose_differential
    import tests.ci.test_compose_volume_differential as differential

    fake = CompletedProcess(["docker", "compose", "version", "--short"], 0, output, "")
    monkeypatch.setattr(compose_differential, "live_version_process", lambda: fake)
    return compose_differential, differential


def test_module_scoped_fixture_refuses_unlisted_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The module-scoped fixture refuses an unlisted release before any row runs."""
    _patch_live_version(monkeypatch, "9.9.9\n")
    import tests.ci.test_compose_volume_differential as differential

    with pytest.raises(UnsupportedComposeVersionError):
        differential._load_live_compose_version()


def test_module_scoped_fixture_accepts_a_supported_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The module-scoped fixture returns the supported release it reads."""
    _patch_live_version(monkeypatch, "5.8.1\n")
    import tests.ci.test_compose_volume_differential as differential

    assert differential._load_live_compose_version() is ComposeVersion.HOST_5_8_1


def test_assert_parser_refusal_rejects_a_non_refusing_spelling() -> None:
    """The parser-refusal assertion cannot be skipped or no-opped."""
    from _pytest.outcomes import Failed

    from tests.ci._compose_differential import _assert_parser_refusal

    with pytest.raises(Failed):
        _assert_parser_refusal("./logs:/app/logs", "nope")
