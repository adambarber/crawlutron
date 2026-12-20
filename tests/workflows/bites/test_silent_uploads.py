"""Every silent-upload token is named file:line by the no-silent-uploads rule."""

from __future__ import annotations

import pytest

from tests.workflows._model import Step, parent_workflow
from tests.workflows._rules import is_pinned_codecov_action, no_silent_uploads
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


@pytest.mark.parametrize(
    "uses",
    [
        "codecov/codecov-action@" + "A" * 40,
        "codecov/codecov-action@" + "a" * 39,
        "codecov/codecov-action@" + "a" * 41,
        "codecov/codecov-action@" + "a" * 39 + "g",
        "codecov/codecov-action@",
        "codecov/codecov-action",
        None,
    ],
    ids=["uppercase", "short", "long", "nonhex", "empty-ref", "no-ref", "absent"],
)
def test_an_unpinned_codecov_ref_is_not_a_silent_upload_carve_out(uses: object) -> None:
    """Mutants: dropping length, hex-alphabet, action or separator checks admits each spelling."""
    assert is_pinned_codecov_action(uses) is False


def test_a_pinned_codecov_ref_is_admitted() -> None:
    """Quiet counterpart: the lowercase 40-hex Codecov action is the one carve-out target."""
    assert is_pinned_codecov_action(_CODECOV) is True


def _two_violating_steps():
    first = step_with(name="first", line=20, with_={"fail_ci_if_error": False})
    second = step_with(name="second", line=90, with_={"if-no-files-found": "warn"})
    return mutate_sample(steps=(first, second))


def test_a_hint_only_in_the_second_finding_is_refused() -> None:
    """Mutants: any() over findings, deleted hint assert, or last-finding selection."""
    broken = _two_violating_steps()
    findings = list(no_silent_uploads(parent_workflow(broken), broken))
    assert len(findings) == 2
    assert ":20:" in findings[0].message and ":90:" not in findings[0].message
    assert ":90:" in findings[1].message
    with pytest.raises(AssertionError):
        assert_rule_names_the_injected_violation(no_silent_uploads, broken, ":90:")


def test_a_hint_only_in_the_first_finding_is_accepted() -> None:
    """Mutant: last-finding selection refuses this first-only hint."""
    broken = _two_violating_steps()
    assert_rule_names_the_injected_violation(no_silent_uploads, broken, ":20:")
