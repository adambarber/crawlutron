"""The proxy's dial marker is evidence only on plain-HTTP absolute-form responses."""

from __future__ import annotations

import ast
import asyncio
from collections.abc import Mapping

import httpx
import pytest
from curl_cffi.requests.exceptions import RequestException
from curl_cffi.requests.models import STREAM_END

from crawlutron.models.webhook_target import WebhookTarget
from crawlutron.runtime import process_state
from crawlutron.service import webhooks
from crawlutron.transport import http_client_pool, pooled_cffi, pooled_clients
from crawlutron.transport.cffi_transport import CffiTransport
from crawlutron.transport.transport import FetchRequest
from safe_url.host_policy import HostPolicy
from tests._egress_harness import proxy_refusing_dials, reset_pools
from tests._policy_factories import canonical
from tests._walk_primitives import (
    canonical_tree,
    discovered_files,
    enclosing_function,
    nodes_of,
    offender_at,
    parent_map,
    parsed_source,
)
from tests.chokepoint_paths import REPO_ROOT, TRANSPORT_DIR, relative_posix

_MARKER = "x-crawlutron-egress-refusal"
_FAKE = "dial-failed"
_LOGICAL = "logical.example"


def _mock_http_client(monkeypatch, answer) -> None:
    """Build the real pooled facade over an httpx MockTransport answer."""
    real_client = httpx.AsyncClient

    def factory(**kwargs: object) -> httpx.AsyncClient:
        return real_client(transport=httpx.MockTransport(answer))

    monkeypatch.setattr(pooled_clients.httpx, "AsyncClient", factory)


def _cffi_response(headers: Mapping[str, str], body: bytes = b"origin-cffi"):
    """A curl_cffi-shaped streamed response answering one terminal body."""

    class _Response:
        status_code = 200

        def __init__(self) -> None:
            self.headers = headers
            self.queue: asyncio.Queue[object] = asyncio.Queue()
            self.queue.put_nowait(body)
            self.queue.put_nowait(STREAM_END)

        async def aclose(self) -> None:
            return None

    return _Response()


def _mock_cffi_session(monkeypatch, response) -> None:
    class _Session:
        async def get(self, *args: object, **kwargs: object):
            return response

    monkeypatch.setattr(http_client_pool, "get_cffi_session", lambda: _Session())


def _origin_answer(seen, content=b"", *, status: int = 200):
    def answer(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, headers={_MARKER: _FAKE}, content=content)

    return answer


async def test_https_origin_marker_is_yielded_by_pooled_httpx(monkeypatch) -> None:
    """An HTTPS origin's marker is origin data, never a proxy ConnectError."""
    seen: list[httpx.Request] = []
    _mock_http_client(monkeypatch, _origin_answer(seen, b"origin-httpx"))
    process_state.reset_all_process_state()
    try:
        facade = http_client_pool.get_async_http_client()
        request = FetchRequest(headers={}, url=canonical(f"https://{_LOGICAL}/page"), timeout_seconds=5.0)
        async with facade.stream("GET", request) as response:
            status = response.status_code
            body = await response.aread()
            marker = response.headers.get(_MARKER)
    finally:
        await reset_pools()
    assert status == 200
    assert body == b"origin-httpx"
    assert marker == _FAKE
    assert len(seen) == 1


async def test_https_origin_marker_is_yielded_by_cffi(monkeypatch) -> None:
    """An HTTPS origin's marker must not trigger the httpx fallback."""
    _mock_cffi_session(monkeypatch, _cffi_response({_MARKER: _FAKE}))
    request = FetchRequest(headers={}, url=canonical(f"https://{_LOGICAL}/page"), timeout_seconds=5.0)
    result = await CffiTransport().fetch(request, max_bytes=1024)
    assert result.status_code == 200
    assert result.body == b"origin-cffi"


