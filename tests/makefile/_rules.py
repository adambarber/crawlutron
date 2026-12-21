"""Total rules over the typed Makefile model and the typed ci.yml model."""

from __future__ import annotations

import shlex
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from enum import Enum, auto

from tests._ci_contract import (
    CONFIG_PATH,
    ERREXIT_SHELL,
    REPORTING_JOBS,
    _hook_blocks,
    _render_results,
    _result_assertion,
    _run_script,
)
from tests._workflow_documents import failing_result_boards
from tests.makefile._model import Makefile, Target
from tests.makefile._policy import Finding, RuleId
from tests.workflows._model import Job, Workflow


def command_tokens(command: str) -> tuple[str, ...]:
    """The shell command tokenized once, so every Makefile rule reads the same words."""
    tokens: list[str] = []
    for index, line in enumerate(command.splitlines()):
        if index:
            tokens.append("\n")
        lexer = shlex.shlex(line, posix=False, punctuation_chars=";&|")
        lexer.whitespace_split = True
        lexer.commenters = ""
        lexer.quotes = ""
        lexer.escape = ""
        for raw in lexer:
            if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
                raw = raw[1:-1]
            tokens.append(raw)
    return tuple(tokens)


def precommit_invocation(token: str) -> bool:
    """Whether one token names the pre-commit binary or the Makefile indirection."""
    return token == "$(PRE_COMMIT)" or token.rsplit("/", 1)[-1] == "pre-commit"


def makefile_hook_ids(command: str) -> tuple[str, ...]:
    """Every pre-commit hook id a recipe command invokes."""
    tokens = command_tokens(command)
    return tuple(
        tokens[index + 2]
        for index in range(len(tokens) - 2)
        if precommit_invocation(tokens[index]) and tokens[index + 1] == "run"
    )


def _restated_gate_tool(command: str) -> bool:
    """Whether a recipe command runs a gate tool directly instead of by hook id."""
    tokens = command_tokens(command)
    for index, token in enumerate(tokens):
        leaf = token.rsplit("/", 1)[-1]
        if leaf in {"ruff", "mypy"} and index > 0 and tokens[index - 1] == "-m":
            return True
        if leaf == "basedpyright":
            return True
        if "scripts/jscpd_gate" in token or "tests/invariants/" in token:
            return True
    return False


_CONFIG_HOOKS = tuple(_hook_blocks(CONFIG_PATH.read_text(encoding="utf-8")))
_KNOWN_HOOK_IDS = frozenset(hook_id for hook_id, _ in _CONFIG_HOOKS)


class Scope(Enum):
    ALL = auto()
    WITH_RECIPE = auto()

    def matches(self, target: Target) -> bool:
        return self is Scope.ALL or bool(target.recipe)


@dataclass(frozen=True)
class Rule:
    name: RuleId
    scope: Scope
    rationale: str
    check: Callable[[Makefile, Target], Iterator[Finding]]


def hook_ids_resolve(makefile: Makefile, target: Target) -> Iterator[Finding]:
    """Every hook id the Makefile delegates to must be declared in .pre-commit-config.yaml."""
    referenced: set[str] = set()
    for line in target.recipe:
        referenced.update(makefile_hook_ids(line.command))
    unknown = sorted(referenced - _KNOWN_HOOK_IDS)
    if unknown:
        yield Finding(
            RuleId.MAKEFILE_HOOK_IDS_RESOLVE,
            target.name,
            target.line,
            f"{makefile.path}:{target.line}: target {target.name!r} names hook ids the config "
            f"does not declare: {unknown}; declared ids are {sorted(_KNOWN_HOOK_IDS)}",
        )


def no_gate_restated(makefile: Makefile, target: Target) -> Iterator[Finding]:
    """No recipe runs a gate tool directly instead of by hook id."""
    for line in target.recipe:
        if _restated_gate_tool(line.command):
            yield Finding(
                RuleId.MAKEFILE_NO_GATE_RESTATED,
                target.name,
                line.line,
                f"{makefile.path}:{line.line}: target {target.name!r} runs a gate tool directly "
                f"({line.command!r}): run it as `pre-commit run <hook-id>` so the command stays "
                "in .pre-commit-config.yaml, which is the only declaration of it",
            )


def jscpd_single_hook(config_text: str) -> Iterator[Finding]:
    """Exactly one jscpd gate is declared in .pre-commit-config.yaml, quoted ids included."""
    hooks = _hook_blocks(config_text)
    jscpd = [hook_id for hook_id, _ in hooks if hook_id.split("-")[0] == "jscpd"]
    if len(jscpd) != 1 or jscpd[0] != "jscpd":
        yield Finding(
            RuleId.JSCPD_SINGLE_HOOK,
            "makefile",
            1,
            f".pre-commit-config.yaml must declare exactly one jscpd gate (the whole-service "
            f"one), found {jscpd}",
        )


