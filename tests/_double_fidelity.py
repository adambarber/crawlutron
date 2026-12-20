"""Real-class fidelity for harness doubles: a double may not invent a member.

The counterpart is the REAL imported class, never a first-party Protocol (#1786).
The dropped-member direction is Protocol-scoped, in tests/test_browser_double_protocols.py.
"""

from __future__ import annotations

import ast
import importlib
import pathlib
from collections.abc import Iterator, Mapping

from tests._double_surface import class_table, mro_static_members, standin_members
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

#: Real classes this gate may instantiate, with why bare construction is safe here.
#: Constructibility is DECLARED, never inferred; absence means unprovable, not "no state".
_CONSTRUCTIBLE: dict[str, str] = {
    "crawlutron.transport.browser.BrowserRenderer": "builds bare; the driver opens lazily",
    "crawlutron.transport.browser_driver.BrowserDriver": "builds bare; no browser is launched",
    "crawlutron.transport.browser_pool.BrowserPool": "builds bare; __init__ calls derive_browser_pool_size",
    "httpx.AsyncBaseTransport": "the transport base opens no socket",
    "httpx.AsyncByteStream": "the stream base opens no socket",
    "httpx.AsyncClient": "builds without a transport dial",
}

#: Members a governed double publishes on purpose, with why the real class cannot.
_DECLARED_EXTRAS: dict[str, dict[str, str]] = {
    "BrowserFakePage": {
        "goto_calls": "records the navigations a render performed",
        "on_wait_for_selector": "test hook: the awaited selector's behaviour",
        "set_extra_http_headers_calls": "records header rewrites a render performed",
    },
    "FakeBrowser": {
        "connected": "liveness flag a test flips to simulate a dropped browser",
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
        "started": "event set when close() enters, for the idle-loop harness",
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
        "fetch": "crawlutron's transport.fetch verb; httpx's base has no such production method",
    },
    "SpyRenderer": {
        "closed": "counts the closes the pool performed",
    },
    "_PinnedClient": {
        "captured_headers": "the headers each pooled call carried, beside httpx's own surface",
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
    "QueueDouble": "the cffi queue a recording session drains",
    "_StatusBus": "the in-process pub/sub the store doubles publish through",
    "_StoreListener": "the subscription handle the store doubles hand out",
    "ParkedResolver": "a resolver parked until a test releases it",
}

_HELPERS_CEILING = 7

#: Helpers that forward unknown attributes, mapped to the real class they forward to.
#: Refuse-by-default: a ``__getattr__`` double with no row here cannot be judged.
_FORWARDING: dict[str, str] = {"_PinnedClient": "httpx.AsyncClient"}

#: Down only: a row is a deliberate ratchet edit, never an incidental add.
_FORWARDING_CEILING = 1

_CENSUS_WORDS = ("Fake", "Stub", "Spy", "Scripted", "Recording", "Dummy")

#: Marker/ABC namespaces and sibling test modules: inheriting one says nothing
#: about which runtime class a double is faithful to.
_NON_COUNTERPART_ROOTS = frozenset({"abc", "builtins", "collections", "tests", "typing"})

#: Double name -> the (home, source) pairs that declare it.
HomeIndex = dict[str, list[tuple[pathlib.Path, str]]]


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


def _instance_members(real: type) -> frozenset[str]:
    """Public members only a constructed instance carries, for a DECLARED row.

    Every declared row builds without dialing, so the instance is dropped unclosed.
    """
    instance = real()
    return frozenset(name for name in dir(instance) if not name.startswith("_"))


def _oracle_members(dotted: str) -> frozenset[str]:
    """What the REAL `dotted` class may honestly publish: its class surface, widened.

    A declared-constructible row unions a real instance; every other row unions
    the MRO-wide static ``self.X`` read, which is all source can prove.
    """
    real = real_class(dotted)
    members = {name for name in dir(real) if not name.startswith("_")}
    if dotted in _CONSTRUCTIBLE:
        members |= _instance_members(real)
    else:
        members |= mro_static_members(real)
    return frozenset(members)


def invented_members(source: str, fake: str, dotted: str) -> frozenset[str]:
    """What `fake` publishes that the REAL `dotted` class does not, extras admitted.

    Subset check by construction: the oracle is the class surface unioned with
    a declared-constructible instance's, so a later member cannot appear here.
    """
    return standin_members(source, fake) - _oracle_members(dotted) - _declared(source, fake)


def _forwards_unknown(source: str, fake: str) -> bool:
    """Whether `fake`, or a local base it inherits in this module, defines ``__getattr__``."""
    classes = class_table(source)
    stack = [fake] if fake in classes else []
    seen: set[str] = set()
    while stack:
        node = classes[stack.pop()]
        if any(
            isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == "__getattr__"
            for stmt in node.body
        ):
            return True
        for base in node.bases:
            if isinstance(base, ast.Name) and base.id in classes and base.id not in seen:
                seen.add(base.id)
                stack.append(base.id)
    return False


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


def _home_index() -> HomeIndex:
    """Every top-level class name declared under the tests package, with its homes."""
    index: HomeIndex = {}
    for path, text in discovered_files(TESTS_DIR, "*.py", include_content=True).items():
        for name in class_table(text):
            index.setdefault(name, []).append((path, text))
    return index


def _census(doubles: Mapping[pathlib.Path, str]) -> dict[str, tuple[pathlib.Path, str]]:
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


def _table_findings(census: dict[str, tuple[pathlib.Path, str]], governed: dict[str, str]) -> Iterator[str]:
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
    if len(_FORWARDING) != _FORWARDING_CEILING:
        yield f"forwarding table holds {len(_FORWARDING)}, pinned at {_FORWARDING_CEILING}"
    for name in sorted(_CONSTRUCTIBLE):
        if name not in governed.values():
            yield f"constructibility declared for an ungoverned double: {name}"
    for name in sorted(_FORWARDING):
        if name not in census:
            yield f"forwarding row but not in the census: {name}"


def _extra_findings(index: HomeIndex, governed: dict[str, str]) -> Iterator[str]:
    """Declared extras whose double is not governed, or that the double does not carry."""
    for fake, extras in sorted(_DECLARED_EXTRAS.items()):
        if fake not in governed and fake not in _FORWARDING:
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


def _forwarding_findings(index: HomeIndex, governed: dict[str, str]) -> Iterator[str]:
    """Refuse-by-default for ``__getattr__`` doubles: a forwarding class needs a row.

    A row names the real class the double forwards to; the double's own members
    are then judged against it, never against the census base it delegates away from.
    """
    for name in sorted(set(governed) | set(_HELPERS)):
        homes = index.get(name, [])
        if len(homes) != 1 or not _forwards_unknown(homes[0][1], name):
            continue
        row = _FORWARDING.get(name)
        if row is None:
            yield f"{name} forwards unknown attributes but no _FORWARDING row names its target"
            continue
        try:
            real_class(row)
        except (ImportError, AttributeError, ValueError):
            yield f"{name} forwards to {row!r}, which is not a real class"
            continue
        invented = invented_members(homes[0][1], name, row)
        yield from (
            f"{name} publishes {member!r}, which {row} does not declare" for member in sorted(invented)
        )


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
        if _forwards_unknown(homes[0][1], fake):
            continue
        invented = invented_members(homes[0][1], fake, dotted)
        findings.extend(
            f"{fake} publishes {member!r}, which {dotted} does not declare" for member in sorted(invented)
        )
    findings.extend(_forwarding_findings(index, governed))
    findings.extend(_census_findings(census, governed))
    findings.extend(_table_findings(census, governed))
    findings.extend(_extra_findings(index, governed))
    return findings
