"""Real-class fidelity for harness doubles: a double may not invent a member.

The counterpart is the REAL imported class, never a first-party Protocol (#1786).
The dropped-member direction is Protocol-scoped, in tests/test_browser_double_protocols.py.
"""

from __future__ import annotations

import ast
import importlib
import pathlib
from collections.abc import Iterable, Iterator

from tests._walk_primitives import discovered_files
from tests.chokepoint_paths import TESTS_DIR

#: Double -> the real class it stands in for when its base class cannot say it.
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

#: Measured at #1786. A row is added only for a double whose base cannot name its real
#: class; everything else is derived, so the roster is a floor the census can shrink.
_DOUBLE_REAL_CEILING = 17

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
    "FakeBrowserDriver": {
        "closed": "counts the closes a test performed",
        "harvest_timeout": "the harvest budget the driver reports back",
        "on_close": "test hook: what a page close runs",
        "opened": "records the profiles open_page was asked for",
        "page": "the page the driver hands out",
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
    "GatedCloseRenderer": {
        "closed": "counts the closes the sweep performed",
        "gate": "the event the shared arrange holds close() open on",
        "name": "the renderer's label in sweep reports",
    },
    "InstrumentedJobStore": {
        "status_bus": "the bus every store write is published to",
    },
    "ScriptedClient": {
        "captured_headers": "the headers each call carried",
    },
    "ScriptedPage": {
        "evaluates": "records every expression the renderer evaluated",
    },
    "ScriptedTransport": {
        "calls": "records the transport calls a test asserted on",
        "fetch": "crawlutron's transport verb over httpx's base",
    },
    "SpyRenderer": {
        "closed": "counts the closes the pool performed",
    },
    "_ContextSwappingPage": {
        "context_cls": "the context class a subclass swaps in",
    },
    "_ObservedReadiness": {
        "closed_steps": "the readiness steps a test marked done",
    },
}

#: Doubles with no real runtime class; each needs a reason. Down only.
_ADMITTED: dict[str, str] = {
    "BrowserFakeContextManager": "an async-context-manager wrapper; the browser is its payload",
    "CffiResponseDouble": "a hand-built response record for one streaming test",
    "DelegatingLock": "forwards every lock operation to an arbitrary inner; no single real class",
    "FailingSink": "an on_result callable that raises; the delivery channel is a function",
    "FakeResourceGauge": "a snake_case naming shim; the real gauge reads camelCase",
    "FetcherDouble": "its production counterpart is the HttpFetcher Protocol",
    "RecordingSession": "records cffi session calls; not a member-faithful stand-in",
    "StatefulRequestProfile": "a Mapping whose answers flip after one pass; no production class",
}

#: Measured at #1786 over the name-filtered census; the full census re-measured it at 8.
_ADMITTED_CEILING = 8

#: Classes in shared doubles modules that are plumbing, not stand-ins for anything.
_HELPERS: dict[str, str] = {
    "_GateOwner": "the Protocol a shared arrange casts a gated renderer to",
    "_LockLike": "the Protocol DelegatingLock forwards to",
    "_PinnedClient": "an adapter handing a real client the facade's stream verb",
    "_Queue": "the cffi queue a recording session drains",
    "_StatusBus": "the in-process pub/sub the store doubles publish through",
    "_StoreListener": "the subscription handle the store doubles hand out",
    "ParkedResolver": "a resolver parked until a test releases it",
}

_HELPERS_CEILING = 7

_CENSUS_WORDS = ("Fake", "Stub", "Spy", "Scripted", "Recording", "Dummy")

#: Marker/ABC namespaces and sibling test modules: inheriting one says nothing
#: about which runtime class a double is faithful to.
_NON_COUNTERPART_ROOTS = frozenset({"abc", "builtins", "collections", "tests", "typing"})


def class_members(node: ast.ClassDef) -> frozenset[str]:
    """One class body's public members: annotations, defs, and ``self.X`` targets.

    Every method body counts, nested scopes excluded; ``setattr`` and other
    dynamic writes are invisible to a static read.
    """
    names: set[str] = set()
    for stmt in node.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not stmt.name.startswith("_"):
                names.add(stmt.name)
            names.update(_self_attributes(stmt))
        elif isinstance(stmt, ast.Assign):
            names.update(_target_names(stmt.targets, names=True))
        elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)):
            names.update(_target_names([stmt.target], names=True))
    return frozenset(names)


