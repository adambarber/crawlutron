"""Lock-scope and timeout-release probes for the pinned_dns saturation accounting.

The registry and pending counter are read or written only inside ``with _DNS_LOCK:``,
and the executor submit stays outside it; the source is parsed so no race is needed.
"""

from __future__ import annotations

import ast
import concurrent.futures
import socket
import threading

import pytest

import crawlutron.transport.pinned_dns as pt
from crawlutron.runtime import process_state
from tests._clocks import HANG_GUARD_SECONDS
from tests._walk_primitives import canonical_tree
from tests.chokepoint_paths import REPO_ROOT

_PATH = "packages/core/src/crawlutron/transport/pinned_dns.py"
_STATE = frozenset({"_dns_futures", "_dns_pending"})


def _module_targets(tree: ast.Module) -> set[int]:
    """Ids of top-level assignment targets that define the protected state."""
    found: set[int] = set()
    for node in tree.body:
        targets: list[ast.expr] = []
        if isinstance(node, ast.AnnAssign):
            targets.append(node.target)
        elif isinstance(node, ast.Assign):
            targets.extend(node.targets)
        for target in targets:
            if isinstance(target, ast.Name) and target.id in _STATE:
                found.add(id(target))
    return found


def _is_lock_with(node: ast.With) -> bool:
    """Whether a with statement's context is the module lock."""
    return any(
        isinstance(item.context_expr, ast.Name) and item.context_expr.id == "_DNS_LOCK" for item in node.items
    )


def _lock_scope_offenders(tree: ast.Module) -> list[str]:
    """Every state access outside ``with _DNS_LOCK:`` and any locked submit."""
    allowed = _module_targets(tree)
    offenders: list[str] = []

    def visit(node: ast.AST, inside: bool) -> None:
        if isinstance(node, ast.With):
            locked = inside or _is_lock_with(node)
            for item in node.items:
                visit(item.context_expr, inside)
                if item.optional_vars is not None:
                    visit(item.optional_vars, inside)
            for stmt in node.body:
                visit(stmt, locked)
            return
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            body = node.body if isinstance(node.body, list) else [node.body]
            body_ids = {id(child) for child in body}
            for child in ast.iter_child_nodes(node):
                if id(child) not in body_ids:
                    visit(child, inside)
            for child in body:
                visit(child, False)
            return
        if isinstance(node, ast.Call) and inside:
            func = node.func
            if (
                isinstance(func, ast.Attribute)
                and func.attr == "submit"
                and isinstance(func.value, ast.Name)
                and func.value.id == "_DNS_EXECUTOR"
            ):
                offenders.append(f"{node.lineno}: _DNS_EXECUTOR.submit inside with _DNS_LOCK")
        if isinstance(node, ast.Name) and node.id in _STATE and not inside and id(node) not in allowed:
            offenders.append(f"{node.lineno}: {node.id} accessed outside with _DNS_LOCK")
        for child in ast.iter_child_nodes(node):
            visit(child, inside)

    visit(tree, False)
    return offenders


def _lock_constructor(tree: ast.Module) -> str | None:
    """The dotted constructor assigned to the module lock."""
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == "_DNS_LOCK" for t in node.targets):
            continue
        value = node.value
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute):
            owner = value.func.value
            if isinstance(owner, ast.Name):
                return f"{owner.id}.{value.func.attr}"
    return None


def test_registry_state_is_accessed_only_under_the_module_lock() -> None:
    """Every registry/pending reference sits inside ``with _DNS_LOCK:``.

    Mutant killers: dropping the lock around check, reservation, rollback,
    registration, callback, cleanup, reset, _has or snapshot names its line.
    """
    tree = canonical_tree(REPO_ROOT / _PATH)
    offenders = _lock_scope_offenders(tree)
    assert not offenders, "state touched outside with _DNS_LOCK:\n" + "\n".join(offenders)


def test_the_dns_lock_is_reentrant() -> None:
    """The done callback discards inline under the held lock; a plain Lock wedges it.

    Mutant killer: threading.RLock changed to threading.Lock.
    """
    tree = canonical_tree(REPO_ROOT / _PATH)
    constructor = _lock_constructor(tree)
    assert constructor == "threading.RLock", f"_DNS_LOCK must be threading.RLock, found {constructor}"


def _install_public_resolver(monkeypatch, cap: int) -> None:
    """Install the DNS cap and a deterministic public getaddrinfo answer."""
    monkeypatch.setattr(pt, "DNS_WORKERS", cap)
    answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_args, **_kwargs: answer)


def test_sync_timeout_cancels_a_pending_future_and_frees_its_slot(monkeypatch) -> None:
    """A pending sync future cancelled on timeout releases exactly one slot.

    Mutant killer: dropping future.cancel() leaves the pending future registered,
    so the next resolve refuses saturated instead of resolving.
    """
    _install_public_resolver(monkeypatch, 1)
    real_submit = concurrent.futures.ThreadPoolExecutor.submit
    real_wait = concurrent.futures.wait
    pending: concurrent.futures.Future[object] = concurrent.futures.Future()
    monkeypatch.setattr(concurrent.futures.ThreadPoolExecutor, "submit", lambda *_args, **_kwargs: pending)
    monkeypatch.setattr(concurrent.futures, "wait", lambda fs, timeout=None: (set(), set(fs)))
    with pytest.raises(pt.ResolverBudgetExceeded, match="budget"):
        pt.bounded_addrinfo("slow.test")
    assert pending.cancelled()
    assert pt.dns_in_flight_resolves() == 0
    monkeypatch.setattr(concurrent.futures.ThreadPoolExecutor, "submit", real_submit)
    monkeypatch.setattr(concurrent.futures, "wait", real_wait)
    assert pt.bounded_addrinfo("after.test") == ["93.184.216.34"]


def test_state_probe_sees_a_parked_submit_reservation(monkeypatch) -> None:
    """The state probe reports a reserved slot while submit is parked.

    Mutant killer: dropping _dns_pending from _has hides the parked reservation.
    """
    _install_public_resolver(monkeypatch, 1)
    entered = threading.Event()
    release = threading.Event()
    real_submit = concurrent.futures.ThreadPoolExecutor.submit

    def gated_submit(self, fn, /, *args, **kwargs):
        entered.set()
        assert release.wait(HANG_GUARD_SECONDS), "gated submit never released"
        return real_submit(self, fn, *args, **kwargs)

    monkeypatch.setattr(concurrent.futures.ThreadPoolExecutor, "submit", gated_submit)
    result: list[list[str]] = []

    def call() -> None:
        result.append(pt.bounded_addrinfo("parked.test"))

    worker = threading.Thread(target=call, daemon=True)
    worker.start()
    try:
        assert entered.wait(HANG_GUARD_SECONDS), "submit never entered"
        assert pt.dns_in_flight_resolves() == 0
        assert process_state.owner_has_state("crawlutron.transport.pinned_dns") is True
    finally:
        release.set()
        worker.join(HANG_GUARD_SECONDS)
    assert not worker.is_alive()
    assert result == [["93.184.216.34"]]
