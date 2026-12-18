"""One registry owns every module holding state that outlives a call: no module exports a hand-copied
``reset_process_state`` pair; each registers a private reset/probe with the leaf's
``safe_url.process_state``, and the harness drives the one seam.
"""

from __future__ import annotations

import ast
import importlib
from collections.abc import Callable
from typing import cast

import pytest

from crawlutron.runtime import process_state

# Registered owners the registry tests reach into directly (these pin the names).
# One registry serves both packages: core's modules and safe_url's own both register here.
KNOWN = (
    "crawlutron.runtime.capacity_sensing",
    "crawlutron.orchestration.engine",
    "crawlutron.transport.cache",
    "crawlutron.transport.content_cache",
    "crawlutron.transport.fetch_helpers",
    "crawlutron.transport.browser_cookies",
    "crawlutron.transport.cookie_jar",
    "crawlutron.transport.pooled_clients",
    "crawlutron.transport.pinned_dns",
    "crawlutron.transport.robots",
    "crawlutron.transport.egress_proxy",
    "crawlutron.transport.egress_proxy_runtime",
    "crawlutron.transport.pooled_cffi",
    "crawlutron.transport.scheduler_politeness",
    "crawlutron.service.webhooks",
    "crawlutron.storage.sqlite_store",
    "crawlutron.storage.url_admission_memo",
    "crawlutron.service.async_crawl_runner",
    "crawlutron.service.job_lifecycle",
    "crawlutron.runtime.metrics",
    "safe_url.host_policy",
)


def _module_level_state(module: ast.Module) -> set[str]:
    """Names bound once at module level and therefore shared by every caller."""
    bound: set[str] = set()
    for node in module.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            bound.update(t.id for t in targets if isinstance(t, ast.Name))
    return bound


@pytest.mark.parametrize("module_path", KNOWN)
def test_owner_registered_its_pair(module_path: str) -> None:
    importlib.import_module(module_path)
    process_state.owner_has_state(module_path)  # raises KeyError when unregistered


@pytest.mark.parametrize("module_path", KNOWN)
def test_reset_is_idempotent(module_path: str) -> None:
    importlib.import_module(module_path)
    process_state.reset_all_process_state()
    process_state.reset_all_process_state()
    assert not process_state.owner_has_state(module_path), (
        f"{module_path} still holds process state right after the registry reset -- "
        f"a probe that cannot say False certifies nothing"
    )


def test_every_owner_registers_and_none_exports_the_pair() -> None:
    """The registry is the declaration: a module with the reset shape must register,
    and no app module may export the hand-copied pair -- the seam is the only door.
    """
    from tests.invariants._reset_helpers import _hand_copied_pair_offenders

    offenders = _hand_copied_pair_offenders()
    assert not offenders, (
        f"modules hand-copying reset_process_state/has_process_state: {offenders} -- "
        f"register with safe_url.process_state instead"
    )


def test_conformers_register() -> None:
    """Modules holding reset-shaped state are all in the registry (bite of the inverse):
    every known owner name appears in registered_owners(), so a 14th owner cannot
    be silently missed -- the registry's membership is checked against this list."""
    for module_path in KNOWN:
        importlib.import_module(module_path)
    registered = process_state.registered_owners()
    assert registered, "the registry is empty: every owner went unregistered"
    missing = set(KNOWN) - set(registered)
    assert not missing, f"known owners never registered: {sorted(missing)}"


def test_the_admitted_url_memo_is_emptied_by_the_reset_seam() -> None:
    """The memo is process state: the reset must empty it and the probe must agree."""
    from crawlutron.storage import job_store_collections
    from tests._policy_factories import UNRESTRICTED_HOST_POLICY

    owner = "crawlutron.storage.url_admission_memo"
    job_store_collections.read_transient_retries(
        {"http://example.com/": 1}, host_policy=UNRESTRICTED_HOST_POLICY
    )
    assert process_state.owner_has_state(owner), "one admission must populate the memo"
    process_state.reset_all_process_state()
    assert not process_state.owner_has_state(owner), "the reset seam left the URL memo populated"


