# crawlutron-core — the framework-free crawl engine

One call takes a `CrawlRequest` and returns a `ProducerEnvelope`:

```text
crawl_request(payload: CrawlRequest | Mapping[str, object], *,
              settings=None, url_pairs=None, browser_worker=None,
              http_fetcher=None, cffi_fetcher=None, cache=None, content_cache=None,
              webhook_url=None, shutdown_event=None, spill_store=None,
              fetch_and_decode=None, resource_gate=None) -> ProducerEnvelope
```

Behind that door sits the whole policy-driven crawl: URL admission through
`crawlutron-safe-url`, robots and rate pacing, the HTTP/browser strategy ladder, bounded
extraction through `crawlutron-extract`, delta and change detection, and a spill store for
in-flight overflow. Every collaborator is an injectable seam and its default is built from
`CrawlerSettings`, so a test drives the engine without touching the network.

The request carries a policy, not a checklist of flags. Its default strategy ladder is
`HTTP_DECLARED_CRAWLER` → `HTTP_CFFI_IMPERSONATE` → `BROWSER_HEADLESS` →
`BROWSER_HEADED_WARMED`, with 30 s per-URL timeout, 15 s challenge wait, and 5 retries:

```python
from crawlutron.orchestration.engine import CrawlRequest

request = CrawlRequest(url="https://example.com/")
request.policy.strategies  # the four-tier ladder above
request.policy.limits.timeout_seconds  # 30
```

The envelope reports `request_id`, `submitted_count`, `policy_schema_version`, `results`,
`webhook_url`, and `delivery_failures`: what was submitted and what was delivered, never a
mutable crawl session the caller resumes later.

## It is not a service

`crawlutron-core` imports no web framework — no FastAPI, no Starlette, no uvicorn. The HTTP
surface is `crawlutron-rest`, the MCP surface is `crawlutron-mcp`, and the container entry
point is the service app; all three wrap this engine. Nothing here holds caller state
between calls: the service is a stateless execution surface, and frontier queueing,
deduplication, persistence, and host policy belong to the caller.

It is also not a lean stdlib package. The transport stack is hard: `httpx`, `curl_cffi`,
`camoufox`, `h2`, `brotli`, `charset-normalizer`, `lxml`, `pydantic`, and
`yoyo-migrations` (local schema migrations only — no network, no telemetry) are plain
imports with no extras surface and no fallback path.

## Refusals a caller can expect

- A malformed request is a `pydantic.ValidationError` before any work starts: no URL, no
  `urls`, or a non-string URL fails construction. Admission of the URL itself happens
  later, inside the engine, and surfaces as a per-URL result rather than a request error.
- A policy that is syntactically valid but hostile (a private target, a forbidden scheme)
  is refused by `crawlutron-safe-url` at admission, not silently fetched.
- Exhausted admission is reported: the recursive run classifies an unreachable frontier as
  an admission stall instead of spinning, and the envelope's `delivery_failures` names
  what never left the process.

## Where it sits

- Imports `crawlutron-admit` (the resource gate it dispatches through),
  `crawlutron-extract` (bounded parsing), and `crawlutron-safe-url` (the only URL
  chokepoint).
- Imported by `crawlutron-rest`, `crawlutron-mcp`, and `crawlutron-sdk`; the app members
  add transport machinery and nothing to the crawl contract.

## Install

`crawlutron-core` is the engine wheel; a plain install pulls its declared dependency
closure, which is why the list above is stated rather than implied. Its `__all__` names
only `__version__`, so import the submodule you need rather than relying on a flat
namespace. It ships `py.typed`.

## Two meanings of "admission"

- **URL admission** (`crawlutron.admission`, this package) decides whether one
  URL may be fetched at all: scheme, host policy, SSRF address ranges, robots
  rules and credentials. It answers the public `/v1/admit` wire door.
- **Resource admission (capacity)** decides whether one unit of work may run
  now: lane ceilings derived from memory and CPU, leases and pacing. It lives in
  the separate `crawlutron-admit` package.

A URL can pass admission and still wait for capacity; the capacity kernel is not
a URL judge, and URL admission is not a scheduler.

## License

MIT. See the repository's `LICENSE`.
