"""Inventory of the admission doubles (row 9): migration doubles are pure
FakeResourceGauge; the one real ResourceGate subclass that survives is the
sanctioned _ZeroGate, pinned by the completeness scan below."""

from __future__ import annotations

import ast
import pathlib

import tests._admission_doubles as doubles
from crawlutron_admit.sensing.pressure_gates import ResourceGate
from tests._walk_primitives import _PARSE_CACHE, read_file_text


def test_admission_doubles_inventory():
    """13 migrated PinnedGate sites -> FakeResourceGauge; ContentionFreeGate
    migrated; the retired pinned_resource_gate factory is gone."""
    assert not hasattr(doubles, "PinnedGate"), "PinnedGate must not survive the migration"
    assert not hasattr(doubles, "pinned_resource_gate"), "the pinned_resource_gate factory is retired"

    # The replacement double: structural ResourceGate double, no production base, real init.
    fake_gauge = doubles.FakeResourceGauge
    assert not issubclass(fake_gauge, ResourceGate), "FakeResourceGauge must not subclass ResourceGate"

    # ContentionFreeGate migrated to the FakeResourceGauge shape.
    from tests._recursive_harnesses import ContentionFreeGate

    assert issubclass(ContentionFreeGate, fake_gauge), "ContentionFreeGate must implement FakeResourceGauge"
    # The full protocol surface answers: a skipped __init__ leaves self.calls unset and a later
    # http_scale_factor read would raise. Each migrated double answers every scale/ratio method.
    gate = ContentionFreeGate(1.0)
    assert (gate.batch_scale_factor(), gate.http_scale_factor(), gate.memory_ratio(), gate.cpu_ratio()) == (
        1.0,
        1.0,
        0.0,
        0.0,
    ), "ContentionFreeGate must answer the full gauge protocol"


def _resource_gate_subclasses_ast() -> list[tuple[str, str]]:
    """AST scan of test files mentioning ResourceGate; never imports the test tree."""
    from tests._walk_primitives import canonical_tree, read_file_text, tree_paths_under
    from tests.chokepoint_paths import TESTS_DIR

    found: list[tuple[str, str]] = []
    for path in tree_paths_under(TESTS_DIR):
        source = read_file_text(path, errors="replace")
        if "ResourceGate" not in source:
            continue
        tree = canonical_tree(path)
        aliases = {"ResourceGate"}
        for node in tree.body:
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name == "ResourceGate":
                        aliases.add(alias.asname or alias.name)
        relative = path.relative_to(TESTS_DIR).with_suffix("")
        module = "tests." + ".".join(relative.parts)
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            for base in node.bases:
                name = base.id if isinstance(base, ast.Name) else getattr(base, "attr", None)
                if name in aliases:
                    found.append((module, node.name))
                    break
    return found


def test_every_real_resource_gate_subclass_in_tests_is_sanctioned():
    """Any ``ResourceGate`` subclass in tests/ is a sanctioned exception.

    Only ``_ZeroGate`` survives (it hands the kernel gate a real ResourceGate);
    a stray subclass is a regression of the migration."""
    suspected: list[str] = []
    for module, name in _resource_gate_subclasses():
        if name == "_ZeroGate":
            continue  # the one sanctioned real-gate double, documented above
        suspected.append(f"{module}.{name}")
    assert not suspected, f"an unsanctioned ResourceGate subclass exists: {suspected}"


def test_the_scan_parses_only_test_modules_mentioning_resource_gate():
    """The inventory is an AST scan of candidate test files, never an import-all."""
    before = set(_PARSE_CACHE)
    found = _resource_gate_subclasses_ast()
    added = set(_PARSE_CACHE) - before
    assert any(name == "_ZeroGate" for _module, name in found), found
    assert added, "the AST scan parsed no candidate module; a textual skip would be hollow"
    for path_key, _digest in added:
        path = pathlib.Path(path_key)
        assert "ResourceGate" in read_file_text(path), path
    assert _resource_gate_subclasses() == found


def _resource_gate_subclasses() -> list[tuple[str, str]]:
    """Every ``(module, class)`` test class that subclasses ResourceGate."""
    return _resource_gate_subclasses_ast()
