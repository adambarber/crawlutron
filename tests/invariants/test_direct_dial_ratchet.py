"""Direct egress dials are an admitted-surface ratchet: new dials cannot land.

The proxy owns its pinned dial; every other site is admitted and moves down only.
"""

from __future__ import annotations

import ast
import collections
import pathlib

import pytest

from tests._walk_primitives import (
    offender_at,
    parsed_source,
    python_bearing_roots,
    tree_paths_under,
)
from tests._walk_resolution import resolved_call_name, resolved_expr_name
from tests.chokepoint_paths import REPO_ROOT, relative_posix
from tests.chokepoint_walks import app_python_files, call_nodes
from tests.invariants._shared import assert_ratchet_within
from tests.rules import Bites, Registry, Rule, RuleScope

_SANCTIONED_APP = frozenset(
    {
        # The proxy dials the pinned IP; its dial is the door, not a bypass.
        "packages/core/src/crawlutron/transport/egress_proxy.py",
        # Inbound-to-service SDK/CLI clients do not make the service's egress.
        "apps/cli/src/crawlutron_cli/client.py",
    }
)
# Runtime sidecars dial fixed configured targets; ops tools dial TO the service.
_SANCTIONED_SCRIPTS = frozenset(
    {
        "scripts/api_ingress_sidecar.py",
        "scripts/egress_proxy_sidecar.py",
        "scripts/e2e_verify.py",
        "scripts/probe_session.py",
        # The liveness probe dials the container's OWN loopback, directly.
        "scripts/healthcheck.py",
    }
)
_SANCTIONED = _SANCTIONED_APP | _SANCTIONED_SCRIPTS

#: The scripts scan root derives from the manifest-backed python-bearing roots.
_SCRIPT_ROOTS: tuple[pathlib.Path, ...] = tuple(
    REPO_ROOT / name
    for name in python_bearing_roots()
    if name in {relative.split("/", 1)[0] for relative in _SANCTIONED_SCRIPTS}
)
assert _SCRIPT_ROOTS, "scripts scan root vanished: the direct-dial gate would walk nothing"

_DIRECT_DIAL_SURFACE_PATHS = app_python_files() + tuple(
    path for root in _SCRIPT_ROOTS for path in tree_paths_under(root)
)


def _governed_paths(*, exclude: frozenset[str] = frozenset()) -> RuleScope:
    """Every app module path plus derived scripts root; path-only, no parse, exclude honoured."""
    skip = frozenset(exclude)
    return RuleScope(paths=tuple(path for path in _DIRECT_DIAL_SURFACE_PATHS if path.name not in skip))


#: Raw public dials: socket construction/creation and the connect method.
_RAW_SOCKET_NAMES = frozenset({"socket.socket", "socket.create_connection"})

#: asyncio open_connection is a raw public dial.
_ASYNCIO_OPEN_CONNECTION = frozenset({"asyncio.open_connection"})

#: urllib.request.urlopen is a raw public dial.
_URLLIB_URLOPEN = frozenset({"urllib.request.urlopen"})

#: Outbound client/session construction that must carry proxy= or proxies= to be sanctioned.
_CLIENT_NAMES = frozenset(
    {
        "httpx.AsyncClient",
        "httpx.Client",
        "curl_cffi.requests.AsyncSession",
        "cffi_requests.AsyncSession",
    }
)

#: Module-level httpx helpers that dial at call time (never sanctioned inline).
_HELPER_NAMES = frozenset(
    {
        "httpx.get",
        "httpx.post",
        "httpx.put",
        "httpx.delete",
        "httpx.head",
        "httpx.options",
        "httpx.patch",
        "httpx.stream",
        "httpx.request",
    }
)

#: Outbound libraries whose calls are always raw egress (no sanctioned proxy shape).
_REQUESTS_PREFIX = "requests."
_AIOHTTP_PREFIX = "aiohttp."

_MARKER = "direct egress dial outside the proxy door"


def _has_proxy_keyword(call) -> bool:
    """True when ``call`` passes ``proxy=`` or ``proxies=`` with a sanctioned
    egress_proxy_url(...) call as the value. Empty/None/arbitrary values are refused."""
    for keyword in call.keywords:
        if keyword.arg not in ("proxy", "proxies"):
            continue
        value = keyword.value
        # Only accept a call to egress_proxy_url(...) as the sanctioned form.
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
            if value.func.id == "egress_proxy_url":
                return True
        # Reject None, empty dict, arbitrary expressions, env-driven configs.
    return False


