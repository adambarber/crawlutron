"""Every declared guard witness carries the kill matrix that proves it can fail.

The registry names, per witness, the input that must red it and what the red said;
this gate resolves every entry against the live tree and refuses the ones it cannot.
"""

from __future__ import annotations

import ast
import json
import pathlib
from collections.abc import Sequence

from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT, TESTS_DIR

_REGISTRY = TESTS_DIR / "_guard_witnesses.json"
_REQUIRED = ("witness", "guards", "mutants")

#: Seven planted entries, each a different hole; a check that misses one is not a gate.
_PLANT = """{"witnesses": [
  {"witness": "tests/test_guard_witnesses.py::test_nobody_defined_this",
   "guards": ["README.md"], "mutants": [{"input": "revert a doc", "observed": "AssertionError"}]},
  {"witness": "tests/test_absent_module.py::test_anything",
   "guards": ["README.md"], "mutants": [{"input": "revert a doc", "observed": "AssertionError"}]},
  {"witness": "tests/test_derived_resource_caps.py::test_a_big_host_grows_the_browser_pool_past_four",
   "guards": ["README.md"], "mutants": []},
  {"witness": "tests/service/test_service_worker_publish.py::test_the_fleet_size_rule_refuses_below_one",
   "guards": ["docs/removed.md"], "mutants": [{"input": "clamp again", "observed": "DID NOT RAISE"}]},
  {"witness": "tests/service/test_service_worker_publish.py::test_the_fleet_size_rule_refuses_below_one",
   "guards": ["README.md"], "mutants": [{"input": "clamp again", "observed": "DID NOT RAISE"}]},
  {"witness": "tests/test_derived_resource_caps.py::test_a_64_gib_host_derives_a_46_renderer_pool",
   "guards": ["README.md"], "mutants": "clamp again"},
  {"witness": "tests/test_derived_resource_caps.py::test_a_64_gib_host_derives_a_46_renderer_pool",
   "guards": "README.md", "mutants": [{"input": "clamp again", "observed": "DID NOT RAISE"}]}
]}"""


def _load(path: pathlib.Path) -> list[object]:
    """The registered witnesses, read fresh so a planted entry is seen."""
    payload = json.loads(read_file_text(path))
    entries = payload.get("witnesses") if isinstance(payload, dict) else None
    return list(entries) if isinstance(entries, list) else []


def _defined_functions(path: pathlib.Path) -> frozenset[str]:
    """Every function name this module defines, nested definitions included."""
    tree = ast.parse(read_file_text(path))
    return frozenset(
        node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    )


def _witness_problems(node: str) -> list[str]:
    """A witness must resolve to a function this tree defines."""
    module, _, function = node.partition("::")
    path = REPO_ROOT / module
    if not module or not function:
        return [f"{node!r} is not a module::function node"]
    if not path.is_file():
        return [f"{node}: {module} does not exist"]
    if function not in _defined_functions(path):
        return [f"{node}: {module} defines no {function}()"]
    return []


def _guard_problems(node: str, guards: object) -> list[str]:
    """Every artefact the matrix claims to guard must exist on the tree."""
    if not isinstance(guards, list):
        return [f"{node}: guards is not a list of paths"]
    return [
        f"{node}: guarded artefact {guard} does not exist"
        for guard in guards
        if not (REPO_ROOT / str(guard)).exists()
    ]


def _mutant_problems(node: str, mutants: object) -> list[str]:
    """Each mutant names the input that must red the witness and what that red said."""
    if not isinstance(mutants, list):
        return [f"{node}: mutants is not a list of entries"]
    problems: list[str] = []
    for mutant in mutants:
        entry = mutant if isinstance(mutant, dict) else {}
        if not str(entry.get("input", "")).strip() or not str(entry.get("observed", "")).strip():
            problems.append(f"{node}: a mutant entry must carry a non-empty input and observed")
    return problems


def _problems(entries: Sequence[object]) -> list[str]:
    """Everything wrong with these registrations, each hole naming its witness."""
    problems: list[str] = []
    seen: set[str] = set()
    for raw in entries:
        entry = raw if isinstance(raw, dict) else {}
        missing = [key for key in _REQUIRED if not entry.get(key)]
        if not isinstance(raw, dict) or missing:
            problems.append(f"registry entry {raw!r} is missing {missing or 'an object'}")
            continue
        node = str(entry["witness"])
        if node in seen:
            problems.append(f"{node}: registered twice")
        seen.add(node)
        problems.extend(_witness_problems(node))
        problems.extend(_guard_problems(node, entry["guards"]))
        problems.extend(_mutant_problems(node, entry["mutants"]))
    return problems


def test_the_registry_lists_at_least_one_witness() -> None:
    """A registry that lists nothing proves nothing, so the live one is asserted non-empty."""
    assert _load(_REGISTRY), f"{_REGISTRY.name} registers no guard witness"


def test_every_registered_witness_has_a_kill_matrix() -> None:
    """An unresolvable witness, an absent guard, or a matrix-less entry is named here."""
    problems = _problems(_load(_REGISTRY))
    assert not problems, "the guard-witness registry has holes:\n  " + "\n  ".join(problems)


def test_a_planted_hole_is_reported_and_a_whole_entry_stays_quiet(tmp_path: pathlib.Path) -> None:
    """The bite: seven planted holes are each named, and one intact entry reports nothing."""
    planted = tmp_path / "_guard_witnesses.json"
    planted.write_text(_PLANT, encoding="utf-8")
    reported = "\n".join(_problems(_load(planted)))
    for hole in (
        "defines no test_nobody_defined_this()",
        "tests/test_absent_module.py does not exist",
        "is missing ['mutants']",
        "guarded artefact docs/removed.md does not exist",
        "registered twice",
        "mutants is not a list of entries",
        "guards is not a list of paths",
    ):
        assert hole in reported, f"{hole!r} was reported nowhere: {reported}"
    whole = tmp_path / "_whole.json"
    whole.write_text(
        json.dumps(
            {
                "witnesses": [
                    {
                        "witness": (
                            "tests/service/test_service_worker_publish.py"
                            "::test_the_fleet_size_rule_refuses_below_one"
                        ),
                        "guards": ["README.md"],
                        "mutants": [{"input": "clamp again", "observed": "DID NOT RAISE ValueError"}],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    assert _problems(_load(whole)) == []
