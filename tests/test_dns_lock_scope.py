"""Lock-scope, hang-guard and timeout-release probes for the DNS saturation accounting.

The registry and pending counter are read or written only inside ``with _DNS_LOCK:``;
submit, done-callback registration and future cancellation stay outside it.
"""

from __future__ import annotations

import ast
import concurrent.futures
import enum
import socket
import threading
from dataclasses import dataclass

import pytest

import crawlutron.transport.pinned_dns as pt
from crawlutron.runtime import process_state
from tests._clocks import HANG_GUARD_SECONDS
from tests._fetcher_factories import run_isolated_probe
from tests._walk_primitives import canonical_tree
from tests.chokepoint_paths import REPO_ROOT


@dataclass(frozen=True)
class _Raised:
    error: BaseException


@dataclass
class _RaisedRecord:
    outcome: _Raised | None = None


_PATH = "packages/core/src/crawlutron/transport/pinned_dns.py"
_LOCK_NAME = "_DNS_LOCK"
_EXECUTOR_NAME = "_DNS_EXECUTOR"
_LOCK_CONSTRUCTOR = "threading.Lock"
_STATE = frozenset({"_dns_futures", "_dns_pending"})
_DEAD_CACHE_NAMES = frozenset(
    {
        "_DNS_CACHE",
        "_DNS_TTL",
        "_DNS_CACHE_MAX",
        "_resolve_ips",
        "use_cache",
        "BoundedTTLCache",
        "bounded_ttl",
    }
)


class _Violation(enum.Enum):
    """The structural lock-discipline violation an AST guard found."""

    STATE = enum.auto()
    SUBMIT = enum.auto()
    CALLBACK = enum.auto()
    CANCEL = enum.auto()


_LOCKED_CALLS: dict[str, tuple[_Violation, str]] = {
    "add_done_callback": (_Violation.CALLBACK, "add_done_callback"),
    "cancel": (_Violation.CANCEL, "cancel"),
}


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
        isinstance(item.context_expr, ast.Name) and item.context_expr.id == _LOCK_NAME for item in node.items
    )


def _lock_scope_offenders(tree: ast.Module) -> list[tuple[_Violation, str]]:
    """Every state access outside ``with _DNS_LOCK:`` and any locked call."""
    allowed = _module_targets(tree)
    offenders: list[tuple[_Violation, str]] = []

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
            if isinstance(func, ast.Attribute):
                locked_call = _LOCKED_CALLS.get(func.attr)
                if locked_call is not None:
                    kind, label = locked_call
                    offenders.append((kind, f"{node.lineno}: {label} inside with {_LOCK_NAME}"))
                elif (
                    func.attr == "submit"
                    and isinstance(func.value, ast.Name)
                    and func.value.id == _EXECUTOR_NAME
                ):
                    offenders.append(
                        (
                            _Violation.SUBMIT,
                            f"{node.lineno}: {_EXECUTOR_NAME}.submit inside with {_LOCK_NAME}",
                        )
                    )
        if isinstance(node, ast.Name) and node.id in _STATE and not inside and id(node) not in allowed:
            offenders.append(
                (_Violation.STATE, f"{node.lineno}: {node.id} accessed outside with {_LOCK_NAME}")
            )
        for child in ast.iter_child_nodes(node):
            visit(child, inside)

    visit(tree, False)
    return offenders


def _lock_constructor(tree: ast.Module) -> str | None:
    """The dotted constructor assigned to the module lock."""
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == _LOCK_NAME for t in node.targets):
            continue
        value = node.value
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute):
            owner = value.func.value
            if isinstance(owner, ast.Name):
                return f"{owner.id}.{value.func.attr}"
    return None


def _lock_rebindings(tree: ast.Module) -> list[int]:
    """Every line where _DNS_LOCK is bound or deleted, bare or as an attribute."""
    found: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Name, ast.Attribute)) or not isinstance(node.ctx, (ast.Store, ast.Del)):
            continue
        if (node.id if isinstance(node, ast.Name) else node.attr) == _LOCK_NAME:
            found.append(node.lineno)
    return sorted(found)


def test_registry_state_is_accessed_only_under_the_module_lock() -> None:
    """Every registry/pending reference sits inside ``with _DNS_LOCK:``.

    Mutant killers: lock removal or a locked submit/add_done_callback/cancel
    names its line.
    """
    tree = canonical_tree(REPO_ROOT / _PATH)
    violations = _lock_scope_offenders(tree)
    assert not violations, "state touched outside with _DNS_LOCK:\n" + "\n".join(
        detail for _, detail in violations
    )


def test_callbacks_and_cancels_run_outside_the_lock() -> None:
    """Done callbacks and future cancels must never re-enter _DNS_LOCK.

    Mutant killers: moving future.add_done_callback or future.cancel inside a
    with _DNS_LOCK block names its line.
    """
    tree = canonical_tree(REPO_ROOT / _PATH)
    offenders = [
        detail
        for kind, detail in _lock_scope_offenders(tree)
        if kind in {_Violation.CALLBACK, _Violation.CANCEL}
    ]
    assert not offenders, "callback or cancel under _DNS_LOCK:\n" + "\n".join(offenders)


