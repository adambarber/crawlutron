"""The hardening perimeter every REST response carries: three static headers, plus
``Cache-Control: no-store`` on any response whose model hides a secret field (#2217).
"""

from __future__ import annotations

import httpx
from fastapi import FastAPI
from httpx import Response

from tests.factories.client import isolation_client

_ADMIN = {"X-API-Key": "test-admin-token"}

#: Pinned literals, never read back from the middleware: a deleted header must red the row.
_STATIC = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
}


def _static_headers(response: Response) -> dict[str, str | None]:
    """The hardened trio as this response carries it; a missing name reads None."""
    return {name: response.headers.get(name) for name in _STATIC}


async def _issue_key(client, label: str) -> Response:
    """Mint one key as the operator; return the 201 response."""
    return await client.post("/v1/keys", json={"label": label}, headers=_ADMIN)


async def test_a_normal_response_carries_the_static_headers(tmp_path):
    """The key listing answers with all three hardening headers.

    Killer mutant: delete one name from ``SECURITY_HEADERS`` -- its value reads None.
    """
    async with isolation_client(tmp_path) as (client, _store, _results, _keys):
        listed = await client.get("/v1/keys", headers=_ADMIN)
    assert listed.status_code == 200, listed.text
    assert _static_headers(listed) == _STATIC


async def test_an_error_response_carries_the_static_headers(tmp_path):
    """A 404 refusal carries the trio too, so no error path escapes the perimeter.

    Killer mutant: delete the header write in the middleware -- the refusal reads None.
    """
    async with isolation_client(tmp_path) as (client, _store, _results, _keys):
        missing = await client.get("/v1/no-such-door")
    assert missing.status_code == 404, missing.text
    assert _static_headers(missing) == _STATIC


async def test_a_middleware_refusal_carries_the_static_headers(tmp_path):
    """A 403 raised by a sibling middleware rides the perimeter too, not only a handler error.

    Killer mutant: register the perimeter innermost -- this row alone reds, the rest stay green.
    """
    async with isolation_client(tmp_path) as (client, _store, _results, _keys):
        refused = await client.get("/v1/keys", headers={**_ADMIN, "Origin": "https://evil.example"})
    assert refused.status_code == 403, refused.text
    assert _static_headers(refused) == _STATIC


async def test_a_minted_secret_is_never_stored(tmp_path):
    """POST /v1/keys hands back the one secret, so its response forbids any store.

    Killer mutant: ``_declares_secret`` returning False -- Cache-Control reads None.
    """
    async with isolation_client(tmp_path) as (client, _store, _results, _keys):
        issued = await _issue_key(client, "agent-a")
    assert issued.status_code == 201, issued.text
    assert issued.json()["secret"]
    assert issued.headers.get("cache-control") == "no-store"


async def test_a_rotated_secret_is_never_stored(tmp_path):
    """The rotate door also returns a live secret, so it is never stored either.

    Killer mutant: keying the rule on the mint status code -- rotation reads no-store's absence.
    """
    async with isolation_client(tmp_path) as (client, _store, _results, _keys):
        issued = await _issue_key(client, "agent-b")
        rotated = await client.post(
            f"/v1/keys/{issued.json()['key_id']}/rotate",
            json={},
            headers=_ADMIN,
        )
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["secret"]
    assert rotated.headers.get("cache-control") == "no-store"


async def test_a_secretless_response_stays_storable(tmp_path):
    """A revocation acknowledgement carries no secret, so it is not marked no-store.

    Killer mutant: ``_declares_secret`` always True -- the acknowledgement reads no-store.
    """
    async with isolation_client(tmp_path) as (client, _store, _results, _keys):
        issued = await _issue_key(client, "agent-c")
        revoked = await client.delete(f"/v1/keys/{issued.json()['key_id']}", headers=_ADMIN)
    assert revoked.status_code == 200, revoked.text
    assert "cache-control" not in revoked.headers


async def test_the_last_resort_500_carries_the_static_headers():
    """A crash answers from starlette's own last-resort handler, outside every user middleware.

    Killer mutant: drop ``headers=SECURITY_HEADERS`` from the 500 branch -- values read None.
    """
    from crawlutron_rest.main import install_error_surface

    app = FastAPI()
    install_error_surface(app)

    @app.get("/boom")
    async def _boom() -> None:
        raise RuntimeError("kaboom")

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/boom")
    assert response.status_code == 500, response.text
    assert _static_headers(response) == _STATIC