def _is_socket_connect(call, tree) -> bool:
    """True when ``call`` is a ``.connect()`` method call on a socket-valued receiver."""
    if not isinstance(call.func, ast.Attribute) or call.func.attr != "connect":
        return False
    receiver = resolved_expr_name(tree, call.func.value)
    return receiver == "socket.socket" or receiver.startswith("socket.") or receiver == "socket"


def _direct_dial_offenders(tree, path) -> list[str]:
    """Flag raw socket bypass and unproxied client construction outside the proxy door."""
    if relative_posix(path) in _SANCTIONED:
        return []
    offenders = []
    for node in call_nodes(tree):
        name = resolved_call_name(tree, node)
        if name in _RAW_SOCKET_NAMES:
            offenders.append(offender_at(path, node, _MARKER))
        if _is_socket_connect(node, tree):
            offenders.append(offender_at(path, node, _MARKER))
        if name in _ASYNCIO_OPEN_CONNECTION:
            offenders.append(offender_at(path, node, _MARKER))
        if name in _URLLIB_URLOPEN:
            offenders.append(offender_at(path, node, _MARKER))
        if name in _HELPER_NAMES:
            offenders.append(offender_at(path, node, _MARKER))
        if name.startswith(_REQUESTS_PREFIX) or name.startswith(_AIOHTTP_PREFIX):
            offenders.append(offender_at(path, node, _MARKER))
        if name in _CLIENT_NAMES and not _has_proxy_keyword(node):
            offenders.append(offender_at(path, node, _MARKER))
    return offenders


DIRECT_DIAL = Rule(
    name="direct-dial-ratchet",
    find=_direct_dial_offenders,
    scope=_governed_paths(),
    surface=_DIRECT_DIAL_SURFACE_PATHS,
    bite=lambda: Bites("client = httpx.AsyncClient()\n", marker=_MARKER),
    summary="new outbound dial sites must be routed through the loopback proxy door",
    clean=lambda: ("value = mapping.get('key')\n",),
)

RULES = Registry((DIRECT_DIAL,))
test_rules_clean, test_rules_bite = RULES.as_tests()

# #1364 S5 topology: ratchet collapses to zero; raw sockets/unproxied clients refused.
_RATCHET = {"search": 0, "service": 0, "transport": 0, "scripts": 0}


def _group(relative: str) -> str:
    """Derive the admission group from path structure, never a hand-listed row."""
    anchor = "crawlutron/"
    if anchor in relative:
        return relative.split(anchor, 1)[1].split("/", 1)[0]
    return relative.split("/", 1)[0]


def _counts() -> collections.Counter[str]:
    from tests._walk_primitives import _streamed_trees

    counts: collections.Counter[str] = collections.Counter()
    for path, tree in _streamed_trees(_DIRECT_DIAL_SURFACE_PATHS):
        relative = relative_posix(path)
        if relative in _SANCTIONED:
            continue
        counts[_group(relative)] += len(_direct_dial_offenders(tree, path))
    return counts


def _row_offenders(row: str) -> list[str]:
    from tests._walk_primitives import _streamed_trees

    return [
        offender
        for path, tree in _streamed_trees(_DIRECT_DIAL_SURFACE_PATHS)
        if relative_posix(path) not in _SANCTIONED and _group(relative_posix(path)) == row
        for offender in _direct_dial_offenders(tree, path)
    ]


@pytest.mark.parametrize("row", sorted(_RATCHET))
def test_direct_dials_never_exceed_the_ratchet(row: str) -> None:
    """A new direct dial must be paid for by deleting an admitted one."""
    assert_ratchet_within(row, _counts(), _RATCHET, _row_offenders, subject="direct dials")


@pytest.mark.parametrize("row", sorted(_RATCHET))
def test_the_ratchet_is_tight(row: str) -> None:
    """A migrated dial leaves a stale admission the same commit must remove."""
    found = _counts()[row]
    assert _RATCHET[row] <= found, f"{row}: ratchet {_RATCHET[row]} is stale; tree has {found}"


