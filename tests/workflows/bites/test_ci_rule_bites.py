"""CI rule bites: every CI rule fails on its injected violation."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from tests.workflows._cache_keys import CACHE_ENDPOINTS, find_unrendered_cache_keys
from tests.workflows._model import Job, Step, workflow
from tests.workflows._policy import RuleId
from tests.workflows._rules import (
    ci_actionlint_hook,
    ci_browser_browserforge_dataset,
    ci_browser_marker_selection,
    ci_bytecode_compileall,
    ci_coverage_distinct_junit_paths,
    ci_coverage_download_artifacts,
    ci_coverage_if_always,
    ci_coverage_junit_upload,
    ci_coverage_needs,
    ci_coverage_single_artifact,
    ci_coverage_upload_hidden,
    ci_coverage_uploads_coverage_xml,
    ci_dependency_review_checkout,
    ci_dependency_review_refs,
    ci_gate_jobs_start_from_prepare,
    ci_real_pbkdf2_door,
    ci_release_gated_on_ci,
    ci_secret_scan_fetch_depth,
)
from tests.workflows.bites._assertions import assert_rule_names_the_injected_violation


def _job_from(stem: str, key: str) -> Job:
    return workflow(stem).jobs[key]


def _mapped_steps(job: Job, edit: Callable[[Step], Step]) -> Job:
    return job.model_copy(update={"steps": tuple(edit(step) for step in job.steps)})


def _kept_steps(job: Job, keep: Callable[[Step], bool]) -> Job:
    return job.model_copy(update={"steps": tuple(step for step in job.steps if keep(step))})


def _updated_steps(job: Job, matches: Callable[[Step], bool], **updates: object) -> Job:
    return _mapped_steps(job, lambda step: step.model_copy(update=updates) if matches(step) else step)


def _updated_with(job: Job, matches: Callable[[Step], bool], **with_updates: object) -> Job:
    def edit(step: Step) -> Step:
        if not matches(step):
            return step
        return step.model_copy(update={"with_": {**step.with_, **with_updates}})

    return _mapped_steps(job, edit)


def _uses_containing(needle: str) -> Callable[[Step], bool]:
    return lambda step: bool(step.uses and needle in step.uses)


def _run_containing(needle: str) -> Callable[[Step], bool]:
    return lambda step: bool(step.run and needle in step.run)


def _ci_secret_scan() -> Job:
    return _job_from("ci", "secret-scan")


def _ci_dep_review() -> Job:
    return _job_from("ci", "dependency-review")


def _ci_real_pbkdf2() -> Job:
    return _job_from("ci", "real-pbkdf2")


def _ci_actionlint() -> Job:
    return _job_from("ci", "actionlint")


def _ci_test_browser() -> Job:
    return _job_from("ci", "test-browser")


def _ci_battery() -> Job:
    return _job_from("ci", "battery")


def _ci_coverage() -> Job:
    return _job_from("ci", "coverage")


@pytest.mark.parametrize(
    ("rule", "broken"),
    [
        (
            ci_secret_scan_fetch_depth,
            _updated_with(
                _ci_secret_scan(),
                lambda step: bool(step.uses and step.uses.startswith("actions/checkout@")),
                **{"fetch-depth": "1"},
            ),
        ),
        (
            ci_dependency_review_checkout,
            _kept_steps(
                _ci_dep_review(), lambda step: not (step.uses and step.uses.startswith("actions/checkout@"))
            ),
        ),
        (
            ci_dependency_review_refs,
            _updated_with(
                _ci_dep_review(),
                lambda step: bool(step.uses and "dependency-review-action@" in step.uses),
                **{"base-ref": "refs/heads/main"},
            ),
        ),
        (
            ci_real_pbkdf2_door,
            _updated_steps(
                _ci_real_pbkdf2(),
                lambda step: bool(step.uses and "run-tests" in step.uses),
                if_="${{ false }}",
            ),
        ),
        (
            ci_real_pbkdf2_door,
            _ci_real_pbkdf2().model_copy(update={"if_": "${{ github.event_name == 'push' }}"}),
        ),
        (
            ci_real_pbkdf2_door,
            _updated_steps(
                _ci_coverage(),
                lambda step: bool(step.name and str(step.name).startswith("Download real-pbkdf2")),
                if_="${{ always() && needs.changes.outputs.image == 'true' }}",
            ),
        ),
        (
            ci_actionlint_hook,
            _updated_steps(
                _ci_actionlint(),
                _run_containing(".venv/bin/pre-commit run actionlint --all-files"),
                run="",
            ),
        ),
        *[
            (
                ci_browser_marker_selection,
                _updated_with(_ci_test_browser(), _uses_containing("run-tests"), **with_update),
            )
            for with_update in (
                {"marker": "not (browser or slow or real_pbkdf2)"},
                {"browser": "false"},
            )
        ],
        (
            ci_bytecode_compileall,
            _updated_steps(_ci_battery(), _run_containing("compileall"), run=""),
        ),
        (
            ci_coverage_needs,
            _ci_coverage().model_copy(update={"needs": ("battery",)}),
        ),
        (
            ci_coverage_if_always,
            _ci_coverage().model_copy(update={"if_": "${{ false }}"}),
        ),
        (
            ci_coverage_download_artifacts,
            _kept_steps(_ci_coverage(), lambda step: not (step.uses and "download-artifact" in step.uses)),
        ),
        (
            ci_coverage_upload_hidden,
            _updated_steps(
                _ci_battery(),
                lambda step: bool(
                    step.uses
                    and "upload-artifact" in step.uses
                    and str(step.with_.get("path", "")) == ".coverage*"
                ),
                with_={"path": ".coverage*", "include-hidden-files": False},
            ),
        ),
        (
            ci_coverage_junit_upload,
            _kept_steps(
                _ci_battery(),
                lambda step: (
                    not (
                        step.uses
                        and "upload-artifact" in step.uses
                        and "junit" in str(step.with_.get("name", "")).lower()
                    )
                ),
            ),
        ),
        (
            ci_coverage_distinct_junit_paths,
            _updated_with(
                _ci_coverage(),
                lambda step: bool(
                    step.uses
                    and "download-artifact" in step.uses
                    and "junit" in str(step.with_.get("name", "")).lower()
                ),
                path="junit/shared",
            ),
        ),
        (
            ci_coverage_uploads_coverage_xml,
            _kept_steps(
                _ci_coverage(),
                lambda step: (
                    not (
                        step.uses
                        and "codecov" in str(step.uses)
                        and "coverage.xml" in str(step.with_.get("files", ""))
                    )
                ),
            ),
        ),
        (
            ci_coverage_single_artifact,
            _ci_coverage().model_copy(
                update={
                    "steps": tuple(
                        list(_ci_coverage().steps)
                        + [
                            step.model_copy(update={"name": "Extra artifact"})
                            for step in _ci_coverage().steps
                            if step.uses and "upload-artifact" in step.uses
                        ][:1]
                    )
                }
            ),
        ),
        (
            ci_coverage_single_artifact,
            _updated_steps(_ci_coverage(), _uses_containing("upload-artifact"), if_="${{ always() }}"),
        ),
        *[
            (
                ci_coverage_single_artifact,
                _updated_with(_ci_coverage(), _uses_containing("upload-artifact"), **with_update),
            )
            for with_update in (
                {"name": "coverage"},
                {"path": "elsewhere/"},
                {"path": "coverage_reports_evil/"},
            )
        ],
        (
            ci_gate_jobs_start_from_prepare,
            _kept_steps(
                _job_from("ci", "ruff"),
                lambda step: not (step.uses and str(step.uses).startswith("$/.github/actions/prepare")),
            ),
        ),
    ],
)
def test_ci_rule_names_the_injected_violation(rule, broken) -> None:
    assert_rule_names_the_injected_violation(rule, broken)


def test_release_gating_names_a_publish_job_detached_from_ci() -> None:
    """A publish job whose needs no longer reach ci is reported by name."""
    release = workflow("release")
    broken = release.model_copy(
        update={
            "jobs": {
                key: (value.model_copy(update={"needs": ("released",)}) if key == "publish-build" else value)
                for key, value in release.jobs.items()
            }
        }
    )
    findings = list(ci_release_gated_on_ci(broken))
    assert findings
    assert all(item.rule is RuleId.CI_RELEASE_GATED_ON_CI for item in findings)
    assert "publish-build" in {item.job for item in findings}
    assert all(release.path.name in item.message for item in findings)


def test_the_old_missing_dollar_cache_key_is_named_at_its_line(tmp_path, monkeypatch) -> None:
    ghost = tmp_path / "ghost.yml"
    _ghost_cache(ghost, "actions/cache@", _UNRENDERED_KEY)
    expected = next(i for i, line in enumerate(ghost.read_text().splitlines(), 1) if "key: camoucat" in line)
    monkeypatch.setattr("tests.workflows._cache_keys.cache_documents", lambda: (ghost,))
    findings = list(find_unrendered_cache_keys())
    assert any(item.line == expected and ghost.name in item.message for item in findings), findings
    assert all(item.rule is RuleId.CACHE_KEY_ADMISSION for item in findings)


_COMPOSITE_WITHOUT_BROWSERFORGE = "runs:\n  using: composite\n  steps:\n    - run: echo ready\n"
_COMPOSITE_WITH_BROWSERFORGE = (
    "runs:\n  using: composite\n  steps:\n    - run: .venv/bin/python -c "
    '"from camoucore.browserforge_model import ensure_browserforge_data; ensure_browserforge_data()"\n'
)


def test_a_door_action_without_the_browserforge_check_is_named(tmp_path, monkeypatch) -> None:
    """Deleting the BrowserForge check from the door action reds, naming the action file."""
    action = tmp_path / "action.yml"
    action.write_text(_COMPOSITE_WITHOUT_BROWSERFORGE, encoding="utf-8")
    monkeypatch.setattr("tests.workflows._ci_rules._door_action_path", lambda _uses: action)
    findings = list(ci_browser_browserforge_dataset(workflow("ci"), _ci_test_browser()))
    assert findings
    assert findings[0].rule is RuleId.CI_BROWSER_BROWSERFORGE_DATASET
    assert "action.yml" in findings[0].message


def test_a_door_action_with_the_browserforge_check_is_quiet(tmp_path, monkeypatch) -> None:
    """The same action with the BrowserForge check present is accepted."""
    action = tmp_path / "action.yml"
    action.write_text(_COMPOSITE_WITH_BROWSERFORGE, encoding="utf-8")
    monkeypatch.setattr("tests.workflows._ci_rules._door_action_path", lambda _uses: action)
    assert not list(ci_browser_browserforge_dataset(workflow("ci"), _ci_test_browser()))


def test_a_remote_door_is_refused_rather_than_assumed_clean(tmp_path, monkeypatch) -> None:
    """A door that is not the local composite action cannot be verified."""
    monkeypatch.setattr("tests.workflows._ci_rules._door_action_path", lambda _uses: None)
    findings = list(ci_browser_browserforge_dataset(workflow("ci"), _ci_test_browser()))
    assert findings
    assert "local composite action" in findings[0].message


_CACHE_ENDPOINTS_PINNED = ("actions/cache@", "actions/cache/restore@", "actions/cache/save@")
_UNRENDERED_KEY = "camoucat-${{ runner.os }}-{{ hashFiles('pyproject.toml') }}"
_RENDERED_KEY = "camoucat-${{ runner.os }}-${{ steps.browser-asset.outputs.digest }}"


def _ghost_cache(path, endpoint: str, key: str) -> None:
    path.write_text(
        "name: Ghost\non: push\njobs:\n  j:\n    runs-on: ubuntu-24.04\n"
        f"    steps:\n      - uses: {endpoint}" + "a" * 40 + "\n"
        f"        with:\n          key: {key}\n",
        encoding="utf-8",
    )


@pytest.mark.parametrize("endpoint", _CACHE_ENDPOINTS_PINNED)
def test_an_unrendered_key_is_refused_on_every_cache_endpoint(tmp_path, monkeypatch, endpoint: str) -> None:
    """A restore-only or save-only step is validated exactly like a combined cache step."""
    assert endpoint in CACHE_ENDPOINTS, "the endpoint declaration must cover this pinned endpoint"
    ghost = tmp_path / "ghost.yml"
    _ghost_cache(ghost, endpoint, _UNRENDERED_KEY)
    monkeypatch.setattr("tests.workflows._cache_keys.cache_documents", lambda: (ghost,))
    findings = list(find_unrendered_cache_keys())
    assert any("malformed cache expression in key" in f.message for f in findings), findings
    assert all(item.rule is RuleId.CACHE_KEY_ADMISSION for item in findings)


@pytest.mark.parametrize("endpoint", _CACHE_ENDPOINTS_PINNED)
def test_a_rendered_key_is_quiet_on_every_cache_endpoint(tmp_path, monkeypatch, endpoint: str) -> None:
    """The same endpoint with a rendered key stays quiet, so the rule is not blanket."""
    ghost = tmp_path / "ghost.yml"
    _ghost_cache(ghost, endpoint, _RENDERED_KEY)
    monkeypatch.setattr("tests.workflows._cache_keys.cache_documents", lambda: (ghost,))
    assert not list(find_unrendered_cache_keys())
