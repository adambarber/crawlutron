"""The soft operator gate's shared admin-ladder logic (private helper)."""

from __future__ import annotations

from fastapi import Request

from crawlutron.storage.caller_key_store import CallerKeyStore
from crawlutron_rest.api.caller_auth import record_operator_auth_failure, verify_admin_secret
from crawlutron_rest.api.credentials import presented_key, remote_host
from crawlutron_rest.api.throttle import shared_throttle


async def evaluate_operator_gate(request: Request) -> bool:
    """The soft operator gate: negatives pace the remote-scoped admin ladder.

    A presented token is paced BEFORE the compare (#659); a live caller key never
    feeds the shared admin failure ladder (#2387), keeping the soft 200-on-miss (#209).
    """
    secret = presented_key(request)
    if not secret:
        return False
    state = getattr(getattr(request, "app", None), "state", None)
    store: CallerKeyStore | None = getattr(state, "caller_key_store", None)
    if store is not None and await store.akey_body_proven(secret):
        request.state.caller = False
        return False
    throttle = shared_throttle()
    remote = remote_host(request)
    await throttle.acheck_admin(remote)
    matched = verify_admin_secret(secret, request)
    if matched:
        await throttle.arecord_admin_success(remote)
        request.state.caller = True
        return True
    if store is not None and store.caller_key_shaped(secret) and await store.averify_key(secret) is not None:
        request.state.caller = False
        return False
    await throttle.arecord_admin_failure(remote)
    await record_operator_auth_failure(getattr(state, "audit_store", None))
    request.state.caller = False
    return False