def test_the_gate_walks_every_app_tree() -> None:
    """The derivation covers every production module; the bite is proven by the
    Rule/Bites test, not by production offenders (topology drives counts to zero)."""
    assert len(app_python_files()) > 100


def test_direct_dial_gate_walks_the_derived_scripts_root() -> None:
    """Compose-baked sidecars live under scripts/, outside APP_ROOTS; the gate must walk them."""
    derived = {REPO_ROOT / name for name in python_bearing_roots()}
    sidecar = next(
        root / "api_ingress_sidecar.py" for root in derived if (root / "api_ingress_sidecar.py").is_file()
    )
    assert sidecar in set(_DIRECT_DIAL_SURFACE_PATHS), "scripts/ is outside the direct-dial gate"


def test_sidecar_admission_is_path_exact() -> None:
    """Only the two baked-in sidecars are admitted; a sibling sidecar is named by file:line."""
    source = "await asyncio.open_connection('crawlutron', 8765)\n"
    for relative in ("scripts/api_ingress_sidecar.py", "scripts/egress_proxy_sidecar.py"):
        path = REPO_ROOT / relative
        assert _direct_dial_offenders(parsed_source(source, filename=str(path)), path) == [], relative
    decoy = REPO_ROOT / "scripts" / "sibling_sidecar.py"
    assert _direct_dial_offenders(parsed_source(source, filename=str(decoy)), decoy) == [
        f"scripts/sibling_sidecar.py:1 {_MARKER}"
    ]


def _assert_decoy_fires_home_quiet(source: str) -> None:
    decoy = REPO_ROOT / "tests" / "decoys" / "egress_proxy.py"
    assert _direct_dial_offenders(parsed_source(source, filename=str(decoy)), decoy) == [
        "tests/decoys/egress_proxy.py:1 " + _MARKER
    ]
    home = REPO_ROOT / "packages" / "core" / "src" / "crawlutron" / "transport" / "egress_proxy.py"
    assert _direct_dial_offenders(parsed_source(source, filename=str(home)), home) == []


def test_exemption_is_by_relative_path_not_basename() -> None:
    """A decoy named egress_proxy.py still fires; only the exact home is quiet."""
    _assert_decoy_fires_home_quiet("client = httpx.AsyncClient()\n")


def test_raw_socket_ops_fire_outside_proxy_home() -> None:
    """socket.socket, socket.create_connection and .connect() are raw public dials."""
    assert _direct_dial_offenders(
        parsed_source("s = socket.socket()\n", filename="x/socket_client.py"),
        REPO_ROOT / "x" / "socket_client.py",
    ) == ["x/socket_client.py:1 " + _MARKER]
    assert _direct_dial_offenders(
        parsed_source("socket.create_connection(('example.com', 443))\n", filename="x/cc.py"),
        REPO_ROOT / "x" / "cc.py",
    ) == ["x/cc.py:1 " + _MARKER]
    # socket.socket().connect() fires twice: socket creation + connect, both raw dials.
    assert _direct_dial_offenders(
        parsed_source("socket.socket().connect(('example.com', 443))\n", filename="x/conn.py"),
        REPO_ROOT / "x" / "conn.py",
    ) == [
        "x/conn.py:1 " + _MARKER,
        "x/conn.py:1 " + _MARKER,
    ]


def test_asyncio_open_connection_fires_outside_proxy_home() -> None:
    """asyncio.open_connection is a raw public dial."""
    assert _direct_dial_offenders(
        parsed_source("await asyncio.open_connection('example.com', 443)\n", filename="x/asyncio_conn.py"),
        REPO_ROOT / "x" / "asyncio_conn.py",
    ) == ["x/asyncio_conn.py:1 " + _MARKER]


def test_urllib_request_urlopen_fires_outside_proxy_home() -> None:
    """urllib.request.urlopen is a raw public dial."""
    assert _direct_dial_offenders(
        parsed_source("urllib.request.urlopen('http://example.com/')\n", filename="x/urlopen.py"),
        REPO_ROOT / "x" / "urlopen.py",
    ) == ["x/urlopen.py:1 " + _MARKER]