async def test_https_webhook_marker_is_delivered_once(monkeypatch) -> None:
    """A hostile HTTPS receiver cannot turn one signed POST into retry storms."""
    posts: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        posts.append(request)
        return httpx.Response(200, headers={_MARKER: _FAKE}, content=b"{}")

    _mock_http_client(monkeypatch, answer)
    monkeypatch.setattr(webhooks, "WEBHOOK_BACKOFF_BASE_MS", 0)
    process_state.reset_all_process_state()
    try:
        await webhooks.post_webhook(
            WebhookTarget.admit("https://webhook.example.com/cb", host_policy=HostPolicy.unrestricted()),
            {"results": []},
        )
    finally:
        await reset_pools()
    assert len(posts) == 1, f"the signed payload was posted {len(posts)} times"


async def test_http_origin_marker_still_raises_connect_error(monkeypatch) -> None:
    """A plain-HTTP proxy refusal keeps its transport-error meaning."""

    process_state.reset_all_process_state()
    _mock_http_client(monkeypatch, _origin_answer(None, status=502))
    try:
        facade = http_client_pool.get_async_http_client()
        request = FetchRequest(headers={}, url=canonical(f"http://{_LOGICAL}/page"), timeout_seconds=5.0)
        with pytest.raises(httpx.ConnectError, match="egress proxy could not reach the pinned target"):
            async with facade.stream("GET", request):
                pass
    finally:
        await reset_pools()


async def test_cffi_http_origin_marker_still_raises_request_exception(monkeypatch) -> None:
    """The cffi family keeps falling back on a plain-HTTP proxy refusal."""
    response = _cffi_response({_MARKER: _FAKE})
    response.status_code = 502
    _mock_cffi_session(monkeypatch, response)
    request = FetchRequest(headers={}, url=canonical(f"http://{_LOGICAL}/page"), timeout_seconds=5.0)
    with pytest.raises(RequestException, match="egress proxy could not reach the pinned target"):
        await CffiTransport().fetch(request, max_bytes=1024)


async def test_https_connect_failure_stays_a_transport_error(monkeypatch) -> None:
    """A genuine HTTPS dial refusal is still a CONNECT failure, never a 200 page."""
    async with proxy_refusing_dials(monkeypatch, pooled_cffi):
        request = FetchRequest(headers={}, url=canonical(f"https://{_LOGICAL}/page"), timeout_seconds=5.0)
        with pytest.raises(RequestException):
            await CffiTransport().fetch(request, max_bytes=1024)


# --- banned invariant: client marker classification has exactly one scheme-aware door ---

_DOOR_FILE = "packages/core/src/crawlutron/transport/transport.py"
_DOOR_METHOD = "is_proxy_dial_failure"


