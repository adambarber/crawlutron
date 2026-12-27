# crawlutron-rest — the HTTP surface for the crawl service

The FastAPI application: the REST routes, the discovery documents an agent reads before it
calls anything, and the MCP endpoint. It is the embeddable app, not the process — the
deployable unit is the `crawlutron-api` wheel's `crawlutron-service` (`apps/service`), and
the `crawlutron` command line lives in its own app member (`apps/cli`, the
`crawlutron-cli` wheel).

```python
import asyncio

import httpx
from crawlutron.config.policy_file import load_policy_file
from crawlutron_rest.main import create_app


async def main() -> None:
    app = create_app(policy_file=load_policy_file("policy.toml"))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        print((await client.get("/health")).json())  # {'status': 'ok'}
        print((await client.get("/v1/keys")).status_code)  # 401 — no API key


asyncio.run(main())
```

`create_app(settings=None, *, policy_file=None) -> FastAPI` builds one wired app. With neither
argument it reads the process configuration; passing `policy_file` threads its SHA-256 into
discovery and envelopes. When `settings` are also given, the file's keys override those explicit
settings (each differing key is recorded as an override) and every key the file omits keeps the
explicit setting; `policy_file=None` keeps the explicit settings unchanged. The module-level
`app` in `crawlutron_rest.main` is what uvicorn imports.

## What it serves

| Group | Paths |
| --- | --- |
| Discovery, read this first | `/.well-known/crawler-service`, `/v1/capabilities`, `/v1/agent-hints` |
| Liveness | `/health`, `/ready`, `/metrics` |
| Crawl | `/v1/crawl`, `/v1/crawl/{request_id}`, `/v1/crawl/{request_id}/trace`, `/v1/receipts/{request_id}`, `/v1/jobs`, `/v1/jobs/{job_id}`, `/v1/jobs/{job_id}/control` |
| One-shot work | `/v1/map`, `/v1/search`, `/v1/render`, `/v1/admit`, `/v1/policy-suggestions` |
| Crawl forensics | `/v1/explain`, `/v1/explain/{request_id}` |
| Watches | `/v1/watches`, `/v1/watches/{watch_id}` |
| API keys | `/v1/keys`, `/v1/keys/{key_id}`, `/v1/keys/{key_id}/rotate` |
| MCP | `/mcp` |

`GET /v1/explain` explains a prospective admission verdict (per-check table, refusal, forecast); `GET /v1/explain/{request_id}` projects an owner-scoped stored crawl's admission, attempts, timings, and caps.

The service is a stateless execution surface. Callers own frontier queueing,
deduplication, persistence, and host-policy decisions; nothing here keeps caller state
between requests, and restarting the process drops whatever a caller had not yet accepted
as its own.

## The port belongs to the process

The app binds nothing and reads no port itself. `crawlutron-service` binds `127.0.0.1:8765`
— that is `SERVICE_PORT`, and the image fixes it because compose, the healthcheck, and the
ingress relay all name it.

## Refusals a client must expect

Every refusal is a JSON envelope with a `code`, a `message`, and `details` — including the
`404` and `405` a client hits by mistake, which is why an error can never arrive as a bare
Starlette body.

- An unknown path is `404` with `code: not_found` and a pointer to `/v1/capabilities`.
- A keyed route without a valid key is `401` with `code: invalid_api_key`. Issuing,
  listing, revoking, and rotating keys all require the operator token, presented as
  `X-API-Key: <CRAWLUTRON_KEY_ADMIN_TOKEN>`, so a caller cannot mint its own key.
- A wrong method on a known path is `405`, reported through the same envelope.
- A request the policy layer refuses (private target, disallowed scheme, an explicit
  denial upstream) is reported with its terminal classification; the service does not
  retry around a denial, solve a challenge, or rotate an identity to get past it.

## Where it sits

- Imports `crawlutron-core` (the engine), `crawlutron-mcp` (the MCP transport and the
  route-level MCP tool surface), `fastapi`, and `uvicorn`.
- Imported by no other workspace package: it is the top of the graph on the server side,
  and `crawlutron-sdk` talks to it over HTTP instead of importing it.

## Install

`crawlutron-rest` is a workspace member wheel; embed it or run it through
`crawlutron-service`. Its `__all__` is empty, so import `crawlutron_rest.main` for the app
and read the discovery endpoints for the wire contract.

## License

MIT. See the repository's `LICENSE`.
