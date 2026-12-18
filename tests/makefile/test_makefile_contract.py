"""Every target rule holds on the live Makefile, not only on mutated copies."""

from __future__ import annotations

from tests._ci_contract import MAKEFILE_PATH
from tests._coverage_contract import (
    derived_flags,
    literal_cov_flags,
    makefile_coverage_flags,
)
from tests.makefile._model import Makefile, parse_makefile
from tests.makefile._rules import TARGET_RULES


def test_every_target_rule_holds_on_the_live_makefile() -> None:
    """A rule exercised only by its bite never sees the real file: apply all of them."""
    makefile = parse_makefile(MAKEFILE_PATH)
    findings = [
        finding
        for rule in TARGET_RULES
        for target in makefile.targets
        if rule.scope.matches(target)
        for finding in rule.check(makefile, target)
    ]
    assert not findings, [finding.message for finding in findings]


def _coverage_report_findings(makefile: Makefile) -> list[str]:
    """Problems with the coverage-report recipe deriving its --cov argv."""
    variables = {variable.name: variable.value for variable in makefile.variables}
    problems: list[str] = []
    if "scripts.coverage_source_pkgs --cov-args" not in variables.get("COV_ARGS", ""):
        problems.append("COV_ARGS must come from scripts.coverage_source_pkgs --cov-args")
    target = next((item for item in makefile.targets if item.name == "coverage-report"), None)
    if target is None:
        return [*problems, "coverage-report target is missing"]
    recipe = " ".join(line.command for line in target.recipe)
    if "$(COV_ARGS)" not in recipe:
        problems.append("coverage-report must pass $(COV_ARGS)")
    if literal_cov_flags(recipe):
        problems.append(f"coverage-report hand-copies --cov flags: {literal_cov_flags(recipe)}")
    return problems


def test_coverage_report_uses_the_derived_cov_sources() -> None:
    """Mutant: dropping migrations from the helper or recipe reds this Makefile row."""
    makefile = parse_makefile(MAKEFILE_PATH)
    assert _coverage_report_findings(makefile) == []
    assert makefile_coverage_flags() == derived_flags()


def test_coverage_report_contract_bites_on_copied_flags() -> None:
    """Mutant: replacing $(COV_ARGS) with --cov=crawlutron reds the recipe check."""
    makefile = parse_makefile(MAKEFILE_PATH)
    target = next(item for item in makefile.targets if item.name == "coverage-report")
    broken_recipe = tuple(
        line.model_copy(
            update={"command": line.command.replace("$(COV_ARGS)", "$(COV_ARGS) --cov=crawlutron")}
        )
        for line in target.recipe
    )
    broken = makefile.model_copy(
        update={
            "targets": tuple(
                target.model_copy(update={"recipe": broken_recipe}) if item.name == target.name else item
                for item in makefile.targets
            )
        }
    )
    assert _coverage_report_findings(broken)


def test_coverage_report_refuses_empty_cov_args_before_running_pytest() -> None:
    """Mutant: deleting the guard line lets make coverage-report COV_ARGS= exit zero."""
    from scripts.executables import require_executable
    from tests._subprocess_helpers import run_cmd

    completed = run_cmd(
        [
            require_executable("make"),
            "coverage-report",
            "COV_ARGS=",
            f"PYTHON={require_executable('true')}",
        ],
        cwd=MAKEFILE_PATH.parent,
    )
    assert completed.returncode != 0
    output_lines = [line.strip() for line in (completed.stdout + completed.stderr).splitlines()]
    assert "coverage-report: coverage source helper emitted no flags" in output_lines