def _identifier_names(tree: ast.AST) -> set[str]:
    """Every identifier an AST can carry, read from each identifier-bearing field."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, ast.keyword) and node.arg is not None:
            names.add(node.arg)
        elif isinstance(node, ast.alias):
            names.update(node.name.split("."))
            if node.asname is not None:
                names.add(node.asname)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.ExceptHandler) and node.name is not None:
            names.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            names.update(node.names)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name is not None:
            names.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest is not None:
            names.add(node.rest)
        elif isinstance(node, ast.MatchClass):
            names.update(node.kwd_attrs)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            names.update(node.module.split("."))
        elif isinstance(node, ast.TypeVar):
            names.add(node.name)
        elif isinstance(node, (ast.TypeVarTuple, ast.ParamSpec)):
            names.add(node.name)
    return names


def _dead_cache_offenders(tree: ast.AST) -> list[str]:
    """Every identifier in any AST identifier field matching the deleted cache surface."""
    return sorted(name for name in _identifier_names(tree) if name in _DEAD_CACHE_NAMES)


_EXPECTED_HAS_RETURN = ast.parse("bool(_dns_futures) or bool(_dns_pending)", mode="eval").body


def test_the_dead_dns_cache_surface_is_gone_and_has_is_live_only() -> None:
    """Deleted cache names are absent from every AST field and _has is exact.

    Mutant killers cover cache/use_cache identifiers in every identifier field,
    including dotted import components, and any other _has return shape.
    """
    tree = canonical_tree(REPO_ROOT / _PATH)
    assert not _dead_cache_offenders(tree), _dead_cache_offenders(tree)
    has_fn = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_has")
    returns = [node for node in ast.walk(has_fn) if isinstance(node, ast.Return)]
    assert len(returns) == 1
    value = returns[0].value
    assert value is not None
    assert ast.dump(value) == ast.dump(_EXPECTED_HAS_RETURN)


_IDENTIFIER_SHAPE_SOURCES = (
    "x = _DNS_CACHE\n",
    "def f(_DNS_CACHE):\n    pass\n",
    "f(use_cache=False)\n",
    "obj._DNS_CACHE\n",
    "import _DNS_CACHE\n",
    "import ok as _DNS_CACHE\n",
    "import _DNS_CACHE as ok\n",
    "def _DNS_CACHE():\n    pass\n",
    "async def _DNS_CACHE():\n    pass\n",
    "class _DNS_CACHE:\n    pass\n",
    "try:\n    pass\nexcept Exception as _DNS_CACHE:\n    pass\n",
    "def f():\n    global _DNS_CACHE\n",
    "def f():\n    nonlocal _DNS_CACHE\n",
    "match x:\n    case _DNS_CACHE:\n        pass\n",
    "match x:\n    case [*_DNS_CACHE]:\n        pass\n",
    "match x:\n    case {**_DNS_CACHE}:\n        pass\n",
    "match x:\n    case object(use_cache=1):\n        pass\n",
    "from use_cache import x\n",
    "def f[_DNS_CACHE]():\n    pass\n",
    "def f[*_DNS_CACHE](): pass\n",
    "def f[**_DNS_CACHE](): pass\n",
    "import x._DNS_CACHE\n",
    "from x._DNS_CACHE import y\n",
    "import x._DNS_CACHE as ok\n",
    "from crawlutron.safety.bounded_ttl import BoundedTTLCache\n",
    "import crawlutron.safety.bounded_ttl\n",
    "from x import BoundedTTLCache\n",
)

_QUIET_IDENTIFIER_SHAPE_SOURCES = (
    "import x._DNS_CACHE_other\n",
    "from x._DNS_CACHE_other import y\n",
    "from x.bounded_ttl_other import BoundedTTLCacheOther\n",
)


@pytest.mark.parametrize("source", _IDENTIFIER_SHAPE_SOURCES)
def test_dead_cache_identifier_fields_are_all_scanned(source: str) -> None:
    """Every identifier-bearing AST field is covered by the dead-cache scanner."""
    assert _dead_cache_offenders(ast.parse(source))


@pytest.mark.parametrize("source", _QUIET_IDENTIFIER_SHAPE_SOURCES)
def test_dead_cache_scanner_spares_other_suffix_components(source: str) -> None:
    """A longer dotted component is not the deleted cache name."""
    assert _dead_cache_offenders(ast.parse(source)) == []


def test_the_dns_lock_is_a_single_plain_lock() -> None:
    """The lock is plain and assigned once; callbacks and cancels run outside it.

    Mutant killers: Lock changed to RLock, a second _DNS_LOCK assignment, or a
    rebinding inside a function.
    """
    tree = canonical_tree(REPO_ROOT / _PATH)
    constructor = _lock_constructor(tree)
    assert constructor == _LOCK_CONSTRUCTOR, f"_DNS_LOCK must be {_LOCK_CONSTRUCTOR}, found {constructor}"
    rebindings = _lock_rebindings(tree)
    assert len(rebindings) == 1, f"_DNS_LOCK must be assigned exactly once, found lines {rebindings}"


def _install_public_resolver(monkeypatch, cap: int) -> None:
    """Install the DNS cap and a deterministic public getaddrinfo answer."""
    monkeypatch.setattr(pt, "DNS_WORKERS", cap)
    answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_args, **_kwargs: answer)


def _scripted_pending(monkeypatch):
    """Install a pending submit future and return it with the real submit/wait."""
    real_submit = concurrent.futures.ThreadPoolExecutor.submit
    real_wait = concurrent.futures.wait
    pending: concurrent.futures.Future[object] = concurrent.futures.Future()
    monkeypatch.setattr(concurrent.futures.ThreadPoolExecutor, "submit", lambda *_args, **_kwargs: pending)
    return pending, real_submit, real_wait


def _restore_submit_and_wait(monkeypatch, real_submit, real_wait) -> None:
    """Restore the real executor submit and futures wait after a scripted row."""
    monkeypatch.setattr(concurrent.futures.ThreadPoolExecutor, "submit", real_submit)
    monkeypatch.setattr(concurrent.futures, "wait", real_wait)


def _assert_pending_cancelled_and_restored(monkeypatch, pending, real_submit, real_wait) -> None:
    """Assert a pending future was cancelled, its slot freed, and real doors restored."""
    assert pending.cancelled()
    assert pt.dns_in_flight_resolves() == 0
    _restore_submit_and_wait(monkeypatch, real_submit, real_wait)
    assert pt.bounded_addrinfo("after.test") == ["93.184.216.34"]


def test_sync_timeout_cancels_a_pending_future_and_frees_its_slot(monkeypatch) -> None:
    """A pending sync future cancelled on timeout releases exactly one slot.

    Mutant killer: dropping future.cancel() leaves the pending future registered,
    so the next resolve refuses saturated instead of resolving.
    """
    _install_public_resolver(monkeypatch, 1)
    pending, real_submit, real_wait = _scripted_pending(monkeypatch)
    monkeypatch.setattr(concurrent.futures, "wait", lambda fs, timeout=None: (set(), set(fs)))
    with pytest.raises(pt.ResolverBudgetExceeded, match="budget"):
        pt.bounded_addrinfo("slow.test")
    _assert_pending_cancelled_and_restored(monkeypatch, pending, real_submit, real_wait)


def test_wait_interrupt_cancels_a_pending_future_and_frees_its_slot(monkeypatch) -> None:
    """A pending future interrupted during wait is cancelled so its slot is freed.

    Mutant killers: no cancel/discard leaves it registered; discard without
    cancel leaves the queued future uncancelled.
    """
    _install_public_resolver(monkeypatch, 1)
    pending, real_submit, real_wait = _scripted_pending(monkeypatch)

    def interrupted_wait(_fs, timeout=None):
        raise KeyboardInterrupt("wait interrupted")

    monkeypatch.setattr(concurrent.futures, "wait", interrupted_wait)
    with pytest.raises(KeyboardInterrupt, match="wait interrupted"):
        pt.bounded_addrinfo("pending.test")
    _assert_pending_cancelled_and_restored(monkeypatch, pending, real_submit, real_wait)


def _reset_cancel_probe() -> None:
    """Child entry: reset cancels a pending resolve while wait cooperatively parks."""
    patcher = pytest.MonkeyPatch()
    patcher.setattr(pt, "DNS_WORKERS", 1)
    patcher.setattr(pt, "DNS_WAIT_SECONDS", 2.0)
    pending = _scripted_pending(patcher)[0]
    wait_called = threading.Event()

    def cooperative_wait(fs, timeout=None):
        wait_called.set()
        future = next(iter(fs))
        finished = threading.Event()
        future.add_done_callback(lambda _completed: finished.set())
        if not finished.wait(timeout if timeout is not None else HANG_GUARD_SECONDS):
            return set(), set(fs)
        return {future}, set()

    patcher.setattr(concurrent.futures, "wait", cooperative_wait)
    outcome = _RaisedRecord()

    def run() -> None:
        try:
            pt.bounded_addrinfo("pending.test")
        except BaseException as exc:
            outcome.outcome = _Raised(exc)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    assert wait_called.wait(HANG_GUARD_SECONDS), "resolver never reached wait"
    assert pt.dns_in_flight_resolves() == 1
    process_state.reset_all_process_state()
    worker.join(HANG_GUARD_SECONDS)
    assert not worker.is_alive(), "pending resolve never finished after reset cancel"
    assert pending.cancelled()
    assert isinstance(outcome.outcome, _Raised), outcome
    assert isinstance(outcome.outcome.error, concurrent.futures.CancelledError), outcome
    assert pt.dns_in_flight_resolves() == 0


def test_reset_cancels_a_pending_future_so_wait_reports_cancelled() -> None:
    """Reset cancels a queued future outside the lock; the caller sees CancelledError.

    Mutant killers: dropping the cancel makes the child hit its budget; calling
    cancel under _DNS_LOCK wedges the isolated daemon child past its hang guard.
    """
    run_isolated_probe(_reset_cancel_probe, "the reset-cancel probe child")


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