def _run_registration_probe(calls: list[str]) -> None:
    """Register the reset-probe fakes, run the sweep, drop them when done.

    A leaked permanent-True probe trips every pooled teardown that reads the global
    registry (#881); unregister is part of the probe, not optional cleanup."""
    process_state.register("test-fake-a", lambda: calls.append("a"), lambda: bool(calls))
    process_state.register("test-fake-b", lambda: calls.append("b"), lambda: bool(calls))
    try:
        process_state.reset_all_process_state()
    finally:
        process_state.unregister("test-fake-a")
        process_state.unregister("test-fake-b")


def test_registry_reset_actually_runs_every_registration() -> None:
    """A registration the sweep skips is a reset that silently never happened."""
    calls: list[str] = []
    _run_registration_probe(calls)
    assert calls == ["a", "b"], f"the registry reset ran {calls}, not every registration"


def test_fake_owners_are_unregistered_after_every_registration() -> None:
    """The reset probe unregisters its fakes: a leak can't poison sibling teardowns."""
    calls: list[str] = []
    _run_registration_probe(calls)
    for owner in ("test-fake-a", "test-fake-b"):
        assert owner not in process_state.registered_owners(), (
            f"{owner} leaked a permanent-True probe into the shared registry"
        )


def test_probe_agrees_with_reset() -> None:
    """A probe that says False over populated state certifies a failed reset."""
    from crawlutron.runtime import process_state

    holder = {"k": 1}
    process_state.register("test-fake-probe", lambda: holder.clear(), lambda: bool(holder))
    assert process_state.owner_has_state("test-fake-probe"), "the probe lied about populated state"
    try:
        process_state.reset_all_process_state()
        assert not process_state.owner_has_state("test-fake-probe"), "the reset emptied nothing"
    finally:
        process_state.unregister("test-fake-probe")


def test_one_failing_reset_cannot_strand_the_rest() -> None:
    """Latent hardening (#643 family): a failing owner's reset must abort nothing -- the chain completes so
    later owners' state can never be stranded, and the failure still surfaces, attributed. No registered
    reset is known to raise today; the raising site remains open.
    """
    seen: list[str] = []

    def _boom() -> None:
        raise RuntimeError("closed loop in teardown")

    process_state.register("test-fake-failing", _boom, lambda: False)
    process_state.register("test-fake-later", lambda: seen.append("later"), lambda: bool(seen))
    raised: RuntimeError | None = None
    try:
        process_state.reset_all_process_state()
    except RuntimeError as e:
        raised = e
    finally:
        process_state.unregister("test-fake-failing")
        process_state.unregister("test-fake-later")
    assert "test-fake-failing" not in process_state.registered_owners(), (
        "the probe left its fake owners registered -- registry pollution"
    )
    assert raised is not None, "a failing owner's reset vanished instead of surfacing"
    assert seen == ["later"], "a failing owner's reset stranded every later owner's state"
    assert "test-fake-failing" in str(raised), f"the failure named no owner: {raised}"


def _reset_capturing_failure(owners: tuple[str, ...]) -> RuntimeError | None:
    """Run one sweep, unregister the synthetic owners, and return the surfaced failure."""
    raised: RuntimeError | None = None
    try:
        try:
            process_state.reset_all_process_state()
        except RuntimeError as error:
            raised = error
    finally:
        for owner in owners:
            process_state.unregister(owner)
    return raised


def test_finalizer_runs_after_every_owner_reset_even_when_one_fails() -> None:
    """Mutant: a finalizer runs in registration order instead of after every sweep."""
    calls: list[str] = []

    def _boom() -> None:
        raise RuntimeError("reset boom")

    process_state.register(
        "test-finalizer-failing", _boom, lambda: False, finalizer=lambda: calls.append("final")
    )
    process_state.register("test-finalizer-later", lambda: calls.append("later"), lambda: False)
    raised = _reset_capturing_failure(("test-finalizer-failing", "test-finalizer-later"))
    assert raised is not None and "test-finalizer-failing" in str(raised)
    assert calls == ["later", "final"]


