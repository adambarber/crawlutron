"""CSS attribute-operator matching: every implemented operator, pinned behaviourally.

Implemented: ``=``, ``^=``, ``$=``, ``*=``. ``~=`` and ``|=`` are refused at tokenize time.
"""

from __future__ import annotations

import pytest

from crawlutron_extract.css_match import matches_chain
from crawlutron_extract.css_select import parse_selector_list
from crawlutron_extract.html_dom import DOMNode


def _chain(selector: str):
    return parse_selector_list(selector)[0]


def _node(attrs: dict[str, str]) -> DOMNode:
    return DOMNode("div", attrs, None)


def _attr_chain(op: str, value: str):
    """Build a single-part attribute chain directly; the parser refuses empty values, so
    the empty-value case (matcher-level semantics) is constructed here."""
    return [([("ATTR", "href", op, value)], None)]


_PAGE = "example.com/page"


@pytest.mark.parametrize(
    "op,value,expect",
    [
        ("=", _PAGE, True),
        ("^=", "example", True),
        ("$=", "page", True),
        ("*=", "com", True),
        ("=", "nope", False),
        ("^=", "examplex", False),
        ("$=", "comx", False),
        ("*=", "zzz", False),
    ],
)
def test_attr_operator_matches_value(op: str, value: str, expect: bool) -> None:
    """Each implemented operator matches exactly when the attribute value satisfies it."""
    node = _node({"href": _PAGE})
    assert matches_chain(node, _chain(f"[href{op}'{value}']")) is expect


@pytest.mark.parametrize("op", ("=", "^=", "$=", "*="))
def test_attr_operator_absent_attribute_refuses(op: str) -> None:
    """An element without the attribute never matches an attribute selector."""
    node = _node({})
    assert matches_chain(node, _chain(f"[href{op}'x']")) is False


@pytest.mark.parametrize(
    "op,expect",
    [
        ("=", False),  # empty value equals only an empty attr; this attr is non-empty
        ("^=", True),  # empty string is a prefix of every value
        ("$=", True),  # empty string is a suffix of every value
        ("*=", True),  # empty string is a substring of every value
    ],
)
def test_attr_operator_empty_value(op: str, expect: bool) -> None:
    """Empty-value matcher semantics, constructed directly because the parser rejects ''."""
    node = _node({"href": _PAGE})
    assert matches_chain(node, _attr_chain(op, "")) is expect


def test_attr_empty_value_matches_empty_attr() -> None:
    """``=`` with an empty value matches an attribute whose value is empty."""
    node = _node({"href": ""})
    assert matches_chain(node, _attr_chain("=", "")) is True


def test_attr_equals_is_case_sensitive() -> None:
    """Attribute equality is case-sensitive: attribute name and value must match exactly."""
    node = _node({"HREF": "Example.com/page"})
    assert matches_chain(node, _chain("[href='Example.com/page']")) is False
    assert matches_chain(node, _chain("[href='example.com/page']")) is False
    assert matches_chain(node, _chain("[HREF='Example.com/page']")) is True


def test_attr_contains_is_case_sensitive() -> None:
    """Contains matching is case-sensitive: ``Page`` does not satisfy ``*='page'``."""
    node = _node({"href": "example.com/Page"})
    assert matches_chain(node, _chain("[href*='page']")) is False
    assert matches_chain(node, _chain("[href*='Page']")) is True