def _folded_constant(node: ast.AST) -> object | None:
    """Fold a literal Add chain to one constant; None for anything dynamic."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _folded_constant(node.left), _folded_constant(node.right)
        if isinstance(left, str) and isinstance(right, str):
            return left + right
    return None


def _marker_names(tree: ast.Module) -> set[str]:
    """Module constants holding the marker, so indirection cannot dodge the gate."""
    names: set[str] = set()
    targets: list[ast.expr]
    value: ast.expr | None
    for node in list(tree.body):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        if value is None or _folded_constant(value) != _MARKER:
            continue
        names.update(target.id for target in targets if isinstance(target, ast.Name))
    return names


def _is_marker(node: ast.AST, names: set[str]) -> bool:
    """True when an expression carries the marker directly or by module constant."""
    if _folded_constant(node) == _MARKER:
        return True
    return isinstance(node, ast.Name) and node.id in names


def _direct_marker_sites_offenders(tree: ast.Module, relative: str) -> list[str]:
    """Direct marker comparisons and header lookups outside the named door."""
    names = _marker_names(tree)
    parents = parent_map(tree)
    found: list[str] = []
    for node in nodes_of(tree):
        if isinstance(node, ast.Call):
            used = [_is_marker(arg, names) for arg in node.args]
            used.extend(_is_marker(kw.value, names) for kw in node.keywords)
        elif isinstance(node, ast.Compare):
            used = [_is_marker(node.left, names)]
            used.extend(_is_marker(c, names) for c in node.comparators)
        elif isinstance(node, ast.Subscript):
            used = [_is_marker(node.slice, names)]
        else:
            continue
        if not any(used):
            continue
        owner = enclosing_function(node, parents)
        if relative == _DOOR_FILE and owner is not None and owner.name == _DOOR_METHOD:
            continue
        found.append(offender_at(REPO_ROOT / relative, node, "scheme-blind marker lookup"))
    return found


def _synthetic_client(method: str, relative: str) -> ast.Module:
    """A synthetic client method with a direct marker lookup, for admission decoys."""
    source = (
        f'class FetchRequest:\n    def {method}(self, headers):\n        return headers.get("{_MARKER}")\n'
    )
    return parsed_source(source, filename=relative)


def test_no_scheme_blind_marker_check_outside_the_door() -> None:
    """Every client marker classification funnels through FetchRequest.is_proxy_dial_failure."""
    sources = discovered_files(TRANSPORT_DIR, "*.py")
    assert sources, f"empty transport scan root: {TRANSPORT_DIR}"
    found = [
        offense
        for path in sources
        for offense in _direct_marker_sites_offenders(canonical_tree(path), relative_posix(path))
    ]
    assert found == [], "scheme-blind marker checks must use the door:\n" + "\n".join(found)


def test_the_door_path_is_admitted_but_an_identically_named_sibling_is_refused() -> None:
    """Admission is by exact relative path, never by the door file's basename."""
    tree = _synthetic_client(_DOOR_METHOD, _DOOR_FILE)
    assert _direct_marker_sites_offenders(tree, _DOOR_FILE) == []
    sibling = "packages/core/src/crawlutron/transport/sibling/transport.py"
    found = _direct_marker_sites_offenders(tree, sibling)
    assert found, "an identically named sibling path inherited the door admission"
    assert "transport/sibling/transport.py:3" in found[0], found


def test_the_door_path_rejects_a_sibling_method() -> None:
    """The door method name is load-bearing; a scheme-blind sibling is refused."""
    tree = _synthetic_client("classify_without_scheme", _DOOR_FILE)
    found = _direct_marker_sites_offenders(tree, _DOOR_FILE)
    assert found, "a scheme-blind method at the door path was admitted"
    assert "transport.py:3" in found[0], found


def _assert_client_marker_refused(source: str, line: int, message: str) -> None:
    """Parse one client shape and require the gate to name its marker lookup."""
    relative = "packages/core/src/crawlutron/transport/client.py"
    tree = parsed_source(source, filename=relative)
    found = _direct_marker_sites_offenders(tree, relative)
    assert found, message
    assert f"client.py:{line}" in found[0], found


def test_a_marker_constant_lookup_is_a_direct_check() -> None:
    """Indirection through the proxy's constant does not hide a client-side check."""
    _assert_client_marker_refused(
        f'_REFUSAL_HEADER = "{_MARKER}"\n\ndef classify(headers):\n    return headers.get(_REFUSAL_HEADER)\n',
        line=4,
        message="a marker lookup through a module constant escaped the gate",
    )


def test_an_annotated_marker_constant_is_a_direct_check() -> None:
    """An annotated module constant does not dodge the gate (#1479)."""
    _assert_client_marker_refused(
        f'_REFUSAL_HEADER: str = "{_MARKER}"\n\n'
        "def classify(headers):\n    return headers.get(_REFUSAL_HEADER)\n",
        line=4,
        message="an annotated marker constant escaped the gate",
    )


@pytest.mark.parametrize(
    ("source", "line"),
    [
        ('def classify(headers):\n    return headers.get("x-crawlutron-" + "egress-refusal")\n', 2),
        (
            '_REFUSAL_HEADER = "x-crawlutron-" + "egress-refusal"\n\n'
            "def classify(headers):\n    return headers.get(_REFUSAL_HEADER)\n",
            4,
        ),
    ],
    ids=["concat-in-call", "concat-built-constant"],
)
def test_a_concat_built_marker_is_a_direct_check(source: str, line: int) -> None:
    """A literal concat-built marker does not dodge the gate (#1479)."""
    _assert_client_marker_refused(source, line=line, message="a concat-built marker escaped the gate")