def test_finalizer_is_dropped_with_its_owner() -> None:
    """Mutant: unregister leaves a stale finalizer attached to a dropped owner."""
    calls: list[str] = []
    process_state.register(
        "test-finalizer-gone",
        lambda: calls.append("reset"),
        lambda: False,
        finalizer=lambda: calls.append("final"),
    )
    assert process_state.unregister("test-finalizer-gone") is True
    process_state.reset_all_process_state()
    assert calls == []


def test_unregister_then_reset_runs_neither_reset_nor_finalizer() -> None:
    """Mutant: unregister leaves a stale owner/finalizer entry in the registry."""
    calls: list[str] = []
    process_state.register(
        "test-finalizer-unregistered",
        lambda: calls.append("reset"),
        lambda: False,
        finalizer=lambda: calls.append("final"),
    )
    process_state.register("test-finalizer-survivor", lambda: None, lambda: False)
    try:
        assert process_state.unregister("test-finalizer-unregistered") is True
        process_state.reset_all_process_state()
    finally:
        process_state.unregister("test-finalizer-unregistered")
        process_state.unregister("test-finalizer-survivor")
    assert calls == [], f"an unregistered owner's hooks still ran: {calls}"


def test_reregister_without_finalizer_drops_previous_finalizer() -> None:
    """Mutant: re-registering without a finalizer preserves the replaced owner's finalizer."""
    calls: list[str] = []
    owner = "test-finalizer-replaced"
    process_state.register(
        owner,
        lambda: calls.append("reset"),
        lambda: False,
        finalizer=lambda: calls.append("stale-final"),
    )
    process_state.register(owner, lambda: calls.append("reset"), lambda: False)
    try:
        process_state.reset_all_process_state()
    finally:
        process_state.unregister(owner)
    assert calls == ["reset"], f"a replaced owner kept its stale finalizer: {calls}"


def test_a_failing_finalizer_does_not_strand_later_finalizers() -> None:
    """Mutant: deleting the finalizer exception handler aborts later finalizers."""
    calls: list[str] = []

    def _boom() -> None:
        calls.append("boom")
        raise RuntimeError("finalizer boom")

    process_state.register("test-finalizer-boom", lambda: None, lambda: False, finalizer=_boom)
    process_state.register(
        "test-finalizer-after",
        lambda: None,
        lambda: False,
        finalizer=lambda: calls.append("after"),
    )
    raised = _reset_capturing_failure(("test-finalizer-boom", "test-finalizer-after"))
    assert raised is not None, "a failing finalizer's failure vanished instead of surfacing"
    assert calls == ["boom", "after"], f"a failing finalizer stranded its later sibling: {calls}"
    assert "process-state reset failed for test-finalizer-boom" in str(raised), (
        f"the failure named no owner: {raised}"
    )
    assert "test-finalizer-boom" not in process_state.registered_owners()
    assert "test-finalizer-after" not in process_state.registered_owners()


def test_unregister_drops_only_its_owner() -> None:
    """Red for the unregister door: registration is gone after, siblings stay."""
    process_state.register("test-fake-gone", lambda: None, lambda: False)
    process_state.register("test-fake-stays", lambda: None, lambda: True)
    try:
        assert process_state.unregister("test-fake-gone") is True
        assert process_state.unregister("test-fake-gone") is False
        registered = process_state.registered_owners()
    finally:
        process_state.unregister("test-fake-stays")
    assert "test-fake-gone" not in registered and "test-fake-stays" in registered


def test_one_sweep_clears_a_core_owner_and_a_leaf_owner() -> None:
    """One registry serves both packages: a sweep clears a core-named and a leaf-named owner."""
    core_holder = {"k": 1}
    leaf_holder = {"k": 2}
    process_state.register("crawlutron.test-core-owner", core_holder.clear, lambda: bool(core_holder))
    process_state.register("safe_url.test-leaf-owner", leaf_holder.clear, lambda: bool(leaf_holder))
    try:
        assert process_state.owner_has_state("crawlutron.test-core-owner")
        process_state.reset_all_process_state()
    finally:
        process_state.unregister("crawlutron.test-core-owner")
        process_state.unregister("safe_url.test-leaf-owner")
    assert not core_holder, "a core-registered reset survived the one sweep"
    assert not leaf_holder, "a leaf-registered reset survived the one sweep"


