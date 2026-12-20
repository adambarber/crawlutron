"""Whether a CI step reaches pytest, resolved through the files that declare it."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from tests import _ci_contract as contract
from tests._walk_primitives import read_file_text
from tests.makefile._model import Makefile, parse_makefile
from tests.makefile._rules import command_tokens, makefile_hook_ids, precommit_invocation

# The one door every test job runs the suite through; its history requirement is derived.
BATTERY_DOOR = "$/.github/actions/run-tests"

# The backstop outside every shape `steps_reach_pytest` judges: this test refuses a shallow
# clone by name, so a suite run by an unjudged spelling reds instead of passing over rows.
RUNTIME_BACKSTOP_MODULE = "tests/test_policy_schema_invariant.py"
RUNTIME_BACKSTOP_TEST = "test_history_feats_touching_policy_bumped_the_schema_version"


def pytest_hooks() -> frozenset[str]:
    """Every pre-commit hook whose own entry runs pytest, in any stage."""
    config = read_file_text(contract.CONFIG_PATH)
    return frozenset(
        hook_id for hook_id, hook in contract._hook_blocks(config) if "pytest" in str(hook.get("entry"))
    )


# The Makefile parsed once, so a `make <target>` read resolves through the typed model;
# the pytest hooks likewise. Both are the data every predicate below reads, never a roster.
_MAKEFILE = parse_makefile(contract.MAKEFILE_PATH)
_PYTEST_HOOKS = pytest_hooks()


def pytest_precommit_hooks() -> frozenset[str]:
    """The pytest hooks a bare `pre-commit run` reaches: the pre-commit stage, derived."""
    config = read_file_text(contract.CONFIG_PATH)
    return _PYTEST_HOOKS & frozenset(contract.precommit_hook_ids(config))


def invokes_pytest_hook(script: str, hooks: frozenset[str]) -> bool:
    """Whether a script runs `pre-commit run <id>` for a hook that runs pytest.

    The id is read through the Makefile rules' own token walk: `$(PRE_COMMIT) run x`
    and `pre-commit run x` are one spelling, and a second copy here would drift from it.
    """
    return bool(set(makefile_hook_ids(script)) & hooks)


def runs_every_hook(script: str) -> bool:
    """Whether a script runs `pre-commit run` with no hook id, which runs every hook."""
    tokens = command_tokens(script)
    for index, token in enumerate(tokens):
        if not precommit_invocation(token) or index + 1 >= len(tokens) or tokens[index + 1] != "run":
            continue
        rest: list[str] = []
        for candidate in tokens[index + 2 :]:
            if candidate and all(character in ";&|\n" for character in candidate):
                break
            rest.append(candidate)
        if not [word for word in rest if not word.startswith("-")]:
            return True
    return False


def precommit_reaches_pytest(script: str) -> bool:
    """Whether a script reaches a pytest hook, by id or by running every pre-commit hook."""
    if invokes_pytest_hook(script, _PYTEST_HOOKS):
        return True
    stage_hooks = pytest_precommit_hooks()
    return bool(stage_hooks) and runs_every_hook(script)


def make_target_names(script: str) -> tuple[str, ...]:
    """Every target a script invokes through `make`, as bare names."""
    found: list[str] = []
    tokens = command_tokens(script)
    for index, token in enumerate(tokens):
        if token not in {"$(MAKE)", "make"}:
            continue
        if index > 0 and not (set(tokens[index - 1]) <= set(";&|\n")):
            continue
        for candidate in tokens[index + 1 :]:
            if candidate and set(candidate) <= set(";&|\n"):
                break
            if not candidate.startswith("-"):
                found.append(candidate)
    return tuple(found)


def _target_reaches_pytest(makefile: Makefile, name: str, seen: frozenset[str]) -> bool:
    """Whether one parsed make target runs pytest, directly or through another target."""
    if name in seen:
        return False
    target = next((item for item in makefile.targets if name in item.name.split()), None)
    if target is None:
        return False
    for line in target.recipe:
        if "pytest" in line.command or precommit_reaches_pytest(line.command):
            return True
        nested = make_target_names(line.command)
        if any(_target_reaches_pytest(makefile, inner, seen | {name}) for inner in nested):
            return True
    return False


def make_reaches_pytest(script: str, makefile: Makefile | None = None) -> bool:
    """Whether a script's `make` invocations reach pytest, through the Makefile parser."""
    parsed = _MAKEFILE if makefile is None else makefile
    names = make_target_names(script)
    if not names:
        return False
    assert parsed.targets, f"{parsed.path.name} parsed to no targets: a make step goes unjudged"
    return any(_target_reaches_pytest(parsed, name, frozenset()) for name in names)


def _step_field(step: Mapping[str, object], name: str) -> str:
    return str(step.get(name) or "")


def steps_reach_pytest(steps: Iterable[Mapping[str, object]]) -> bool:
    """Whether any step runs pytest: the door, a script, a hook, or a parsed make target."""
    for step in steps:
        if BATTERY_DOOR in _step_field(step, "uses"):
            return True
        script = _step_field(step, "run")
        if "pytest" in script or precommit_reaches_pytest(script) or make_reaches_pytest(script):
            return True
    return False
