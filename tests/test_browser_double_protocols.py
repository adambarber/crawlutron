"""Every Protocol ``render_page.py`` declares is governed by a double or a pinned absence.

The roster is checked against the live census, never against itself: a protocol
nothing covers is named, and a pin is earned and retired when a double lands.
"""

import ast

from tests._browser_double_surface import (
    _FAKE_STANDINS,
    _NO_DOUBLE,
    _PAGE_DOUBLE_HOME,
    _PROTOCOL_HOME,
    _page_double_classes,
    _protocol_census,
    _protocol_members,
    _roster_findings,
    _standin_members,
)
from tests._walk_primitives import canonical_tree


def test_every_production_protocol_has_a_complete_double_or_a_pinned_absence() -> None:
    """The roster is checked against the CENSUS, never against itself: every Protocol
    ``render_page.py`` declares is stood in for by fakes carrying every member, or
    pinned in ``_NO_DOUBLE`` with a reason -- and the two sets are disjoint.
    """
    protocols = _protocol_members()
    assert protocols, "the protocol census came back empty; the gate would govern nothing"
    findings = _roster_findings(protocols, _FAKE_STANDINS, _NO_DOUBLE)
    for fake, protocol in sorted(_FAKE_STANDINS.items()):
        missing = protocols.get(protocol, frozenset()) - _standin_members(fake)
        if missing:
            findings.append(f"{fake} drops {sorted(missing)} of {protocol}")
    assert not findings, f"production Protocols with no governed double: {findings}"


def test_a_fourth_protocol_with_no_double_and_no_row_reds() -> None:
    """A Protocol the roster has never heard of must be named, not silently tolerated."""
    planted = ast.parse("class FourthProtocol(Protocol):\n    def act(self): ...\n").body
    planted_census = _protocol_census([*canonical_tree(_PROTOCOL_HOME).body, *planted])
    assert set(planted_census) == {*_protocol_members(), "FourthProtocol"}, planted_census
    findings = _roster_findings(planted_census, _FAKE_STANDINS, _NO_DOUBLE)
    assert findings == ["FourthProtocol: no stand-in and no _NO_DOUBLE row"], findings


def test_a_pinned_absence_is_earned_by_no_double_in_the_shared_module() -> None:
    """A ``_NO_DOUBLE`` row claims nothing in the shared double module completes the
    Protocol: check that claim, so a pin cannot outlive a double that lands there."""
    protocols = _protocol_members()
    classes = _page_double_classes()
    for protocol in sorted(_NO_DOUBLE):
        complete = [fake for fake in classes if protocols[protocol] <= _standin_members(fake)]
        assert not complete, f"{protocol} is pinned as uncovered, but {complete} declare it whole"


def test_a_pinned_absence_that_has_a_standin_reds() -> None:
    """Disjointness: a double that lands for a pinned protocol must retire its row."""
    standins = {**_FAKE_STANDINS, "CompletePageElement": "PageElement"}
    findings = _roster_findings(_protocol_members(), standins, _NO_DOUBLE)
    assert findings and all(finding.startswith("PageElement:") for finding in findings), findings
    assert "CompletePageElement" in findings[0], findings


def test_a_browser_fake_that_drops_a_production_member_reds() -> None:
    """The mutation check: a fake dropping a RenderPage member is a finding
    naming the fake, proved in memory over a mutated parse -- never by touching
    the workspace tree."""
    import pytest

    from tests._walk_primitives import read_file_text

    source = read_file_text(_PAGE_DOUBLE_HOME)
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "BrowserFakePage":
            node.body = [
                s
                for s in node.body
                if not (isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and s.name == "content")
            ]
            break
    else:
        pytest.fail("BrowserFakePage not found; re-derive the mutant")
    mutated = _PAGE_DOUBLE_HOME.with_name("_browser_page_doubles.held")
    mutated.write_text(ast.unparse(tree), encoding="utf-8")
    try:
        missing = _protocol_members()["RenderPage"] - _standin_members("BrowserFakePage", mutated)
    finally:
        mutated.unlink()
    assert "content" in missing, f"the dropped-member mutant did not discriminate: {missing}"


def test_the_browser_standin_table_is_live_on_both_ends() -> None:
    """Both ends of the stand-in table exist: every named fake is a class the
    page-double module declares, and every named protocol is one production
    declares. A renamed-away entry would silently ungovern its fake."""
    classes = _page_double_classes()
    protocols = _protocol_members()
    unknown = {fake: fake not in classes for fake in _FAKE_STANDINS} | {
        protocol: protocol not in protocols for protocol in _FAKE_STANDINS.values()
    }
    assert not any(unknown.values()), f"stand-in table drifts from the live tree: {unknown}"