def test_no_straggler_defines_the_pair() -> None:
    """No app module may keep its own copy of the reset pair; the definition is shared."""
    from tests.invariants._reset_helpers import _hand_copied_pair_offenders

    offenders = _hand_copied_pair_offenders()
    assert not offenders, f"modules still defining the hand-copied pair: {offenders}"


def test_an_empty_registry_refuses_to_certify_an_all_clear_sweep() -> None:
    """Kills mutant: a zero-registration sweep returning quietly (nothing registered reads as all-clear).

    The registry is emptied in place and restored in ``finally``: one sync test body, no
    interleaving fixture, and the alias rebinding hazard (both doors read this dict) is avoided.
    """
    from safe_url import process_state as leaf

    saved = dict(leaf._Entries)  # the test constructs the empty registry it guards
    try:
        leaf._Entries.clear()
        with pytest.raises(RuntimeError) as caught:
            process_state.reset_all_process_state()
    finally:
        leaf._Entries.update(saved)
    message = str(caught.value)
    assert "no owner is registered" in message, f"the refusal named no cause: {message}"
    assert "reset failed for" not in message, f"emptiness was reported as an owner failure: {message}"


def test_one_registration_is_enough_to_let_the_sweep_run() -> None:
    """Kills mutant: refusing whenever the sweep is small instead of refusing only when it is empty."""
    from safe_url import process_state as leaf

    calls: list[str] = []
    saved = dict(leaf._Entries)  # the boundary is exactly one registration
    try:
        leaf._Entries.clear()
        leaf.register("only-owner", lambda: calls.append("only"), lambda: False)
        process_state.reset_all_process_state()
    finally:
        leaf._Entries.clear()
        leaf._Entries.update(saved)
    assert calls == ["only"], f"the sweep ran {calls}, not the single registration"


def test_scoped_sweep_spares_session_owner_and_full_sweep_clears_it() -> None:
    """Kills M2, M3, M4 and M9: scope filtering, default selection, full reach and visibility."""
    session = {"warm": True}
    scoped = {"warm": True}
    process_state.reset_all_process_state()
    process_state.register("test-fake-session", session.clear, lambda: bool(session), per_test=False)
    process_state.register("test-fake-scoped", scoped.clear, lambda: bool(scoped))
    try:
        process_state.reset_all_process_state(per_test_only=True)
        assert session == {"warm": True}, "a scoped sweep cleared a per_test=False owner"
        assert not scoped, "a scoped sweep left a per-test owner warm"
        assert process_state.has_any_process_state() is True, "visibility ignored per_test=False state"
        process_state.reset_all_process_state()
        assert not session, "the full sweep skipped a per_test=False owner"
        assert process_state.has_any_process_state() is False, "full reset left state visible"
    finally:
        process_state.unregister("test-fake-session")
        process_state.unregister("test-fake-scoped")


def test_scoped_failure_runs_later_selected_and_names_the_first() -> None:
    """Kills M8: scoped failure must not skip later selected owners or lose its attribution."""
    calls: list[str] = []

    def _boom() -> None:
        raise RuntimeError("scoped boom")

    caught: RuntimeError | None = None
    try:
        process_state.register("test-fake-scope-boom", _boom, lambda: False)
        process_state.register("test-fake-scope-later", lambda: calls.append("later"), lambda: bool(calls))
        process_state.register(
            "test-fake-scope-skipped", lambda: calls.append("skipped"), lambda: False, per_test=False
        )
        process_state.reset_all_process_state(per_test_only=True)
    except RuntimeError as exc:
        caught = exc
    finally:
        process_state.unregister("test-fake-scope-boom")
        process_state.unregister("test-fake-scope-later")
        process_state.unregister("test-fake-scope-skipped")
    assert caught is not None, "a failing scoped reset vanished instead of surfacing"
    assert str(caught) == "process-state reset failed for test-fake-scope-boom"
    assert isinstance(caught.__cause__, RuntimeError) and str(caught.__cause__) == "scoped boom"
    assert calls == ["later"], f"scoped failure ran {calls}, skipping later or running a skipped owner"