TARGET_RULES = (
    Rule(
        RuleId.MAKEFILE_HOOK_IDS_RESOLVE,
        Scope.WITH_RECIPE,
        "a renamed hook leaves `make lint` exiting non-zero with 'hook not found'",
        hook_ids_resolve,
    ),
    Rule(
        RuleId.MAKEFILE_NO_GATE_RESTATED,
        Scope.WITH_RECIPE,
        "the Makefile is not a second declaration of every gate",
        no_gate_restated,
    ),
)


_NEEDS_PREFIX = "${{ needs."
_NEEDS_SUFFIX = ".result }}"
_JOB_NAME_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")


def needs_referenced(script: str) -> set[str]:
    """Every ``needs.<job>.result`` job name asserted in the script text."""
    names: set[str] = set()
    cursor = 0
    while True:
        start = script.find(_NEEDS_PREFIX, cursor)
        if start < 0:
            return names
        name_start = start + len(_NEEDS_PREFIX)
        end = script.find(_NEEDS_SUFFIX, name_start)
        if end < 0:
            return names
        name = script[name_start:end]
        if name and all(character in _JOB_NAME_CHARS for character in name):
            names.add(name)
        cursor = end + len(_NEEDS_SUFFIX)


def ci_required_aggregate(workflow: Workflow, job: Job) -> Iterator[Finding]:
    """The required aggregate must propagate every failure."""
    if job.if_ is None or str(job.if_) != "${{ always() }}":
        yield Finding(
            RuleId.CI_REQUIRED_AGGREGATE,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: the required aggregate must run even when a need fails",
        )
    needs = {str(need) for need in job.needs}
    yield from _needs_complete(job, needs, workflow)
    step = _gate_step(job)
    yield from _step_no_continue_on_error(step, job, workflow)
    yield from _step_shell_is_errexit(step, job, workflow)
    script = str(step.run or "")
    yield from _assertions_for_every_need(script, needs, step, job, workflow)
    referenced = needs_referenced(script)
    if referenced - needs:
        yield Finding(
            RuleId.CI_REQUIRED_AGGREGATE,
            job.key,
            step.line,
            f"{workflow.path}:{step.line}: the script asserts needs for "
            f"{sorted(referenced - needs)} that are not declared in needs",
        )
        return
    yield from _script_passes_on_all_success(script, needs, step, job, workflow)
    yield from _script_fails_on_any_failure(script, needs, step, job, workflow)


def _needs_complete(job: Job, needs: set[str], workflow: Workflow) -> Iterator[Finding]:
    missing = REPORTING_JOBS - needs
    if missing:
        yield Finding(
            RuleId.CI_REQUIRED_AGGREGATE,
            job.key,
            job.line,
            f"{workflow.path}:{job.line}: the required aggregate must depend on every reporting "
            f"job, missing {sorted(missing)}",
        )


def _step_no_continue_on_error(step, job, workflow) -> Iterator[Finding]:
    if step.continue_on_error is True:
        yield Finding(
            RuleId.CI_REQUIRED_AGGREGATE,
            job.key,
            step.line,
            f"{workflow.path}:{step.line}: a step in the required aggregate is continue-on-error, "
            "so needs.result is hollow",
        )


def _step_shell_is_errexit(step, job, workflow) -> Iterator[Finding]:
    if str(step.shell or "") != ERREXIT_SHELL:
        yield Finding(
            RuleId.CI_REQUIRED_AGGREGATE,
            job.key,
            step.line,
            f"{workflow.path}:{step.line}: the required aggregate must declare shell "
            f"{ERREXIT_SHELL!r}, found {step.shell!r}: without errexit its exit code is the last "
            "test line's, not the failing one",
        )


def _assertions_for_every_need(script, needs, step, job, workflow) -> Iterator[Finding]:
    for job_name in sorted(needs):
        if _result_assertion(job_name) not in script:
            yield Finding(
                RuleId.CI_REQUIRED_AGGREGATE,
                job.key,
                step.line,
                f"{workflow.path}:{step.line}: the required aggregate never asserts "
                f"needs.{job_name}.result succeeded",
            )


def _script_passes_on_all_success(script, needs, step, job, workflow) -> Iterator[Finding]:
    results = {name: "success" for name in needs}
    if _run_script(_render_results(script, results)).returncode != 0:
        yield Finding(
            RuleId.CI_REQUIRED_AGGREGATE,
            job.key,
            step.line,
            f"{workflow.path}:{step.line}: the required aggregate's script must pass when every "
            "need reports success",
        )


def _script_fails_on_any_failure(script, needs, step, job, workflow) -> Iterator[Finding]:
    for job_name, outcome, broken in failing_result_boards(needs):
        if _run_script(_render_results(script, broken)).returncode == 0:
            yield Finding(
                RuleId.CI_REQUIRED_AGGREGATE,
                job.key,
                step.line,
                f"{workflow.path}:{step.line}: needs.{job_name}.result = {outcome} still "
                "passed the required aggregate",
            )


def _gate_step(job: Job):
    for step in job.steps:
        if str(step.run or "").strip():
            return step
    raise AssertionError("the required aggregate must run a script")
