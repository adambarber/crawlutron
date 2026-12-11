"""The one JUnit XML door: the hardened parser and the testcase walk."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from lxml import etree

_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)


def parsed(path: Path) -> etree._Element:
    """One JUnit report's root element, parsed without entities or network."""
    return etree.parse(str(path), _PARSER).getroot()


def testcases(root: etree._Element) -> Iterator[etree._Element]:
    """Every <testcase> under one JUnit root."""
    yield from root.iter("testcase")