def test_unproxied_client_construction_fires() -> None:
    """httpx.AsyncClient / curl_cffi AsyncSession without proxy= are refused."""
    assert _direct_dial_offenders(
        parsed_source("client = httpx.AsyncClient()\n", filename="x/unproxied.py"),
        REPO_ROOT / "x" / "unproxied.py",
    ) == ["x/unproxied.py:1 " + _MARKER]
    assert _direct_dial_offenders(
        parsed_source("s = cffi_requests.AsyncSession()\n", filename="x/cffi.py"),
        REPO_ROOT / "x" / "cffi.py",
    ) == ["x/cffi.py:1 " + _MARKER]


def test_proxied_client_construction_stays_clean() -> None:
    """Only egress_proxy_url(...) construction is sanctioned; dict/None/ambient are refused."""
    # proxy= singular with sanctioned call
    proxied = "client = httpx.AsyncClient(proxy=egress_proxy_url(HostPolicy.from_settings(s)))\n"
    assert (
        _direct_dial_offenders(
            parsed_source(proxied, filename="x/proxied.py"), REPO_ROOT / "x" / "proxied.py"
        )
        == []
    )
    # proxies= plural with sanctioned call
    proxies = "client = httpx.AsyncClient(proxies=egress_proxy_url(HostPolicy.from_settings(s)))\n"
    assert (
        _direct_dial_offenders(
            parsed_source(proxies, filename="x/proxies.py"), REPO_ROOT / "x" / "proxies.py"
        )
        == []
    )
    cffi_proxied = "s = cffi_requests.AsyncSession(proxy=egress_proxy_url(policy))\n"
    assert (
        _direct_dial_offenders(
            parsed_source(cffi_proxied, filename="x/cffi_proxied.py"), REPO_ROOT / "x" / "cffi_proxied.py"
        )
        == []
    )


def test_proxy_none_is_refused() -> None:
    """proxy=None is not a sanctioned proxy configuration."""
    source = "client = httpx.AsyncClient(proxy=None)\n"
    assert _direct_dial_offenders(
        parsed_source(source, filename="x/proxy_none.py"), REPO_ROOT / "x" / "proxy_none.py"
    ) == [f"x/proxy_none.py:1 {_MARKER}"]


def test_proxies_empty_dict_is_refused() -> None:
    """proxies={} is not a sanctioned proxy configuration."""
    source = "client = httpx.AsyncClient(proxies={})\n"
    assert _direct_dial_offenders(
        parsed_source(source, filename="x/proxies_empty.py"), REPO_ROOT / "x" / "proxies_empty.py"
    ) == [f"x/proxies_empty.py:1 {_MARKER}"]


def test_proxies_arbitrary_dict_is_refused() -> None:
    """proxies={{'http://': 'http://proxy:8080'}} is not the sanctioned egress_proxy_url form."""
    source = "client = httpx.AsyncClient(proxies={'http://': 'http://proxy:8080'})\n"
    assert _direct_dial_offenders(
        parsed_source(source, filename="x/proxies_arb.py"), REPO_ROOT / "x" / "proxies_arb.py"
    ) == [f"x/proxies_arb.py:1 {_MARKER}"]


def test_proxy_arbitrary_expression_is_refused() -> None:
    """proxy=some_variable is not the sanctioned egress_proxy_url form."""
    source = "proxy_url = 'http://proxy:8080'\nclient = httpx.AsyncClient(proxy=proxy_url)\n"
    assert _direct_dial_offenders(
        parsed_source(source, filename="x/proxy_arb.py"), REPO_ROOT / "x" / "proxy_arb.py"
    ) == [f"x/proxy_arb.py:2 {_MARKER}"]


def test_module_level_httpx_helpers_fire() -> None:
    """httpx.get / httpx.post / httpx.stream dial at call time and are refused."""
    for helper in ("httpx.get", "httpx.post", "httpx.stream", "httpx.request"):
        source = f"{helper}('http://example.test/')\n"
        assert _direct_dial_offenders(
            parsed_source(source, filename="x/helper.py"), REPO_ROOT / "x" / "helper.py"
        ) == [f"x/helper.py:1 {_MARKER}"], helper


