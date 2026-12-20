"""App-token input hygiene: create-github-app-token names the supported input (#2023)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from tests._ci_contract import workflow_files
from tests._walk_primitives import read_file_text
from tests._workflow_documents import jobs, runner_steps, workflow_document
from tests.chokepoint_paths import REPO_ROOT

_LIVE_WORKFLOWS = REPO_ROOT / ".github/workflows"


def _app_token_sites(workflows: Path) -> list[tuple[str, str, dict[str, object]]]:
    return [
        (path.name, name, step)
        for path in workflow_files(workflows)
        for name, job in jobs(workflow_document(path)).items()
        for step in runner_steps(job)
        if "actions/create-github-app-token@" in str(step.get("uses", ""))
    ]


def _app_token_offenders(workflows: Path) -> list[str]:
    """Every token step naming no supported input, and every legacy app-id step."""
    sites = _app_token_sites(workflows)
    offenders = []
    for file, name, step in sites:
        with_block = step.get("with")
        if not isinstance(with_block, dict):
            offenders.append(f"{file} job {name} step {step.get('name')!r} names no client-id")
            continue
        if "client-id" not in with_block:
            offenders.append(f"{file} job {name} step {step.get('name')!r} names no client-id")
        if "app-id" in with_block:
            offenders.append(f"{file} job {name} step {step.get('name')!r} names the legacy app-id input")
    return offenders


def test_every_app_token_step_names_the_supported_client_id() -> None:
    """The live workflows mint tokens through the supported client-id input."""
    sites = _app_token_sites(_LIVE_WORKFLOWS)
    assert sites, "no create-github-app-token step: the rule is vacuous"
    offenders = _app_token_offenders(_LIVE_WORKFLOWS)
    assert not offenders, "\n".join(offenders)


def test_the_live_steps_name_the_client_id_variable() -> None:
    """The token steps read their App identity from the declared variable."""
    text = read_file_text(_LIVE_WORKFLOWS / "release-please.yml")
    assert "client-id: ${{ vars.RELEASE_APP_ID }}" in text
    assert "app-id:" not in text


def _written_probe(tmp_path: Path, body: str) -> Path:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "probe.yml").write_text(body, encoding="utf-8")
    return workflows


@dataclass(frozen=True)
class _ProbeStep:
    """One app-token step's ``with:`` input lines in a planted workflow."""

    with_lines: tuple[str, ...]


def _probe_workflow(step: _ProbeStep) -> str:
    """Build the planted workflow carrying ``step``'s app-token inputs."""
    lines = [
        "name: probe",
        "on: push",
        "jobs:",
        "  token:",
        "    runs-on: ubuntu-24.04",
        "    steps:",
        "      - uses: actions/create-github-app-token@v3",
        "        id: app-token",
        "        with:",
        *step.with_lines,
    ]
    return "\n".join(lines) + "\n"


_LEGACY_PROBE = _ProbeStep(
    (
        "          app-id: ${{ vars.APP_ID }}",
        "          private-key: ${{ secrets.APP_PRIVATE_KEY }}",
    )
)


def test_an_app_token_step_on_the_legacy_input_is_named(tmp_path: Path) -> None:
    """A planted app-id step is refused by name, both directions."""
    offenders = _probe_offenders(tmp_path, _probe_workflow(_LEGACY_PROBE))
    assert offenders, "a planted app-id step was not refused"
    assert any("app-id" in item for item in offenders), offenders
    assert any("client-id" in item for item in offenders), offenders


def _probe_offenders(tmp_path: Path, body: str) -> list[str]:
    return _app_token_offenders(_written_probe(tmp_path, body))


def test_an_app_token_step_with_no_input_at_all_is_named(tmp_path: Path) -> None:
    """A step naming neither input cannot mint a token, so it is refused."""
    offenders = _probe_offenders(
        tmp_path, _probe_workflow(_ProbeStep(("          private-key: ${{ secrets.APP_PRIVATE_KEY }}",)))
    )
    assert any("names no client-id" in item for item in offenders), offenders
