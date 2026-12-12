"""REST body shapes under a hostile corpus: a typed 4xx envelope or a clean admit.

Every door takes caller bytes through the same middleware and error renderer, so one
corpus drives all of them: no 5xx, no non-JSON body, no refusal without an envelope.
"""

from __future__ import annotations

import random

import httpx
import pytest
from httpx import AsyncClient

from crawlutron_rest.api.middleware import MAX_REQUEST_BODY_BYTES
from tests._app_factory import service_app
from tests._fuzz_corpus import byte_samples, corpus, mutations, text_samples
from tests.fuzz._edge_table import edges

pytestmark = pytest.mark.fuzz

SEED = 20260507
ENVELOPE_KEYS = frozenset({"code", "message", "details"})
#: The one 5xx a test process legitimately sees: no lifespan-started browser pool.
POOL_REFUSAL = "browser_pool_unavailable"
VALID_CRAWL = '{"url": "https://example.com/"}'
VALID_ADMIT = '{"url": "https://example.com/"}'
SEED_BODIES = (
    b"",
    b"   ",
    b"\x00",
    b"{",
    b"null",
    b"[]",
    b'"str"',
    b'{"url": "http://example.com/", "changed_since": NaN}',
    b'{"url": "http://example.com/", "changed_since": 1e999}',
    b'{"url": 1, "urls": "x"}',
    b'{"url": "http://example.com/", "url": "http://other.example/"}',
    b'{"url": "http://exa\\u0000mple.com/"}',
    b'{"url": "http://example.com/", "max_depth": ' + b"9" * 5000 + b"}",
    b"[" * 20000 + b"]" * 20000,
)


def _bodies(rng: random.Random) -> bytes:
    """Random bytes, a mutated valid body, or a random string fragment."""
    kind = rng.randrange(3)
    if kind == 0:
        return byte_samples(rng, max_len=200)
    if kind == 1:
        return mutations(rng, VALID_CRAWL, '{}[]:,"\\ \n\t\x00é', count=1)[0].encode("utf-8", "surrogatepass")
    return text_samples(rng, max_len=120).encode("utf-8", "surrogatepass")


def _paths() -> tuple[str, ...]:
    """The live roster of body-taking REST doors, derived from the served spec."""
    spec = service_app().openapi()
    return tuple(
        sorted(
            path.replace("{job_id}", "missing").replace("{key_id}", "missing")
            for path, operations in spec["paths"].items()
            if any("requestBody" in operation for operation in operations.values())
        )
    )


def _check(response: httpx.Response, door: str) -> str | None:
    """No 5xx, always JSON, and every refusal carries the one declared envelope."""
    pool_refusal = response.status_code >= 500 and response.json().get("code") == POOL_REFUSAL
    if response.status_code >= 500 and not pool_refusal:
        return f"{door} answered {response.status_code}: {response.text[:200]!r}"
    if not response.headers.get("content-type", "").startswith("application/json"):
        return f"{door} answered {response.status_code} with {response.headers.get('content-type')!r}"
    try:
        payload = response.json()
    except ValueError:
        return f"{door} answered {response.status_code} with a non-JSON body"
    if not isinstance(payload, dict):
        return f"{door} answered a JSON {type(payload).__name__}, not an envelope"
    if response.status_code >= 400 and not ENVELOPE_KEYS <= payload.keys():
        return f"{door} refused with a body missing {sorted(ENVELOPE_KEYS - payload.keys())}"
    if response.status_code >= 400 and not isinstance(payload.get("details"), dict):
        return f"{door} refused with non-object details: {payload.get('details')!r}"
    return None


async def _post_all(client: AsyncClient, bodies: list[bytes], doors: tuple[str, ...]) -> list[str | None]:
    return [
        _check(await client.post(door, content=body, headers={"content-type": "application/json"}), door)
        for door in doors
        for body in bodies
    ]


async def test_no_seeded_or_edge_body_reaches_the_handler_as_a_crash() -> None:
    """Every live body door refuses the whole corpus with an envelope, never a 5xx."""
    bodies = [*SEED_BODIES, *(raw.encode("utf-8", "surrogatepass") for raw in edges("rest"))]
    transport = httpx.ASGITransport(app=service_app())
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        verdicts = await _post_all(client, bodies, _paths())
    assert [verdict for verdict in verdicts if verdict is not None] == []


async def test_the_seeded_generator_never_reaches_a_5xx() -> None:
    """Thirty generated bodies against every door: the same contract holds."""
    bodies = corpus(SEED, 30, _bodies)
    transport = httpx.ASGITransport(app=service_app())
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        verdicts = await _post_all(client, bodies, _paths())
    assert [verdict for verdict in verdicts if verdict is not None] == []


@pytest.mark.slow
async def test_an_oversized_declared_body_is_a_413_envelope() -> None:
    """The byte cap is a typed refusal with the same envelope, at exactly cap plus one."""
    oversize = b"{" + b"x" * MAX_REQUEST_BODY_BYTES
    transport = httpx.ASGITransport(app=service_app())
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/crawl", content=oversize, headers={"content-type": "application/json"}
        )
    assert response.status_code == 413
    assert response.headers["connection"] == "close"
    assert _check(response, "/v1/crawl") is None
    assert response.json()["details"]["max_bytes"] == MAX_REQUEST_BODY_BYTES


async def test_a_well_formed_body_is_still_admitted() -> None:
    """The two-sided control: the admission door does not refuse a valid request shape."""
    transport = httpx.ASGITransport(app=service_app())
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/admit", content=VALID_ADMIT.encode(), headers={"content-type": "application/json"}
        )
    assert response.status_code == 200
    assert response.json()["admitted"] is True
    assert _check(response, "/v1/admit") is None


async def test_a_5xx_is_reported_and_an_envelope_less_refusal_is_reported() -> None:
    """The oracle arms bite: a crash and a bare-detail refusal are both findings."""
    crash = httpx.Response(500, json={"detail": "boom"})
    bare = httpx.Response(422, json={"detail": [{"loc": ["body"], "msg": "bad"}]})
    envelope = httpx.Response(422, json={"code": "invalid_request", "message": "bad", "details": {}})
    assert _check(crash, "/v1/crawl") is not None
    assert _check(bare, "/v1/crawl") is not None
    assert _check(envelope, "/v1/crawl") is None