def _target_names(targets: Iterable[ast.expr], *, names: bool) -> Iterator[str]:
    """Public names assignment targets bind: ``self.X`` always, plain names if asked."""
    for target in targets:
        if isinstance(target, ast.Name):
            if names and not target.id.startswith("_"):
                yield target.id
        elif isinstance(target, ast.Attribute):
            if isinstance(target.value, ast.Name) and target.value.id == "self":
                if not target.attr.startswith("_"):
                    yield target.attr
        elif isinstance(target, (ast.Tuple, ast.List)):
            yield from _target_names(target.elts, names=names)
        elif isinstance(target, ast.Starred):
            yield from _target_names([target.value], names=names)


def _self_attributes(node: ast.AST) -> Iterator[str]:
    """The public ``self.X`` names one statement establishes, nested scopes pruned."""
    for inner in _own_scope(node):
        if isinstance(inner, ast.Assign):
            yield from _target_names(inner.targets, names=False)
        elif isinstance(inner, (ast.AnnAssign, ast.AugAssign)):
            yield from _target_names([inner.target], names=False)


def _own_scope(node: ast.AST) -> Iterator[ast.AST]:
    """Every descendant of `node` in its own frame: functions, lambdas and classes pruned."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        yield child
        yield from _own_scope(child)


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


def _import_bindings(tree: ast.Module) -> dict[str, str]:
    """Local name -> dotted origin for every absolute import in one module."""
    bindings: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                bindings[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                bindings[(alias.asname or alias.name).split(".")[0]] = alias.name
    return bindings


def _is_counterpart(dotted: str) -> bool:
    """Whether a dotted base names a runtime class a double can be faithful to.

    Marker/ABC bases (typing.Protocol, collections.abc.Mapping) and sibling test
    modules are not counterparts; inheriting one proves nothing about fidelity.
    """
    return dotted.split(".")[0] not in _NON_COUNTERPART_ROOTS


def _derived_real(source: str, fake: str) -> str | None:
    """The real class `fake` inherits, directly or through a local base, if any."""
    classes = class_table(source)
    if fake not in classes:
        return None
    bindings = _import_bindings(ast.parse(source))
    seen: set[str] = set()

    def resolve(base: ast.expr) -> str | None:
        if isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name):
            root = bindings.get(base.value.id)
            return f"{root}.{base.attr}" if root else None
        if not isinstance(base, ast.Name):
            return None
        name = base.id
        if name in _DOUBLE_REAL:
            return _DOUBLE_REAL[name]
        if name in classes:
            if name in seen:
                return None
            seen.add(name)
            for inner in classes[name].bases:
                found = resolve(inner)
                if found:
                    return found
            return None
        return bindings.get(name)

    for base in classes[fake].bases:
        dotted = resolve(base)
        if dotted is not None and _is_counterpart(dotted):
            return dotted
    return None


def real_class(dotted: str) -> type:
    """The real class `dotted` names; an ImportError here is a broken table row."""
    module, name = dotted.rsplit(".", 1)
    return getattr(importlib.import_module(module), name)


def invented_members(source: str, fake: str, dotted: str) -> frozenset[str]:
    """What `fake` publishes that the REAL `dotted` class does not, extras admitted.

    Subset check by construction: a member the real class later gains cannot appear here.
    """
    real_members = {name for name in dir(real_class(dotted)) if not name.startswith("_")}
    return standin_members(source, fake) - real_members - _declared(source, fake)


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


def _home_index() -> dict[str, list[tuple[pathlib.Path, str]]]:
    """Every top-level class name declared under the tests package, with its homes."""
    index: dict[str, list[tuple[pathlib.Path, str]]] = {}
    for path, text in discovered_files(TESTS_DIR, "*.py", include_content=True).items():
        for name in class_table(text):
            index.setdefault(name, []).append((path, text))
    return index


def _census(doubles: dict[pathlib.Path, str]) -> dict[str, tuple[pathlib.Path, str]]:
    """Every top-level class declared in a shared ``_*doubles*`` module, with its source."""
    census: dict[str, tuple[pathlib.Path, str]] = {}
    for path, text in doubles.items():
        for name in class_table(text):
            census[name] = (path, text)
    assert census, "the harness-double census came back empty; the gate would govern nothing"
    return census


def _census_findings(census: dict[str, tuple[pathlib.Path, str]], governed: dict[str, str]) -> Iterator[str]:
    """Census classes that are unclassified, or exempt while inheriting a real class."""
    for name, (path, source) in sorted(census.items()):
        if name in governed:
            continue
        if name not in _ADMITTED and name not in _HELPERS:
            yield f"unclassified double: {path}::{name}"
            continue
        derived = _derived_real(source, name)
        if derived is not None:
            yield f"{name} is exempt but inherits {derived}; govern it"


def _table_findings(census: dict[str, tuple[pathlib.Path, str]]) -> Iterator[str]:
    """Stale, overlapping and over-ceiling classification tables."""
    for name in sorted(_ADMITTED):
        if name not in census:
            yield f"admitted but not in the census: {name}"
    for name in sorted(_HELPERS):
        if name not in census:
            yield f"helper but not in the census: {name}"
        elif any(word in name for word in _CENSUS_WORDS):
            yield f"{name} is named like a double but listed as a helper"
    tables = (("governed", _DOUBLE_REAL), ("admitted", _ADMITTED), ("helper", _HELPERS))
    for position, (left, rows) in enumerate(tables):
        for right, other in tables[position + 1 :]:
            for name in sorted(set(rows) & set(other)):
                yield f"{name} is classified twice: {left} and {right}"
    if len(_DOUBLE_REAL) != _DOUBLE_REAL_CEILING:
        yield f"governed roster holds {len(_DOUBLE_REAL)}, pinned at {_DOUBLE_REAL_CEILING}"
    if len(_ADMITTED) != _ADMITTED_CEILING:
        yield f"admitted list holds {len(_ADMITTED)}, pinned at {_ADMITTED_CEILING}"
    if len(_HELPERS) != _HELPERS_CEILING:
        yield f"helper table holds {len(_HELPERS)}, pinned at {_HELPERS_CEILING}"


def _extra_findings(
    index: dict[str, list[tuple[pathlib.Path, str]]], governed: dict[str, str]
) -> Iterator[str]:
    """Declared extras whose double is not governed, or that the double does not carry."""
    for fake, extras in sorted(_DECLARED_EXTRAS.items()):
        if fake not in governed:
            yield f"declared extras for an ungoverned double: {fake}"
            continue
        homes = index.get(fake, [])
        if len(homes) != 1:
            yield f"{fake} has {len(homes)} homes; a declared-extra row needs exactly one"
            continue
        members = standin_members(homes[0][1], fake)
        for extra in sorted(extras):
            if extra not in members:
                yield f"{fake} declares {extra!r}, which it does not carry"


def fidelity_findings() -> list[str]:
    """Every invented member, unclassified double and stale classification; empty means honest."""
    index = _home_index()
    census = _census(discovered_files(TESTS_DIR, "_*doubles*.py", include_content=True))
    governed = dict(_DOUBLE_REAL)
    for name, (_path, source) in census.items():
        if name not in governed and name not in _ADMITTED and name not in _HELPERS:
            derived = _derived_real(source, name)
            if derived is not None:
                governed[name] = derived
    findings: list[str] = []
    for fake, dotted in sorted(governed.items()):
        homes = index.get(fake, [])
        if len(homes) != 1:
            findings.append(f"{fake} has {len(homes)} homes; a governed double must be unique")
            continue
        real_class(dotted)
        invented = invented_members(homes[0][1], fake, dotted)
        findings.extend(
            f"{fake} publishes {member!r}, which {dotted} does not declare" for member in sorted(invented)
        )
    findings.extend(_census_findings(census, governed))
    findings.extend(_table_findings(census))
    findings.extend(_extra_findings(index, governed))
    return findings
