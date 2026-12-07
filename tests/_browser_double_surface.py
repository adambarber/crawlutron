"""The browser-double protocol surface census: production members vs fake members.

Backs the harness-doubles browser extension (#844): both sides read from the
live AST, so a member dropped on either end is a finding, not a silent green.
"""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Iterable

from tests._double_fidelity import class_members, class_table, standin_members
from tests._walk_primitives import canonical_tree, read_file_text
from tests.chokepoint_paths import APP_ROOT, REPO_ROOT

_PROTOCOL_HOME = APP_ROOT / "transport" / "render_page.py"
_PAGE_DOUBLE_HOME = REPO_ROOT / "tests" / "_browser_page_doubles.py"

#: Browser-family stand-in law (#844): each fake carries every member of the production
#: Protocol it stands in for; both table ends are read off the live AST by the callers.
_FAKE_STANDINS = {
    "BrowserFakePage": "RenderPage",
    "ScriptedPage": "RenderPage",
    "FakePageContext": "GuardContext",
}

#: Protocols no tests-side double covers completely, each with the evidence why; the
#: roster is asserted disjoint from these rows, so landing a double retires one.
_NO_DOUBLE = {
    "PageElement": (
        "no double declares all four members: test_browser_features.py FakeElement has "
        "scroll_into_view_if_needed and screenshot, test_browser_blocking.py _Clickable has "
        "is_visible and click; the two element fakes drive a verb each, never the Protocol"
    ),
}


def _member_names(node: ast.ClassDef) -> frozenset[str]:
    """The members one class body declares: annotations, defs, and the ``self.X``
    attributes ``__init__`` establishes -- a fake's ``self.url = ...`` is the
    same declaration a Protocol's ``url: str`` annotation is."""
    return class_members(node)


def _protocol_members() -> dict[str, frozenset[str]]:
    """Every Protocol class ``render_page.py`` declares, mapped to its member set."""
    return _protocol_census(canonical_tree(_PROTOCOL_HOME).body)


def _protocol_census(body: Iterable[ast.stmt]) -> dict[str, frozenset[str]]:
    """The Protocol classes among these module statements, mapped to member sets."""
    out: dict[str, frozenset[str]] = {}
    for node in body:
        if isinstance(node, ast.ClassDef) and any(
            (isinstance(b, ast.Name) and b.id == "Protocol") for b in node.bases
        ):
            out[node.name] = _member_names(node)
    return out


def _page_double_classes(home: pathlib.Path = _PAGE_DOUBLE_HOME) -> dict[str, ast.ClassDef]:
    """The page-double module's classes, by name; `home` is injectable so the
    mutation probe can drive a mutated tree without touching the workspace."""
    tree = ast.parse(read_file_text(home))
    return {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}


def _standin_members(fake: str, home: pathlib.Path = _PAGE_DOUBLE_HOME) -> frozenset[str]:
    """The members `fake` carries, including everything it inherits from its base."""
    source = read_file_text(home)
    return standin_members(source, fake) if fake in class_table(source) else frozenset()


def _roster_findings(
    protocols: dict[str, frozenset[str]],
    standins: dict[str, str],
    no_double: dict[str, str],
) -> list[str]:
    """Disagreements between the stand-in roster and the live protocol census, both
    ways: a protocol nothing governs, a stale row, and a row plus a double at once.
    The roster never supplies the census it is checked against.
    """
    covered = set(standins.values())
    pinned = set(no_double)
    ungoverned = set(protocols) - covered - pinned
    stale = (covered | pinned) - set(protocols)
    findings = [f"{name}: no stand-in and no _NO_DOUBLE row" for name in sorted(ungoverned)]
    findings += [
        f"{name}: a row in the roster, but production declares no such Protocol" for name in sorted(stale)
    ]
    for name in sorted(covered & pinned):
        doubles = sorted(fake for fake, protocol in standins.items() if protocol == name)
        findings.append(f"{name}: a _NO_DOUBLE row, but {doubles} stand in for it")
    return findings