def test_scoped_empty_selection_is_quiet_and_empty_registry_refuses_exactly() -> None:
    """Kills M7: empty registry refuses with its exact message; an empty selection is a no-op."""
    from safe_url import process_state as leaf

    message = (
        "process-state reset: no owner is registered, so the sweep would certify "
        "state it never touched (import the stateful owners before resetting)"
    )
    saved = dict(leaf._Entries)
    try:
        leaf._Entries.clear()
        for kwargs in ({}, {"per_test_only": True}):
            with pytest.raises(RuntimeError) as caught:
                process_state.reset_all_process_state(**kwargs)
            assert str(caught.value) == message
        holder = {"warm": True}
        leaf.register("test-fake-only-session", holder.clear, lambda: bool(holder), per_test=False)
        process_state.reset_all_process_state(per_test_only=True)
        assert holder == {"warm": True}, "a scoped no-op emptied a skipped owner"
    finally:
        leaf._Entries.clear()
        leaf._Entries.update(saved)


def test_register_replaces_scope_flag_and_both_doors_are_keyword_only() -> None:
    """Kills M5 and M6: keyword-only markers enforce, and re-register updates the scope flag."""
    holder = {"warm": True}
    process_state.register("test-fake-reregister", holder.clear, lambda: bool(holder), per_test=False)
    process_state.register("test-fake-reregister", holder.clear, lambda: bool(holder), per_test=True)
    try:
        process_state.reset_all_process_state(per_test_only=True)
        assert not holder, "re-register kept the old per_test=False flag"
    finally:
        process_state.unregister("test-fake-reregister")
    register_any = cast(Callable[..., object], process_state.register)
    reset_any = cast(Callable[..., object], process_state.reset_all_process_state)
    with pytest.raises(TypeError):
        register_any("test-fake-positional", lambda: None, lambda: False, False)
    with pytest.raises(TypeError):
        reset_any(True)
    assert "test-fake-positional" not in process_state.registered_owners()


def test_conftest_global_reset_is_scoped_to_per_test_owners() -> None:
    """Kills M17: the conftest global reset path must leave a per_test=False fake warm."""
    import tests.conftest as conftest

    session = {"warm": True}
    scoped = {"warm": True}
    process_state.register("test-fake-conftest-session", session.clear, lambda: bool(session), per_test=False)
    process_state.register("test-fake-conftest-scoped", scoped.clear, lambda: bool(scoped))
    try:
        conftest._clear_global_http_state()
        assert session == {"warm": True}, "conftest still ran the full process-state reset"
        assert not scoped, "conftest scoped reset left a per-test owner warm"
    finally:
        process_state.unregister("test-fake-conftest-session")
        process_state.unregister("test-fake-conftest-scoped")


def test_conftest_pooled_teardown_reset_is_scoped_to_per_test_owners(monkeypatch) -> None:
    """Kills M17's sibling: the pooled-socket teardown reset must leave a session fake warm."""
    import asyncio

    import tests.conftest as conftest
    from crawlutron.transport import pooled_clients

    class _BuiltPooled:
        def reset_clients_built_flag(self) -> None:
            return None

        def clients_were_built(self) -> bool:
            return True

    async def _drain() -> None:
        return None

    monkeypatch.setattr(pooled_clients, "http_singleton", lambda: _BuiltPooled())
    monkeypatch.setattr(pooled_clients, "drain_pending_client_closes", _drain)
    session = {"warm": True}
    scoped = {"warm": True}
    process_state.register("test-fake-pooled-session", session.clear, lambda: bool(session), per_test=False)
    process_state.register("test-fake-pooled-scoped", scoped.clear, lambda: bool(scoped))

    async def _drive() -> None:
        fixture = conftest._reset_pooled_sockets_on_the_live_loop._get_wrapped_function()
        generator = fixture()
        await anext(generator)
        await anext(generator, None)

    try:
        asyncio.run(_drive())
        assert session == {"warm": True}, "pooled teardown ran the full process-state reset"
        assert not scoped, "pooled teardown scoped reset left a per-test owner warm"
    finally:
        process_state.unregister("test-fake-pooled-session")
        process_state.unregister("test-fake-pooled-scoped")
