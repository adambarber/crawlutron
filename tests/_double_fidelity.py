"""Real-class fidelity for harness doubles: a double may not invent a member.

The counterpart is the REAL imported class, never a first-party Protocol: a
Protocol authored to match a double drifts with it, one layer up (``#1786``).
"""

from __future__ import annotations

import ast
import importlib
import pathlib
from collections.abc import Iterator

from tests._walk_primitives import discovered_files
from tests.chokepoint_paths import TESTS_DIR

#: Double -> the real class it stands in for, dotted and imported at gate time.
_DOUBLE_REAL: dict[str, str] = {
    "_ScriptedBody": "httpx.AsyncByteStream",
    "BrowserFakePage": "playwright.async_api.Page",
    "FakeBrowser": "playwright.async_api.Browser",
    "FakeBrowserDriver": "crawlutron.transport.browser_driver.BrowserDriver",
    "FakeBrowserPool": "crawlutron.transport.browser_pool.BrowserPool",
    "FakeClient": "httpx.AsyncClient",
    "FakeElement": "playwright.async_api.ElementHandle",
    "FakePage": "playwright.async_api.Page",
    "FakePageContext": "playwright.async_api.BrowserContext",
    "FakeRequest": "playwright.async_api.Request",
    "FakeRoute": "playwright.async_api.Route",
    "FakeScheduler": "crawlutron.transport.scheduler.DomainScheduler",
    "FakeWS": "playwright.async_api.WebSocketRoute",
    "ScriptedClient": "httpx.AsyncClient",
    "ScriptedPage": "playwright.async_api.Page",
    "ScriptedTransport": "httpx.AsyncBaseTransport",
    "SpyRenderer": "crawlutron.transport.browser.BrowserRenderer",
}

#: Members a governed double publishes on purpose, with why the real class cannot.
_DECLARED_EXTRAS: dict[str, dict[str, str]] = {
    "BrowserFakePage": {
        "goto_calls": "records the navigations a render performed",
        "on_wait_for_selector": "test hook: the awaited selector's behaviour",
        "set_extra_http_headers_calls": "records header rewrites a render performed",
    },
    "FakeBrowser": {
        "fail_first_goto": "red lever: the first page's first navigation raises",
        "pages": "counts the tabs the double handed out",
    },
    "FakeElement": {
        "scrolled": "records that scroll-into-view was asked for",
        "selector": "the key the element store was asked for",
    },
    "FakePage": {
        "calls": "records the interactions a feature test drove",
        "elements": "the keyed element store a feature test plants",
        "fail_first_goto": "red lever: the first navigation raises",
        "responses": "records the XHR responses the page reported",
    },
    "FakePageContext": {
        "route_calls": "records the SSRF route installs a phase made",
        "ws_calls": "records the websocket route installs a phase made",
    },
    "FakeRoute": {
        "actions": "the route decisions a handler took, in order",
        "continued_headers": "the headers a continuation carried",
        "continued_url": "the URL a continuation carried",
        "decision": "the last decision, for one-line assertions",
    },
    "FakeScheduler": {
        "pins": "the strategy pins a test planted",
        "runs": "counts the scheduler runs a test observed",
    },
    "FakeWS": {
        "closed_count": "counts the closes a render performed",
        "connect_calls": "counts the upstream dials a render performed",
    },
    "ScriptedPage": {
        "closed": "the page's own closed flag; ``is_closed`` reads it",
        "evaluates": "records every expression the renderer evaluated",
    },
    "ScriptedTransport": {
        "calls": "records the transport calls a test asserted on",
        "fetch": "crawlutron's transport verb over httpx's base",
    },
}

#: Test-only doubles with no real runtime class; admitted by name, down only.
_ADMITTED: dict[str, str] = {
    "BrowserFakeContextManager": "an async-context-manager wrapper; the browser is its payload",
    "CffiResponseDouble": "a hand-built response record for one streaming test",
    "FakeResourceGauge": "a snake_case naming shim; the real gauge reads camelCase",
    "FetcherDouble": "its production counterpart is the HttpFetcher Protocol",
    "RecordingSession": "records cffi session calls; not a member-faithful stand-in",
}

#: Measured admitted count at #1786; down only, never raised to absorb a new double.
_ADMITTED_CEILING = 5

_CENSUS_WORDS = ("Fake", "Stub", "Spy", "Scripted", "Recording", "Dummy")


def class_members(node: ast.ClassDef) -> frozenset[str]:
    """One class body's public members: annotations, defs, and ``self.X`` writes."""
    names: set[str] = set()
    for stmt in node.body:
        if isinstance(stmt, ast.AnnAssign):
            target = stmt.target
            if isinstance(target, ast.Name) and not target.id.startswith("_"):
                names.add(target.id)
            elif isinstance(target, ast.Attribute):
                names.update(_self_attributes(stmt))
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not stmt.name.startswith("_"):
                names.add(stmt.name)
            if stmt.name == "__init__":
                names.update(_self_attributes(stmt))
        elif isinstance(stmt, ast.Assign):
            names.update(_self_attributes(stmt))
    return frozenset(names)


