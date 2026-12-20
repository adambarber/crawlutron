"""The suite's own architecture is enforced, not merely documented."""

from __future__ import annotations

import ast
from pathlib import Path

from tests.chokepoint_walks import (
    attribute_calls,
    attribute_reads,
    call_leaf_name,
    call_nodes,
    calls_to_any,
    from_imports,
    plain_imports,
    string_constant,
)

_SUITE = Path(__file__).parent
_PARSERS = frozenset(
    {
        "load",
        "safe_load",
        "compose",
        "full_load",
        "unsafe_load",
        "load_all",
        "safe_load_all",
        "compose_all",
        "full_load_all",
        "unsafe_load_all",
        "SafeLoader",
        "CSafeLoader",
        "FullLoader",
        "BaseLoader",
        "UnsafeLoader",
    }
)


def _files():
    return sorted(path for path in _SUITE.rglob("*.py") if path.is_file())


def _yaml_violations(path: Path) -> list[tuple[int, str]]:
    if path.name == "_model.py":
        return []
    tree = ast.parse(path.read_text(encoding="utf-8"))
    aliases = {"yaml"}
    for import_node in plain_imports(tree):
        for item in import_node.names:
            if item.name == "yaml" and item.asname:
                aliases.add(item.asname)
    found = [(node.lineno, "yaml import") for node in from_imports(tree) if node.module == "yaml"]
    for attribute in attribute_reads(tree):
        if (
            isinstance(attribute.value, ast.Name)
            and attribute.value.id in aliases
            and attribute.attr in _PARSERS
        ):
            found.append((attribute.lineno, f"yaml.{attribute.attr}"))
    for call in call_nodes(tree):
        literals = {text for arg in call.args if (text := string_constant(arg)) is not None}
        if call_leaf_name(call) in {"getattr", "__import__", "import_module"} and (
            "yaml" in literals or literals & _PARSERS
        ):
            found.append((call.lineno, "dynamic yaml access"))
    return found


def _parse_door_calls(source: str) -> set[str]:
    return {callee.attr for _call, callee in attribute_calls(ast.parse(source))}


def _cast_calls(source: str) -> list[int]:
    return [node.lineno for node in calls_to_any(ast.parse(source), {"cast"})]


def test_the_parse_door_actually_parses() -> None:
    assert {"get_single_node", "construct_document"} <= _parse_door_calls(
        (_SUITE / "_model.py").read_text(encoding="utf-8")
    )


def test_workflow_yaml_is_parsed_in_exactly_one_module() -> None:
    for path in _files():
        violations = _yaml_violations(path)
        assert not violations, f"{path}: {violations}"


def test_the_workflow_suite_has_no_cast_soup() -> None:
    for path in _files():
        lines = _cast_calls(path.read_text(encoding="utf-8"))
        assert not lines, f"{path}: {lines}: cast() hides a YAML shape"


def test_the_yaml_gate_bites_an_aliased_import(tmp_path: Path) -> None:
    path = tmp_path / "second_parse.py"
    path.write_text("import yaml as y\nraw = y.safe_load('a: 1')\n", encoding="utf-8")
    assert _yaml_violations(path)


def test_the_yaml_gate_bites_a_full_loader(tmp_path: Path) -> None:
    path = tmp_path / "loader.py"
    path.write_text("import yaml\nraw = yaml.FullLoader('a: 1')\n", encoding="utf-8")
    assert _yaml_violations(path)


def test_the_yaml_gate_bites_dynamic_access(tmp_path: Path) -> None:
    path = tmp_path / "dynamic.py"
    path.write_text("import yaml as y\nraw = getattr(y, 'safe_load')('a: 1')\n", encoding="utf-8")
    assert _yaml_violations(path)


def test_the_cast_gate_bites_a_cast() -> None:
    assert _cast_calls("from typing import cast\nx = cast(dict, y)\n")


def test_the_parse_door_gate_bites_its_removal() -> None:
    source = "root = loader.get_single_node()\nraw = loader.construct_document(root)\n"
    assert {"get_single_node", "construct_document"} <= _parse_door_calls(source)
    assert "get_single_node" not in _parse_door_calls("raw = loader.construct_document(None)\n")
