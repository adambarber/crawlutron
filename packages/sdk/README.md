# crawlutron-sdk — the Python client for a crawlutron service

`CrawlutronClient` and `CrawlutronClientSync` speak the service's REST contract: one crawl,
a site map, a search, a render, an admission verdict, or a durable job, each as one typed
call. It is not a crawler and not a copy of the engine — every call is one HTTP request,
and the service stays the single source of truth for admission, policy, and extraction.

```bash
pip install crawlutron-sdk
```

`crawlutron-sdk` 0.6.0 requires Python 3.12 or newer (`requires-python = ">=3.12"`).

```python
import asyncio

from crawlutron_sdk import CrawlRequest, CrawlutronClient


async def main() -> None:
    async with CrawlutronClient(base_url="http://127.0.0.1:8765") as client:
        print(await client.health())  # {'status': 'ok'} on a live service
        accepted = await client.crawl_async(CrawlRequest(url="https://example.com/"))
        result = await client.wait_for(accepted.request_id)  # bounded, 60 s by default
        print(result.success, result.submitted_count)


asyncio.run(main())
```

Both constructors take the same keywords: `base_url` (default `http://127.0.0.1:8765`),
`api_key`, `timeout` (default 300 s per request), and an optional `transport` for tests.
`CrawlutronClientSync` is the same surface without `await`; `client.sync` hands an async
client's configuration to it.

## One surface, no guessing

- `crawl` blocks for the unified `CrawlResponse`; `crawl_async` returns the accepted handle
  (`request_id`, `status_url`), and `crawl_and_wait` is those two composed.
- `wait_for(request_id)` polls until terminal and refuses to poll forever: `max_wait`
  defaults to 60 s and the timeout names the request it gave up on.
- `explain`, `explain_run`, `map_snapshot`, `search`, `render`, `admit`, `policy_suggestions`, and the watch and job
  calls (`create_job`, `get_job`, `list_jobs`, `control_job`, `delete_job`, `create_watch`,
  `get_watch`, `list_watches`, `delete_watch`) mirror their REST doors one for one.
- `health` and `ready` are separate calls because the service answers two different
  questions: is the process up, and can it accept work.

## Refusals are typed, not status codes

Nothing is validated locally: a private target, a denied host, or a robots refusal is the
service's answer, so the SDK never grows its own policy. Every non-2xx response becomes a
`CrawlutronError` subclass carrying the service's `code`, `message`, `details`, and HTTP
status — `CrawlutronUnauthorizedError` (401), `CrawlutronTooManyRequestsError` (429),
`CrawlutronServiceUnavailableError` (503), and the rest — with `CrawlutronTransportError`
for a call that never reached the service. `error_from_response` maps one envelope to the
typed error, and a blocking `crawl` on a service that answers `202` raises
`CrawlutronAcceptedError` instead of reporting an empty success.

## Where it sits

It imports `httpx` and `pydantic` and nothing from this workspace: the wire models are
curated by hand from the served OpenAPI schema (`GET /openapi.json`), so the package stays
installable beside any application and carries no crawler dependency.

## Where to read next

- `README.md`: the service the client talks to, and the contract it serves.
- `docs/references/crawlutron-agent-contract.md`: the durable request/response contract.
- `packages/rest/README.md`: the app and routes behind every call.

## License

MIT. See the repository's `LICENSE`.