def test_requests_and_aiohttp_calls_fire() -> None:
    """requests.* and aiohttp.* outbound calls have no sanctioned proxy shape."""
    for prefix, call in (
        ("requests.", "requests.get('http://example.test/')"),
        ("aiohttp.", "aiohttp.ClientSession()"),
    ):
        source = call + "\n"
        assert _direct_dial_offenders(
            parsed_source(source, filename="x/lib.py"), REPO_ROOT / "x" / "lib.py"
        ) == [f"x/lib.py:1 {_MARKER}"], prefix


def test_decoy_named_egress_proxy_still_fires_for_socket_ops() -> None:
    """A decoy named egress_proxy.py still fires; only the exact home is quiet."""
    _assert_decoy_fires_home_quiet("socket.socket()\n")


#: The documented manual probe dials an arbitrary site with no configured proxy.
_PROBE_SCRIPT = "scripts/probe_session.py"


def _browser_driver_constructions(tree: ast.AST) -> list[ast.Call]:
    """Every ``BrowserDriver(...)`` construction in ``tree``, import aliases resolved."""
    return [
        node
        for node in call_nodes(tree)
        if resolved_call_name(tree, node).rsplit(".", 1)[-1] == "BrowserDriver"
    ]


def _states_allow_direct_egress(call: ast.Call) -> bool:
    """Whether ``call`` passes the literal ``allow_direct_egress=True`` escape."""
    return any(
        keyword.arg == "allow_direct_egress"
        and isinstance(keyword.value, ast.Constant)
        and keyword.value.value is True
        for keyword in call.keywords
    )


def test_direct_dial_scan_streams_without_retaining_ast_caches() -> None:
    """Path-only 687-file scan returns all-zero counts with empty caches; kills M10 and M14."""
    from tests.invariants._cache_walk_probe import assert_scan_leaves_no_walk_caches

    # +3 from #2408 split (office_markup/sanitize, pdf_scan).
    assert len(_DIRECT_DIAL_SURFACE_PATHS) == 687 and len(set(_DIRECT_DIAL_SURFACE_PATHS)) == 687
    counts = assert_scan_leaves_no_walk_caches(_counts)
    assert sum(counts.values()) == 0, f"direct dials appeared in the streamed scan: {counts}"


def test_the_admitted_probe_dialer_states_its_direct_egress_intent() -> None:
    """The documented probe command launches with no settings, so it must opt in.

    Dropping the explicit escape turns it into DirectEgressRefused for an operator.
    """
    from tests._walk_primitives import _streamed_trees

    probe_path = REPO_ROOT / _PROBE_SCRIPT
    assert probe_path in set(_DIRECT_DIAL_SURFACE_PATHS), f"{_PROBE_SCRIPT} is outside the direct-dial walk"
    tree = next(tree for _path, tree in _streamed_trees((probe_path,)))
    calls = _browser_driver_constructions(tree)
    assert calls, f"{_PROBE_SCRIPT} constructs no BrowserDriver: this gate now proves nothing"
    missing = [call for call in calls if not _states_allow_direct_egress(call)]
    assert not missing, (
        f"{_PROBE_SCRIPT}: BrowserDriver(...) at line {missing[0].lineno} must pass "
        "allow_direct_egress=True; the documented probe dials with no configured proxy"
    )


def test_the_direct_egress_escape_detector_discriminates() -> None:
    """Omitting the kwarg, passing False, and passing a non-literal must all be seen."""
    for source, expected in (
        ("driver = BrowserDriver(allow_direct_egress=True)\n", True),
        ("driver = BrowserDriver(allow_direct_egress=False)\n", False),
        ("driver = BrowserDriver()\n", False),
        ("driver = BrowserDriver(settings=settings)\n", False),
        ("driver = BrowserDriver(allow_direct_egress=flag)\n", False),
    ):
        call = _browser_driver_constructions(parsed_source(source))[0]
        assert _states_allow_direct_egress(call) is expected, source


def test_governed_paths_honours_exclude() -> None:
    """M6: _governed_paths honours exclude instead of discarding it."""
    base = _governed_paths().paths
    narrowed = _governed_paths(exclude=frozenset({"console.py"})).paths
    assert any(path.name == "console.py" for path in base), "base governed paths must include console.py"
    assert all(path.name != "console.py" for path in narrowed), "excluded path must not be governed"
    assert set(narrowed) == {path for path in base if path.name != "console.py"}
