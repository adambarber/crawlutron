"""The quoted-type reading: quoting an annotation can neither retire nor crash the ban."""

from __future__ import annotations

import ast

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


def test_an_offender_reads_as_its_position_and_annotation() -> None:
    """A failure prints ``where -> annotation``, so both halves must render."""
    assert str(Offender("tests/x.py:3", "dict")) == "tests/x.py:3 -> dict"
