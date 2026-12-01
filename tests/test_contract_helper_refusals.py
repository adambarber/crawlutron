"""The CI-contract helpers refuse a malformed workflow at their boundary (#1284)."""

from __future__ import annotations

import ast

import pytest
import yaml

from tests import _ci_contract as contract
from tests._clone_funnel_detectors import _is_50_mib_ceiling
from tests._hook_surface import _assert_no_config_exclude
from tests._walk_primitives import read_file_text
from tests._workflow_documents import triggers


def _ship_with(mutate) -> str:
    """The live ci.yml, mutated as a caller would see it on disk."""
    document = yaml.safe_load(read_file_text(contract.WORKFLOW_PATH))
    mutate(document)
    return yaml.safe_dump(document)


def _required(document: dict[str, object]) -> dict[str, object]:
    jobs = document["jobs"]
    assert isinstance(jobs, dict)
    required = jobs["required"]
    assert isinstance(required, dict)
    return required


def _non_mapping_step(document: dict[str, object]) -> None:
    _required(document)["steps"] = ["not-a-mapping"]


def _non_string_need(document: dict[str, object]) -> None:
    _required(document)["needs"] = [{"job": "ruff"}]


@pytest.mark.parametrize(
    ("mutate", "source"),
    [(_non_mapping_step, "_required_steps"), (_non_string_need, "_required_needs")],
    ids=["non-mapping-step", "non-string-need"],
)
def test_a_malformed_required_entry_names_the_contract_and_its_line(mutate, source) -> None:
    """A step/needs entry of the wrong shape is refused by name, not by AttributeError."""
    workflow = _ship_with(mutate)
    with pytest.raises(AssertionError) as refusal:
        getattr(contract, source)(workflow)
    message = str(refusal.value)
    assert contract.WORKFLOW_PATH.name in message, message
    assert "required aggregate" in message, message


def test_the_malformed_step_bite_still_reaches_the_gate_step_reader() -> None:
    """The reader that consumes the steps is where the old AttributeError surfaced.

    This pins the failure MODE: a string entry used to raise ``'str' object has no
    attribute 'get'`` from inside ``_required_gate_step``; it now names the contract.
    """
    workflow = _ship_with(_non_mapping_step)
    with pytest.raises(AssertionError) as refusal:
        contract._required_gate_step(workflow)
    assert "non-mapping" in str(refusal.value)


def test_every_admitted_needs_entry_is_a_string() -> None:
    """The happy path stays a set of job names."""
    needed = contract._required_needs(read_file_text(contract.WORKFLOW_PATH))
    assert needed and all(isinstance(name, str) for name in needed)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("push", {"push": {}}),
        (["push", "pull_request"], {"push": {}, "pull_request": {}}),
        ({"push": {"branches": ["main"]}}, {"push": {"branches": ["main"]}}),
    ],
    ids=["string-form", "list-form", "mapping-form"],
)
def test_the_triggers_door_reads_every_on_spelling(value, expected) -> None:
    """A string or list ``on`` is shorthand for a config-less trigger, not a crash."""
    assert triggers({True: value}) == expected


def test_a_malformed_on_block_is_still_refused_by_name() -> None:
    """The widening must not swallow a genuinely unreadable trigger block."""
    with pytest.raises(AssertionError) as refusal:
        triggers({"on": 12})
    assert "an 'on' trigger" in str(refusal.value)


def _assigned_value(source: str) -> ast.AST:
    """The value expression of the one assignment in a probe source line."""
    statement = ast.parse(source).body[0]
    assert isinstance(statement, ast.Assign)
    return statement.value


@pytest.mark.parametrize(
    "source",
    [
        "x = 1024 + 50",
        "x = 50 + 1024 * 2",
        "x = 50 * 1024",
        "x = 1024 * 50",
        "x = 5 * 1024 * 1024",
    ],
    ids=["sum", "additive", "missing-factor", "two-factors", "wrong-factor"],
)
def test_a_decoy_carrying_the_numerals_is_not_the_byte_ceiling(source) -> None:
    """The detector matches the arithmetic, so prose-adjacent numerals no longer fire."""
    assert not _is_50_mib_ceiling(_assigned_value(source))


@pytest.mark.parametrize(
    "source",
    [
        "x = 50 * 1024 * 1024",
        "x = 1024 * 1024 * 50",
        "x = 1024 * 50 * 1024",
        "x = 50 * (1024 * 1024)",
        "x = (50 * 1024) * 1024",
        "x = 50.0 * 1024 * 1024",
    ],
    ids=[
        "canonical",
        "reordered-factors",
        "reordered-middle",
        "right-grouped",
        "left-grouped",
        "float-literal",
    ],
)
def test_the_real_byte_ceiling_still_matches_however_it_is_written(source) -> None:
    """Multiplication commutes: the ONE product fires in every spelling and grouping."""
    assert _is_50_mib_ceiling(_assigned_value(source)), source


@pytest.mark.parametrize(
    "pattern",
    [r".*\.py", r"(?x) .* ", r"^(?!never-match$).*", r"(?:.*)", r".*", "tests/.*"],
    ids=["py-glob", "verbose-any", "negative-lookahead", "grouped-any", "bare-any", "tests-dir"],
)
def test_a_near_total_config_exclude_is_refused(pattern: str) -> None:
    """A denylist missed these spellings; the derived surface check catches every one."""
    with pytest.raises(AssertionError) as refusal:
        _assert_no_config_exclude(f"repos: []\nexclude: '{pattern}'\n")
    assert "enforcement inputs" in str(refusal.value)


@pytest.mark.parametrize(
    "pattern",
    [r"(\.venv|\.git|\.mypy_cache)/.*", "node_modules/", r"coverage_reports/.*"],
    ids=["tool-dirs", "node-modules", "generated-reports"],
)
def test_an_exclude_outside_the_gate_surface_is_admitted(pattern: str) -> None:
    """Excluding a directory no hook judges is legitimate and stays allowed."""
    _assert_no_config_exclude(f"repos: []\nexclude: '{pattern}'\n")


def test_the_shipped_configs_exclude_is_admitted() -> None:
    """The real config passes the strengthened check, so the tightening is not a wall."""
    _assert_no_config_exclude(read_file_text(contract.CONFIG_PATH))
