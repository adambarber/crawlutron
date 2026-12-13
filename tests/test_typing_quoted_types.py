"""The quoted-type reading at any depth: quoting a type can neither retire nor crash the ban."""

from __future__ import annotations

import ast

import pytest

from tests._typing_classifier import ANY as _ANY
from tests._typing_classifier import METRIC as _METRIC
from tests._typing_classifier import Offender, candidates


def test_a_quoted_alias_value_is_read_by_its_type() -> None:
    """#2222: a quoted ``TypeAlias`` value is the type its text names, so quoting cannot
    retire its Any or its record. Mutant: yielding the ``Constant`` instead of parsing it
    reports both rows gone.
    """
    quoted = ast.parse('from typing import TypeAlias\nRows: TypeAlias = "dict[str, Any]"')
    found = {(metric, source) for metric, _line, source in candidates(quoted)}
    assert found == {(_ANY, "dict[str, Any]"), (_METRIC, "dict[str, Any]")}, (
        "a quoted alias is the type its text names, not a string value"
    )
    quoted_record = ast.parse('from typing import TypeAlias\nRows: TypeAlias = "dict"')
    assert {metric for metric, _line, _source in candidates(quoted_record)} == {_METRIC}, (
        "a quoted bare record is an undeclared record even with no Any inside it"
    )


def test_an_unparseable_quoted_type_is_left_to_the_predicates() -> None:
    """#2222: a quoted annotation that is not a type expression is not a crash -- the
    parse failure is swallowed and the predicates read the constant. Mutant: deleting the
    ``except SyntaxError`` arm raises out of the gate on this input.
    """
    imported = "from typing import TypeAlias"
    annotated = 'def f(x: "not a type") -> None: ...'
    alias = 'Rows: TypeAlias = "not a type"'
    parsed = ast.parse("\n".join([imported, annotated, alias]))
    assert list(candidates(parsed)) == [], "an unparseable quoted type is not an offender"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('def f(v: Annotated["dict[str, Any]", "m"]) -> None: ...', {_ANY, _METRIC}),
        ('def f(v: list["dict[str, Any]"]) -> None: ...', {_ANY, _METRIC}),
        ('type R = "dict[str, Any]"', {_ANY, _METRIC}),
        ('def f(v: dict[str, "Any"]) -> None: ...', {_ANY, _METRIC}),
        ('def f(v: "dict[str, Any]" | None) -> None: ...', {_ANY, _METRIC}),
        ('def f(v: Callable[["dict[str, Any]"], None]) -> None: ...', {_ANY}),
    ],
    ids=[
        "annotated-argument",
        "list-element",
        "pep695-alias",
        "tuple-element",
        "union-side",
        "callable-spine",
    ],
)
def test_a_quoted_type_is_read_at_any_nesting_depth(source: str, expected: set[str]) -> None:
    """#2222: quoting a type inside a subscript, a union or a tuple cannot retire it.
    Mutant: top-level-only materialization quietens four rows; dropping the alias-boundary
    call quietens the PEP-695 one, and dropping the container recursion the callable one.
    """
    found = {metric for metric, _line, _source in candidates(ast.parse(source))}
    assert found == expected, f"a quoted type nested in {source!r} was not read by its text"


def test_a_literal_value_or_metadata_stays_a_value() -> None:
    """#2222: ``Literal`` arguments and ``Annotated`` metadata are values, not types.
    Mutants: dropping the `Literal` skip counts its value, and dropping the
    first-argument rule counts the metadata; each reds its own row.
    """
    literal = ast.parse('def f(v: Literal["Any"]) -> None: ...')
    assert list(candidates(literal)) == [], "a Literal argument spelled Any is a value"
    metadata = ast.parse('def f(v: Annotated[int, "Any"]) -> None: ...')
    assert list(candidates(metadata)) == [], "Annotated metadata is not the checked type"


def test_a_qualified_generic_is_the_same_generic() -> None:
    """#2222: `typing.Annotated` and `typing.Literal` are the spellings they name.
    Mutant: dropping `_generic_name`'s attribute arm counts `typing.Literal`'s value.
    """
    annotated = ast.parse('def f(v: typing.Annotated["dict[str, Any]", "m"]) -> None: ...')
    assert {metric for metric, _line, _source in candidates(annotated)} == {_ANY, _METRIC}, (
        "a qualified Annotated is still metadata around the type a caller is checked against"
    )
    literal = ast.parse('def f(v: typing.Literal["Any"]) -> None: ...')
    assert list(candidates(literal)) == [], "a qualified Literal argument is still a value"


def test_an_unparseable_quoted_type_is_no_type_rather_than_a_crash() -> None:
    """#2222: a NUL byte cannot be parsed, so the position reads as no type.
    Mutant: catching `SyntaxError` alone lets `ValueError` escape `candidates`.
    """
    assert list(candidates(ast.parse('x: "\\x00" = 1'))) == []


def test_a_qualified_record_is_the_same_under_typing_extensions() -> None:
    """#2222: `typing_extensions.` names the same type as `typing.` under every predicate.
    Mutant: gating the record predicates on `typing` alone leaves both rows uncounted.
    """
    annotation = ast.parse("x: typing_extensions.Dict = {}")
    assert {metric for metric, _line, _source in candidates(annotation)} == {_METRIC}
    alias = ast.parse("Rows = typing_extensions.Dict")
    assert {metric for metric, _line, _source in candidates(alias)} == {_METRIC}


def test_an_offender_reads_as_its_position_and_annotation() -> None:
    """A failure prints ``where -> annotation``, so both halves must render."""
    assert str(Offender("tests/x.py:3", "dict")) == "tests/x.py:3 -> dict"
