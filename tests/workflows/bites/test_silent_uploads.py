"""Every silent-upload token is named file:line by the no-silent-uploads rule."""

from __future__ import annotations

import pytest

from tests.workflows._model import Step, parent_workflow
from tests.workflows._rules import no_silent_uploads
from tests.workflows.bites._assertions import assert_rule_names_the_injected_violation
from tests.workflows.bites._workflow_fixture import (
    FIELD_ALIASES,
    SAMPLE_JOB,
    mutate_sample,
    step_with,
)

_CODECOV = "codecov/codecov-action@" + "a" * 40
_LOOKALIKE = "evil-codecov/codecov-action@" + "b" * 40


def _codecov_render(**changes: object) -> Step:
    raw = {
        "uses": _CODECOV,
        "name": "Upload coverage XML to Codecov",
        "line": 9,
        "with": {"fail_ci_if_error": True, "files": "coverage_reports/coverage.xml"},
    }
    for key, value in changes.items():
        raw[FIELD_ALIASES.get(key, key)] = value
    if "uses" in changes:
        raw["uses"] = changes["uses"]
    return Step.create(raw)


@pytest.mark.parametrize(
    ("broken",),
    [
        (mutate_sample(steps=(step_with(with_={"fail_ci_if_error": False}),)),),
        (mutate_sample(steps=(step_with(with_={"if-no-files-found": "warn"}),)),),
        (
            mutate_sample(
                steps=(
                    step_with(
                        uses="actions/download-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9",
                        if_="${{ always() && needs.changes.outputs.browser == 'true' }}",
                    ),
                )
            ),
        ),
    ],
)
def test_a_silent_upload_token_is_named(broken) -> None:
    assert_rule_names_the_injected_violation(no_silent_uploads, broken)


def test_a_fail_ci_if_error_true_step_is_clean() -> None:
    clean = mutate_sample(steps=(step_with(with_={"fail_ci_if_error": True}),))
    assert not list(no_silent_uploads(parent_workflow(clean), clean))


def test_an_if_no_files_found_error_step_is_clean() -> None:
    clean = mutate_sample(steps=(step_with(with_={"if-no-files-found": "error"}),))
    assert not list(no_silent_uploads(parent_workflow(clean), clean))


def test_a_download_gated_on_producer_result_is_clean() -> None:
    clean = mutate_sample(
        steps=(
            step_with(
                uses="actions/download-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9",
                if_="${{ always() && needs.test-browser.result != 'skipped' }}",
            ),
        )
    )
    assert not list(no_silent_uploads(parent_workflow(clean), clean))


def test_codecov_with_fail_ci_if_error_false_is_clean() -> None:
    clean = SAMPLE_JOB.model_copy(update={"steps": (_codecov_render(with_={"fail_ci_if_error": False}),)})
    assert not list(no_silent_uploads(parent_workflow(clean), clean))


def test_non_codecov_with_fail_ci_if_error_false_reds_file_line() -> None:
    broken = mutate_sample(steps=(step_with(with_={"fail_ci_if_error": False}),))
    assert_rule_names_the_injected_violation(no_silent_uploads, broken, str(broken.steps[0].line))


def test_lookalike_codecov_with_fail_ci_if_error_false_reds() -> None:
    clean = SAMPLE_JOB.model_copy(
        update={"steps": (_codecov_render(uses=_LOOKALIKE, with_={"fail_ci_if_error": False}),)}
    )
    assert_rule_names_the_injected_violation(no_silent_uploads, clean, "9")


def test_codecov_with_if_no_files_found_warn_reds() -> None:
    clean = SAMPLE_JOB.model_copy(
        update={"steps": (_codecov_render(with_={"fail_ci_if_error": True, "if_no_files_found": "warn"}),)}
    )
    assert_rule_names_the_injected_violation(no_silent_uploads, clean, "9")