def _self_attributes(node: ast.AST) -> Iterator[str]:
    """The public ``self.X`` attributes one statement establishes."""
    for inner in ast.walk(node):
        targets: list[ast.expr] = []
        if isinstance(inner, ast.Assign):
            targets = list(inner.targets)
        elif isinstance(inner, ast.AnnAssign):
            targets = [inner.target]
        for target in targets:
            if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
                if target.value.id == "self" and not target.attr.startswith("_"):
                    yield target.attr


def class_table(source: str) -> dict[str, ast.ClassDef]:
    """Every top-level class in one module source, by name."""
    return {node.name: node for node in ast.parse(source).body if isinstance(node, ast.ClassDef)}


def standin_members(source: str, fake: str) -> frozenset[str]:
    """The members `fake` carries, including everything it inherits in that module."""
    classes = class_table(source)
    seen: set[str] = set()
    stack = [classes[fake]]
    while stack:
        node = stack.pop()
        seen |= class_members(node)
        for base in node.bases:
            if isinstance(base, ast.Name) and base.id in classes:
                stack.append(classes[base.id])
    return frozenset(seen)


def _base_tail(base: ast.expr) -> str:
    """The bare name a base resolves to (``httpx.AsyncClient`` -> ``AsyncClient``)."""
    if isinstance(base, ast.Name):
        return base.id
    if isinstance(base, ast.Attribute):
        return base.attr
    return ""


def _base_names(source: str, fake: str) -> frozenset[str]:
    """Every ancestor class name reachable from `fake`, local or imported."""
    classes = class_table(source)
    names: set[str] = set()
    stack = [classes[fake]]
    while stack:
        node = stack.pop()
        for base in node.bases:
            name = _base_tail(base)
            if not name or name in names:
                continue
            names.add(name)
            if name in classes:
                stack.append(classes[name])
    return frozenset(names)


def _declared(source: str, fake: str) -> frozenset[str]:
    """The declared extras on `fake` and every local ancestor that carried some."""
    classes = class_table(source)
    declared: set[str] = set()
    stack = [fake]
    while stack:
        name = stack.pop()
        declared.update(_DECLARED_EXTRAS.get(name, {}))
        if name in classes:
            for base in classes[name].bases:
                if isinstance(base, ast.Name) and base.id in classes:
                    stack.append(base.id)
    return frozenset(declared)


def real_class(dotted: str) -> type:
    """The real class `dotted` names; an ImportError here is a broken table row."""
    module, name = dotted.rsplit(".", 1)
    return getattr(importlib.import_module(module), name)


def invented_members(source: str, fake: str, dotted: str) -> frozenset[str]:
    """What `fake` publishes that the REAL `dotted` class does not, extras admitted.

    Subset check by construction: a member the real class later gains cannot
    appear here, and a double inheriting the real class is quiet automatically.
    """
    real = real_class(dotted)
    if real.__name__ in _base_names(source, fake):
        return frozenset()
    real_members = {name for name in dir(real) if not name.startswith("_")}
    return standin_members(source, fake) - real_members - _declared(source, fake)


def _home_index() -> dict[str, list[tuple[pathlib.Path, str]]]:
    """Every top-level class name declared under the tests package, with its homes."""
    index: dict[str, list[tuple[pathlib.Path, str]]] = {}
    for path, text in discovered_files(TESTS_DIR, "*.py", include_content=True).items():
        for name in class_table(text):
            index.setdefault(name, []).append((path, text))
    return index


def _census(doubles: dict[pathlib.Path, str]) -> dict[str, pathlib.Path]:
    """The harness-double census: fake-named classes in the shared ``_*doubles*`` modules."""
    census: dict[str, pathlib.Path] = {}
    for path, text in doubles.items():
        for name in class_table(text):
            if any(word in name for word in _CENSUS_WORDS) or name.endswith("Double"):
                census[name] = path
    assert census, "the harness-double census came back empty; the gate would govern nothing"
    return census


def fidelity_findings() -> list[str]:
    """Every invented member and every unclassified double; empty means honest."""
    index = _home_index()
    census = _census(discovered_files(TESTS_DIR, "_*doubles*.py", include_content=True))
    findings: list[str] = []
    for fake, dotted in sorted(_DOUBLE_REAL.items()):
        homes = index.get(fake, [])
        if len(homes) != 1:
            findings.append(f"{fake} has {len(homes)} homes; a governed double must be unique")
            continue
        real_class(dotted)
        invented = invented_members(homes[0][1], fake, dotted)
        for member in sorted(invented):
            findings.append(f"{fake} publishes {member!r}, which {dotted} does not declare")
    unclassified = sorted(set(census) - set(_DOUBLE_REAL) - set(_ADMITTED))
    findings.extend(f"unclassified double: {census[name]}::{name}" for name in unclassified)
    stale = sorted(set(_ADMITTED) - set(census))
    findings.extend(f"admitted but not in the census: {name}" for name in stale)
    if len(_ADMITTED) != _ADMITTED_CEILING:
        findings.append(f"admitted list holds {len(_ADMITTED)}, pinned at {_ADMITTED_CEILING}")
    return findings
