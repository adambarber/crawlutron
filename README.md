![crawlutron](docs/assets/header.png)

# crawlutron

[![CI](https://github.com/adambarber/crawlutron/actions/workflows/ci.yml/badge.svg)](https://github.com/adambarber/crawlutron/actions/workflows/ci.yml)
[![codecov](https://codecov.io/gh/adambarber/crawlutron/graph/badge.svg)](https://codecov.io/gh/adambarber/crawlutron)
[![PyPI](https://img.shields.io/pypi/v/crawlutron.svg)](https://pypi.org/project/crawlutron/)
[![OpenSSF Scorecard](https://api.securityscorecards.dev/projects/github.com/adambarber/crawlutron/badge)](https://securityscorecards.dev/viewer/?uri=github.com/adambarber/crawlutron)
[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/16937/badge)](https://www.bestpractices.dev/projects/16937)

[Quickstart](#quickstart--first-crawl-in-30-seconds) · [Why crawlutron](#why-crawlutron) · [What you get](#what-you-get) · [Trust boundary](#trust-boundary) · [Endpoints](#endpoints) · [Configuration](#configuration) · [Testing](#testing)

**A self-hosted, policy-driven web crawler for teams that need the results, the
reasons for them, and the egress — all in their own hands.**

Point it at public URLs and it returns bounded, classified crawl results:
policy-driven fetching, rendering in a real Firefox when a page needs it,
deterministic text extraction, and one machine-readable contract, behind a
per-caller security boundary you own.

It runs on a simple principle: when a site says no, crawlutron records exactly
what happened and hands it back. Every terminal outcome is a classification the
caller can branch on — not a retry in disguise.

## Why crawlutron

- **It refuses instead of working around.** No CAPTCHA solving, no proxy
  rotation, no identity injection, and no continuing past an explicit denial.
  Presenting a browser-shaped client where a site rejects plain HTTP is a
  declared strategy, not a trick — and a blocked outcome is reported as a
  classification, never disguised as data. If your crawler has to survive a
  security review, this is the property that decides it.
- **SSRF is architecture, not an add-on.** Every egress target is classified,
  fresh-resolved, IP-pinned, and re-validated per hop and per browser
  subresource. The browser's own egress goes through the same guard. See
  [`docs/architecture-ssrf.md`](docs/architecture-ssrf.md).
- **It sizes itself.** The engine senses its own cgroup memory and CPU ceiling
  and throttles recursive dispatch to ride the target instead of OOMing or
  tripping the kernel CPU throttle. No operator tuning required; a 64 GiB host
  is not throttled to a laptop's width.
- **Built for agents, not retrofitted for them.** MCP 2026-07-28 over stateless
  streamable HTTP, plus `.well-known` discovery, capabilities, and agent hints —
  so a bot can find the contract without being told it.

## Quickstart — first crawl in 30 seconds

Pull the published image, run it, and POST one public URL. No API key is needed
on localhost; keyless callers use a bounded shared identity.

```bash
docker pull ghcr.io/adambarber/crawlutron:latest
docker run -d --name crawlutron -p 8765:8765 -e CRAWLUTRON_HOST=0.0.0.0 ghcr.io/adambarber/crawlutron:latest
curl --retry-connrefused --retry 30 --retry-delay 1 -fsS http://127.0.0.1:8765/health > /dev/null

curl -sS -X POST http://127.0.0.1:8765/v1/crawl \
  -H 'Content-Type: application/json' \
  -d '{"url": "https://example.com/"}'
```

The image is published for linux/amd64 and linux/arm64 as one multi-architecture
manifest, so an Apple-Silicon or ARM host pulls its own architecture. The
Camoufox browser runtime is baked in, so JavaScript-dependent pages render
headless with no extra volumes or environment. The same manifest is mirrored to
Docker Hub, so `docker pull docker.io/adambarber135/crawlutron:latest` is
interchangeable with the ghcr reference above.

The `200` response is a unified envelope. Trimmed to its top-level fields:

```json
{
  "request_id": "crawl_...",
  "submitted_count": 1,
  "policy_schema_version": "2026-06-23",
  "success": true,
  "results": [ ... ]
}
```

Each entry in `results` carries the per-URL outcome: `status`, `classification`,
and the extracted `text`. `markdown` is opt-in: set
`policy.browser_profile.include_markdown` to `true` and it is returned beside
`text` (default `false`, so a default crawl returns `markdown: null`). The
authoritative field and classification sets are served by
`GET /v1/capabilities`; the durable request/response contract is in
[`docs/references/crawlutron-agent-contract.md`](docs/references/crawlutron-agent-contract.md).

### Python SDK

```bash
pip install crawlutron-sdk
```

```python
import asyncio

from crawlutron_sdk import CrawlRequest, CrawlutronClient


async def main():
    async with CrawlutronClient() as client:
        accepted = await client.crawl_async(CrawlRequest(url="https://example.com/"))
        result = await client.wait_for(accepted.request_id)
        print(result.success, result.submitted_count)


asyncio.run(main())
```

`CrawlutronClient` defaults to `http://127.0.0.1:8765`. `crawl_async` submits and
returns a `request_id`; `wait_for` polls the crawl result route until the
outcome is terminal. Use `crawl` for a single blocking call instead.

## What you get

| Capability | What it gives you |
| --- | --- |
| **Fetch strategies** | An ordered fallback chain: `HTTP_DECLARED_CRAWLER`, `HTTP_CFFI_IMPERSONATE`, `BROWSER_HEADLESS`, `BROWSER_HEADED_WARMED`. Cheap paths first, browser only when it earns its keep. |
| **Browser rendering** | Headless or headed Firefox via [Camoufox](https://github.com/daijro/camoufox) for JavaScript-dependent pages. |
| **Document extraction** | Bounded, deterministic parsing via the in-house `crawlutron-extract` engine for PDF, office documents, and text (PDF text via pdfminer.six), plus HTML main-text extraction. |
| **A classification contract** | A normalized enum — `rendered`, `not_modified`, `captcha_detected`, `waf_challenge_detected`, `robots_disallowed`, `network_error`, and more — each mapped onto `success / blocked / disallowed / retry_exhausted / failed / skipped`. Branch on the outcome, not on transport status. |
| **Whole-site jobs** | `POST /v1/jobs` owns a durable, resumable frontier with pause, resume, and cancel. |
| **Revalidation watches** | Register URLs, let sweeps recheck them, receive a webhook when content changes. |
| **Web search** | `POST /v1/search` turns a query into candidate URLs through a keyed provider (Tavily / Brave / Serper) with a keyless DuckDuckGo fallback. |
| **Preflight admission** | `POST /v1/admit` gives a verdict on one URL — validity, host policy, egress guard, optional robots — without fetching it. |
| **Self-tuning admission** | cgroup-aware, two-tier weighted admission that keeps the HTTP lane riding free CPU while the browser lane stays inside its memory ceiling. |
| **Agent surfaces** | MCP at `POST /mcp`; discovery at `/.well-known/crawler-service`, `/v1/capabilities`, `/v1/agent-hints`. |
| **Observability** | Prometheus `/metrics`, structured JSONL logs, and a per-URL strategy trace at `/v1/crawl/{request_id}/trace` (statuses, classifications, timings — no page bodies). |

## Trust boundary

crawlutron is **localhost-bound by default**: it binds to `127.0.0.1` unless
configured otherwise. That is a safe default, not a guarantee of isolation — if
you bind or expose it beyond localhost, add the controls below.

**Who is calling.** Crawl and MCP surfaces accept requests without an API key as
a **bounded shared anonymous identity** unless you add access controls. Do not
expose unauthenticated crawl/MCP endpoints to the public internet or an
untrusted network. Present `X-API-Key` or `Authorization: Bearer` to
authenticate as a keyed caller: jobs and results created under a key are
readable only under that key, and key issuance/revocation is operator-gated
(`CRAWLUTRON_KEY_ADMIN_TOKEN` via `/v1/keys`). Keyless requests use bounded
default quotas as the shared anonymous identity, not as an authenticated tenant.

Key verification is rate-limited (#653): five consecutive failed verifications
from the same presented credential trip a 60-second cooldown that refuses
further attempts with `429 key_verify_throttled` before the PBKDF2 derivation
runs again, so the expensive pre-auth hash cannot be invoked for free in a loop.
Buckets key on a hash of the full presented secret (#675), so garbage under
another caller's key id cannot lock the rightful owner out. Anonymous surface
metering keys on the remote address the ASGI transport reports (`client.host`):
behind a reverse proxy every request shares the proxy's address and its one
bucket — when fronting the service with a proxy, run metering at the proxy or
deploy as a single-tenant front.

Expose it beyond localhost only behind a transport-auth reverse proxy with
appropriate access controls. Built-in per-caller auth (`/v1/keys`) is the caller
security boundary; the proxy is transport hardening (TLS termination, header
stripping, request-id logging), not a substitute for it.

**What the egress defenses cover:**

- **DNS pinning on every fetch** — every URL is resolved fresh at fetch time and
  the resulting IP is pinned for the connection, so a DNS rebind cannot redirect
  the request mid-flight.
- **Manual redirect handling** — redirects are followed one hop at a time; each
  hop re-runs the IP-pinning and private-IP check.
- **Browser-side SSRF** — browser egress is routed through the loopback egress
  proxy, which resolves fresh, validates every answer public, and dials that
  exact IP; the browser keeps the hostname only for `Host`/SNI. Post-redirect
  URLs are re-validated before being used as document fetch targets.
- **Body-size guard** — request bodies are capped at 16 MiB before pydantic
  validation runs.
- **HTML/DOM size guards** — classification and metadata extraction truncate
  inputs at 4 MiB before regex / lxml processing.
- **Per-tenant cookie namespace** — multi-tenant callers should set
  `request_profile.cookie_namespace` so cookies from different callers are
  isolated in the shared cookie jar.

See [`SECURITY.md`](SECURITY.md) for the threat model and reporting process, and
[`docs/reviews/ADVERSARIAL_REVIEW_BROWSER_CRAWLER.md`](docs/reviews/ADVERSARIAL_REVIEW_BROWSER_CRAWLER.md)
for the dated adversarial review of the crawler.

The service is intended to be deployed as a Docker container. A standalone
`docker-compose.yml` lives at the repository root for local development.

## The family

Every piece has its own page; this one is the service, the wire contract, and
how to run it.

| Distribution | What it is | README |
| --- | --- | --- |
| `crawlutron-core` | engine | [`packages/core/README.md`](packages/core/README.md) |
| `crawlutron-rest` | FastAPI facade | [`packages/rest/README.md`](packages/rest/README.md) |
| `crawlutron-mcp-sdk` | MCP endpoint library | [`packages/mcp/README.md`](packages/mcp/README.md) |
| `crawlutron-extract` | bounded extraction | [`packages/extract/README.md`](packages/extract/README.md) |
| `crawlutron-safe-url` | URL admission + SSRF | [`packages/safe-url/README.md`](packages/safe-url/README.md) |
| `crawlutron-admit` | cgroup sensing | [`packages/crawlutron-admit/README.md`](packages/crawlutron-admit/README.md) |
| `crawlutron-sdk` | client SDK | [`packages/sdk/README.md`](packages/sdk/README.md) |
| `crawlutron-api` | the service app | [`apps/service/README.md`](apps/service/README.md) |
| `crawlutron-cli` | the command line (the `crawlutron` command) | [`apps/cli/README.md`](apps/cli/README.md) |
| `crawlutron-mcp` | the MCP app | [`apps/mcp/README.md`](apps/mcp/README.md) |

## Endpoints

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `GET`  | `/health` | Liveness probe (always `200` if the process is up). |
| `GET`  | `/ready` | Readiness probe; returns `503` when the self-managed resource guard is saturated (memory or CPU at the gate target). |
| `POST` | `/v1/crawl` | Submit one URL (or a batch of URLs) for crawling. |
| `POST` | `/v1/render` | Render a URL with the browser engine and return structured output. |
| `POST` | `/v1/search` | Discover public URLs from a query via the configured search provider. |
| `POST` | `/v1/map` | Crawl a site's link graph and return the discovered URL set (no content extraction). |
| `POST` | `/v1/admit` | Pre-flight admission verdict for one URL (validity, host policy, egress guard, optional robots check) without fetching. |
| `GET` | `/v1/crawl/{request_id}` | Fetch the result of an async crawl submission. |
| `GET` | `/v1/crawl/{request_id}/trace` | Per-URL strategy attempt trace (statuses, classifications, timings; no page bodies). |
| `POST`/`GET`/`DELETE` | `/v1/watches` | Revalidation watches: register, list, get, delete; sweeps recheck due watches and POST webhooks on change. |
| `GET`/`POST` | `/v1/jobs` | Whole-site resumable jobs: create (with frontier), list, inspect, pause/resume/cancel. |
| `POST` | `/mcp` | MCP 2026-07-28 endpoint; `tools/list` is the authoritative tool catalog. |
| `GET`  | `/v1/capabilities` | Declares supported strategies, classifications, extraction methods, profiles. |
| `GET`  | `/v1/agent-hints` | Machine-readable guidance for agents/bots (request shapes, caveats). |
| `GET`  | `/.well-known/crawler-service` | Service discovery descriptor (links to OpenAPI, agent hints, capabilities). |
| `POST`/`GET`/`DELETE` | `/v1/keys` | Caller API keys: issue, list, revoke (operator token required). Callers present the key as `X-API-Key`. |
| `GET` | `/metrics` | Prometheus-format metrics. Per-caller detail families require the operator token (`X-API-Key: CRAWLUTRON_KEY_ADMIN_TOKEN`); a presented but wrong token records an admin-bucket failure (paced 5/300s), so scrape-guessing griefs the operator doors' cooldown too. |
| `GET` | `/v1/policy-suggestions` | Candidate host policy rules rolled up from blocked-attempt evidence (proposal only; never applied). |

## Crawl request shape

`POST /v1/crawl` accepts either a single `url` or a list of `urls`, plus optional
top-level fields: `policy`, `validators` (cached conditional-GET validators),
`async_mode`, `webhook_url`, and `output_format`. The request/browsing profile
knobs — `request_profile`, `browser_profile`, `discovery`, `scope`,
`css_selector`, `xpath` — live **inside** `policy`.

```json
{
  "url": "https://example.com/article",
  "policy": {
    "strategies": ["HTTP_DECLARED_CRAWLER", "BROWSER_HEADLESS"],
    "extraction": "full",
    "limits": {
      "timeout_seconds": 30,
      "max_retries": 2,
      "challenge_wait_seconds": 4,
      "max_discovered_links": 10,
      "respect_robots": true
    },
    "request_profile": { "user_agent_family": "generic_crawler" },
    "browser_profile": { "resource_mode": "full" },
    "discovery": { "robots": true, "sitemaps": true, "feeds": true }
  }
}
```

### Strategies (fallback chain)

`strategies` is an **ordered fallback chain**. The engine tries each in turn
until one succeeds, returns a definitive blocked/error classification, or the
chain is exhausted.

| Strategy | Description |
| -------- | ----------- |
| `HTTP_DECLARED_CRAWLER` | Transparent direct HTTP fetch with a declared-crawler identity (lightweight, fast). |
| `HTTP_CFFI_IMPERSONATE` | TLS-fingerprint-impersonated HTTP via `curl_cffi` with browser-shaped headers, for sites that reject non-browser clients. |
| `BROWSER_HEADLESS` | Firefox rendering in headless mode using Camoufox for JavaScript-dependent pages. |
| `BROWSER_HEADED_WARMED` | Headed Firefox with configured warmup URLs for challenge-prone sites. |

### Extraction methods (`policy.extraction`)

- `full` (default) — unified in-house pipeline (HTML main text, documents, plain
  text), returning `text`; `markdown` is opt-in via
  `policy.browser_profile.include_markdown`.
- `document` — document path for PDF/office/text bodies via `crawlutron-extract`.
- `dom` — raw DOM / selected-element extraction (`css_selector` / `xpath`).

## Classifications

Every crawl result carries a `classification` from a fixed enum (defined in
`packages/core/src/crawlutron/vocabulary/taxonomy.py`, returned live by
`GET /v1/capabilities` under `supported_classifications` — treat that endpoint
as the authoritative value set, not any count in prose). Examples: `rendered`,
`not_modified`, `captcha_detected`, `waf_challenge_detected`, `robots_disallowed`,
`navigation_timeout`, `private_network_target`, `network_error`, `http_error`,
`url_budget_exceeded`, `payload_too_large`. Callers should branch on
`classification` (whose `status: success | blocked | disallowed |
retry_exhausted | failed | skipped` the taxonomy maps onto) rather than on
transport status.

## Behavior notes

- **SSRF protection** is on by default: only public HTTP(S) targets are allowed.
  Set `CRAWLUTRON_ALLOW_PRIVATE_TARGETS=1` to disable it (local testing only).
  Enabling it logs a WARNING naming the disabled guard, and lets caller-supplied
  URLs reach private, loopback, and link-local addresses including cloud
  metadata endpoints.
- **robots.txt** is respected by default (`respect_robots`). Disallowed targets
  return `robots_disallowed`.
- **Recursion / frontier:** `POST /v1/crawl` recursively expands one in-memory
  frontier for the duration of a request and reports discovered links, sitemaps,
  and feeds; cross-run queue ownership remains with the caller. `POST /v1/jobs`
  instead owns a durable whole-site frontier. Each persisted `frontier` and
  `in_flight` entry is `{"url": "...", "depth": N}`; `url` is the canonical page
  identity and depth 0 is the stored canonical root. Legacy string entries load
  at depth 0 when they are the root and at the effective `max_depth` otherwise,
  preventing untracked additional recursion during upgrade.
- **Whole-site admission:** the engine dispatcher and durable job runner share
  canonical-identity, scope, analytics, document, robots, crawl-depth, and
  page-cap admission. When `discovery.sitemaps` is enabled, root sitemap pages
  enter the durable frontier at depth 0 through that same pipeline. `max_depth=0`
  is single-page. A positive job `max_pages` counts unique canonical page
  identities across the root, pending frontier, in-flight recovery, visited
  pages, and retries. Missing or zero `max_pages` is unbounded for jobs;
  `/v1/crawl` retains its bounded service default. A positive job cap sets
  `cap_truncated=true` in status and `stats.cap_truncated=1` only when it refuses
  or truncates eligible queued or discovered work; normal `BATCH_SIZE` chunking
  does not set it. Already-admitted in-flight work is never dropped: recovery
  preserves at-least-once delivery and records `stats.cap_overcommitted=1`.
- **Crawl duration & async**: a synchronous `POST /v1/crawl` is bounded by the
  caller's policy timeout (`limits.timeout_seconds`, 1-120s): a crawl exceeding
  it is refused as a typed 504 (`effect_timeout`), never an empty 200. Duration
  scales with `max_depth`, `max_pages`, per-domain politeness delays, and per-URL
  `total_url_budget_seconds`. For large or recursive crawls send
  `async_mode=true` (or `webhook_url`) to get an immediate `202` + `status_url`,
  then poll `GET /v1/crawl/{request_id}`; or use `POST /v1/jobs` for durable,
  resumable, pause/cancel-able whole-site jobs. Read timeouts on the sync path
  must cover the chosen policy and batch size.
- **Rate limiting** is enforced via `global_concurrency`, `per_domain_concurrency`,
  and `per_domain_delay_ms`, scoped to a single request: each request runs its
  own scheduler, so concurrent requests each enforce the limits independently and
  a service-wide per-domain bound is not provided (callers pacing many concurrent
  requests own the aggregate). Exceeding `max_batch_size` is rejected.
- **Webhooks / async**: provide `webhook_url` to receive results asynchronously,
  or `async_mode=true` to get a `202 Accepted` with a `status_url` to poll
  `GET /v1/crawl/{request_id}`. Both return immediately instead of blocking on
  the crawl.
- **Conditional GETs**: `HTTP_DECLARED_CRAWLER` sends `If-None-Match` /
  `If-Modified-Since` when prior ETags are known, returning `not_modified` on a
  `304`.
- **Resource self-tuning** (`#self-tuning`): the engine senses its own cgroup
  memory/CPU ceiling and throttles recursive-batch dispatch to ride at the
  targets instead of OOMing or tripping the kernel CPU throttle. No operator
  tuning is required.
- **HTTP-aware admission (item 7)**: browser pages are the memory hog (one
  ≈700 MiB (≈600–900 MiB RSS) browser process each). The admission kernel gives
  the HTTP lane a `RideCpuWhenFree(0.5)` scale: when CPU headroom exceeds 50%,
  cheap HTTP work rides the CPU-implied rate instead of being dragged down by
  memory held by browser processes. The browser lane keeps the conservative
  combined memory+CPU gate, and both lanes stay inside their derived ceilings.

## Web search

`POST /v1/search` discovers public URLs from a query and returns SERP-style
results (`{success, query, provider, limit, data: [{url, title, description}]}`).
It does **not** crawl result URLs — pipe them into `POST /v1/crawl`.

The backend is operator-configured, not caller-selected:

- `CRAWLUTRON_SEARCH_PROVIDER` (`auto` | `tavily` | `brave` | `serper` | `duckduckgo`).
- `auto` (default) activates the first configured keyed provider in priority
  order (Tavily to Brave to Serper) and falls back to the keyless DuckDuckGo HTML
  endpoint when no API key is set. The keyless endpoint may be captcha-blocked
  from datacenter IPs, so configure a key for production use.
- A selected provider without its key returns `503 search_provider_unavailable`
  naming the missing `CRAWLUTRON_*_API_KEY` variable.

Result URLs pass the same public-URL validation as crawl targets (loopback and
private targets are dropped). `GET /v1/capabilities` reports the active provider
and the configured provider list.

## MCP

`POST /mcp` serves the **Model Context Protocol (2026-07-28)** — the stateless
revision: no `initialize` handshake, no sessions. The authoritative catalog of
tools is published by `tools/list` on the same endpoint and mirrored by
`GET /v1/capabilities`; callers should discover the current set from those
endpoints rather than from a fixed list in prose. Every request carries its
protocol version and client capabilities in `_meta`, and the transport validates
the `MCP-Protocol-Version`, `Mcp-Method`, and `Mcp-Name` headers against the body.

- `server/discover` — supported protocol versions, capabilities, server identity.
- `tools/list` — the fetch, read, and job tools with JSON-Schema inputs.
- `tools/call` — invokes a tool; returns text `content` plus `structuredContent`,
  with `isError` set for execution failures.
- The tools mirror the REST endpoints and delegate to the same handlers, so
  **all four strategies and every extraction method are available through MCP**.
- Webhook/async delivery is not available over MCP.

The endpoint is loopback-only and rejects non-loopback `Origin` headers (DNS
rebinding defense).

## Configuration

All settings are read from `CRAWLUTRON_*` environment variables (defaults shown):

| Variable | Default | Meaning |
| -------- | ------- | ------- |
| `CRAWLUTRON_GLOBAL_CONCURRENCY` | _(RAM-derived; floor 1, bounded by the derived HTTP concurrency)_ | Per-crawl in-flight budget and the primitive the background webhook width derives from. The default is this box's RAM-derived HTTP concurrency, so a large host is not throttled to a small one's width. Out-of-range is refused with a `WARNING` and the derived value is used. |
| `CRAWLUTRON_PER_DOMAIN_CONCURRENCY` | `2` | Max concurrent tasks per host. |
| `CRAWLUTRON_PER_DOMAIN_DELAY_MS` | `500` | Delay between requests to the same host. |
| `CRAWLUTRON_HTTP_MAX_CONNECTIONS` | _(RAM-derived; floor 100, cap 512)_ | Max concurrent HTTP connections. The pool default is the floor of 100; the weighted admission derives the real HTTP concurrency from the cgroup limit as `(limit − browser-pool reserve − doc-pool reserve) / 48 MiB per HTTP task` — ~34 at 3 GiB with the 2-instance browser pool (~700 MiB each), ~22 with the default 2 doc workers (300 MiB each). Bound to the weighted admission's HTTP concurrency so the pool can't starve or over-provision. |
| `CRAWLUTRON_HTTP_MAX_KEEPALIVE` | _(RAM-derived; floor 20)_ | Max idle keep-alive connections (≈ half of the connection ceiling, bounded to [20, 128]). |
| `CRAWLUTRON_BROWSER_POOL_SIZE` | _(RAM- and CPU-derived; 2 at 3 GiB, ~46 on 64 GiB / 32 cores)_ | Explicit browser-pool size override. Default is derived from the cgroup limit (reserves ≤50% of RAM for browsers) bounded by the CPU allowance (two renderers per core, floor 1); raising it multiplies RAM use and risks OOM. |
| `CRAWLUTRON_SEARCH_PROVIDER` | `auto` | Search backend: `auto` (first configured keyed provider) or explicit `tavily` / `brave` / `serper` / `duckduckgo`. |
| `CRAWLUTRON_TAVILY_API_KEY` | `""` | Tavily Search API key (activates the `tavily` provider). |
| `CRAWLUTRON_BRAVE_API_KEY` | `""` | Brave Search API key (activates the `brave` provider). |
| `CRAWLUTRON_SERPER_API_KEY` | `""` | Serper.dev API key (activates the `serper` provider). |
| `CRAWLUTRON_SEARCH_LIMIT_DEFAULT` | `5` | Default result count per search. |
| `CRAWLUTRON_SEARCH_LIMIT_MAX` | `20` | Hard cap on results per search. |
| `CRAWLUTRON_SEARCH_TIMEOUT_SECONDS` | `15` | Provider call timeout. |
| `CRAWLUTRON_MAX_BATCH_SIZE` | `50` | Max URLs per batch request. |
| `CRAWLUTRON_WARMUP_URLS` | `""` | Comma-separated URLs fetched once at browser startup to warm engine caches (`browser.py`). Warmup URLs are normalized through the same public-URL policy as crawl targets. Related: `browser_profile.storage_state` paths are honored only under `CRAWLUTRON_CACHE_DIR` (the allowlist root); without a cache dir no storage_state is accepted. |
| `CRAWLUTRON_KEY_ADMIN_TOKEN` | `""` | Operator token presented as `X-API-Key`; gates key issue/list/revoke on `/v1/keys` and the per-caller metric families on `/metrics`. With no token configured the keys surface is sealed. |
| `CRAWLUTRON_WEBHOOK_SECRET` | `""` | Shared HMAC-SHA256 secret for outbound webhook signatures (`X-Crawlutron-Webhook-Signature` / `X-Crawlutron-Webhook-Timestamp`). Empty means signing is off: the **first unsigned delivery** logs one warning and the delivery proceeds unsigned (opt-in, fail-open) — set it in production. |
| `CRAWLUTRON_MAX_WEBHOOK_SIZE` | `10485760` | Max serialized outbound webhook payload/response size in bytes (10 MiB); a larger payload is dropped rather than delivered. |
| `CRAWLUTRON_WEBHOOK_MAX_ATTEMPTS` | `3` | Delivery attempts before giving up (minimum `1`). |
| `CRAWLUTRON_WEBHOOK_BACKOFF_BASE_MS` | `200` | First retry delay in ms; each retry doubles it, capped at one minute (minimum `0`). |
| `CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS` | `30` | Default per-request timeout. |
| `CRAWLUTRON_DEFAULT_MAX_RETRIES` | `5` | Default retry count. |
| `CRAWLUTRON_RESPECT_ROBOTS` | `true` | Respect robots.txt by default. |
| `CRAWLUTRON_TRUSTED_PROXY_HOPS` | `0` | Reverse-proxy hops the anonymous per-IP meter trusts. `0` keys on the direct peer and reads no forwarded header; `N` keys on the rightmost `X-Forwarded-For` entry N hops back. Set it only when exactly N proxies front the service. |
| `CRAWLUTRON_ALLOWED_HOSTS` | `""` | Optional host allowlist (comma-separated suffix match; case, IDNA, and port normalized). |
| `CRAWLUTRON_DENIED_HOSTS` | `""` | Optional host denylist (comma-separated suffix match; deny wins over allow). |
| `CRAWLUTRON_ALLOWED_PORTS` | `""` | Optional destination-port allowlist (comma-separated). Empty keeps 80/443 plus any port outside the default deny set; non-empty admits only 80/443 and the listed ports. |
| `CRAWLUTRON_DENIED_PORTS` | `""` | Optional extra destination-port denylist (comma-separated). Adds to the default deny set (21-25, 445, 1433, 3306, 5432, 6379, 9200, 11211, 27017); a denied port is refused as `port_denied` at admission and at the proxy door. |
| `CRAWLUTRON_LOG_LEVEL` | `info` | Log verbosity. |
| `CRAWLUTRON_LOG_FILE` | `./logs/crawlutron.jsonl` (repo-relative; the container image overrides it to `/app/logs/crawlutron.jsonl`) | Structured JSONL log path. |
| `CRAWLUTRON_LOG_MAX_BYTES` | `10485760` | Log rotation size. |
| `CRAWLUTRON_LOG_BACKUP_COUNT` | `3` | Number of rotated log files to keep. |

Two DNS posture values are **not** env-tunable — they are module constants in
`packages/core/src/crawlutron/transport/pinned_dns.py`: `DNS_WORKERS` (the
dedicated DNS resolver thread pool, four threads per measured core within
`[4, 32]`) and `DNS_WAIT_SECONDS = 5.0` (the ceiling on a resolver wait; a
request's own timeout tightens it further). They implement the pinned-DNS
saturation law: when every worker is inside a live resolve, a new resolve refuses
fast (`ResolverBudgetExceeded`, classifiable as `dns_error`) instead of queueing
behind an uncancellable `getaddrinfo`.

Host policy is applied at the shared public-URL chokepoint before the
SSRF/private-target check. Entries are normalized as case-insensitive IDNA
hostnames (`_policy_host_entry` in
`packages/safe-url/src/safe_url/host_policy.py` parses each value via
`urlparse(...).hostname`); a port in a config value is stripped during
normalization and never matched — an entry is a hostname, not a `host:port` pair.
A denied host wins over an allowed host, while an empty allowlist permits every
otherwise-valid public host.

> The container's production command also reads `CRAWLUTRON_WORKERS` (uvicorn
> worker count): `--workers N` publishes the resolved count to that knob before
> any pool is sized, so the browser pool and the admission budget are divided by
> `N` rather than multiplied by it. A non-positive `--workers` is refused with
> exit code `2` instead of being clamped to one. Measured on a 64 GiB / 32-core
> host: 46 renderers with one worker, 11 each with four workers.

> **Secrets & logs:** Logs and prompt JSONL can contain full page content and
> request metadata. Do not commit generated logs from the gitignored `logs`
> directory.

## Security residuals and environment escape hatches

Two residual weaknesses are known and accepted, with the assumption that guards
them stated:

- **S4 — credential origins ride the egress guard.** Credential origins pass the
  same SSRF egress check as crawl targets: a private/loopback credential origin
  requires `CRAWLUTRON_ALLOW_PRIVATE_TARGETS=1`.
- **S5 — caller key secrets are verified with salted PBKDF2-SHA256.** Issued
  secrets are `ck_<key_id>.<body>` where the body is `secrets.token_urlsafe(32)`
  (256-bit entropy). At rest the key row stores a salted PBKDF2-SHA256 digest
  (210,000 iterations, per-key 16-byte salt,
  `packages/core/src/crawlutron/storage/caller_key_store.py`); verification is one
  primary-key lookup plus one PBKDF2 run, with a miss burning the same derivation
  against a fixed dummy digest so timing is uniform. Residual: entropy of the
  secret, not the KDF, is the real guard; do not reuse this pattern for
  human-chosen secrets.

### Dangerous environment escape hatches

Every `CRAWLUTRON_*` variable that weakens a safety default (derived from the live
settings/env code — `packages/safe-url/src/safe_url/host_policy.py`,
`packages/core/src/crawlutron/service/webhooks.py`,
`packages/core/src/crawlutron/config/settings.py`,
`packages/core/src/crawlutron/transport/driver_config.py`):

| Variable | Default | Weakened when | Effect |
| -------- | ------- | ------------- | ------ |
| `CRAWLUTRON_ALLOW_PRIVATE_TARGETS` | unset | `1` | Disables the SSRF private-target guard: caller URLs may reach private, loopback, and link-local addresses including cloud metadata endpoints. Logs a `SSRF private-target guard DISABLED` WARNING. |
| `CRAWLUTRON_TRUSTED_PROXY_HOPS` | `0` | `N` > 0 | Trusts the rightmost `X-Forwarded-For` entry N hops back as the anonymous meter's client identity. Correct only when exactly N reverse proxies front the service; at `0` the direct peer is used and no forwarded header is read. Logs a `trusted proxy hops ENABLED` WARNING. |

### Ordinary operational knobs

Two variables are sometimes mistaken for safety hatches; they are not. They
change operational behavior only and are listed in the Configuration table above:

- `CRAWLUTRON_RESPECT_ROBOTS` (default `true`) — turns robots.txt enforcement off.
  Robots compliance is a crawler courtesy/policy choice, not a security boundary
  of this service.
- `CRAWLUTRON_HEADLESS` (default `true`) — runs the browser headed instead of
  headless. Changes the automation surface, weakens no guard.

## The trust claims are tested, not asserted

The test suite was grown alongside the adversarial reviews. Each suite below
exists to cover a specific attack class the security posture is designed to
defeat, and a new attack class is expected to land with a test that fails without
the fix.

- **Truncation and drain** (`tests/test_body_cap_state_machine.py`) — chunked
  handling, `Connection: close` on a truncated request, per-chunk trailers and
  headers, body-size drain after truncation, the rule that no further bytes are
  admitted once a chunk trips the cap, and the 413 the shipped app returns on a
  body over the cap.
- **File-descriptor ownership** (`tests/invariants/test_ownership.py`) — scratch
  files are owned by the work writing them; the SQLite spill store replaced the
  file spill (`tests/storage/test_crawl_spill_store.py`).
- **Cache locking** (`tests/transport/test_dns_cache.py`,
  `tests/transport/test_robots_policy_consolidation.py`) — concurrent access to
  the DNS and robots caches, including that robots reads go through the one
  chokepoint.
- **Cookie namespacing** (`tests/transport/test_cookie_namespace.py`) — per-tenant
  cookies cannot cross a tenant boundary.
- **Env parsing** (`tests/test_env_parsing.py`) — `parse_bool_env` edge cases,
  including that a typo cannot silently open a policy.
- **Webhook TOCTOU** (`tests/api/test_webhook_delivery.py`) — one resolved target
  per delivery, consolidated at the chokepoint.
- **Decompression bomb tests** — a real gzip bomb (`~1 KB` compressed → `1 MB`
  expanded), plus deflate and brotli bomb cases, verify the decompression guard
  rejects over-cap output before OOM.
- **SSRF tests** (`tests/test_ssrf_route_subresources.py`,
  `tests/transport/test_dns_cache.py`, `tests/transport/test_redirect_target.py`,
  `tests/transport/test_browser_target_stability.py`) — DNS pinning, route-level
  interception, WebSocket guard, hostname pinning even after a redirect chain,
  IPv6 private range blocking.
- **Classification corroboration tests** — all 14 prose signature classes require
  ≥2 independent signals; the test derives that number from
  `CLASSIFICATION_SIGNATURES` and asserts a single signal is NOT enough to
  trigger a defensive classification.
- **Resource admission control** — fake cgroup gates verify the two-tier weighted
  admission policy kills stop-the-world pauses under saturation.

**Coverage is enforced at pre-push, not through Codecov.** The Codecov badge is
informational; the pre-commit battery measures the suite once, and the pre-push
hook enforces a 90% overall floor plus per-package floors seeded from the measured
run in `coverage-floors.json`, ratcheting up only. The safety boundary stays the
invariant suite and the fail-closed SSRF/auth guards. See
[`docs/architecture-governance.md`](docs/architecture-governance.md).

## Build & Run

The quickstart above is the shortest path to a first crawl; this section is about
the image build and the browser-rendering prerequisite behind it. The service
ships with a standalone `docker-compose.yml` and a multi-stage Dockerfile owned by
the service app (`apps/service/Dockerfile`), so it builds from a fresh clone
without any parent monorepo.

```bash
# `docker compose up -d` builds the image on first run; this makes the build
# explicit. The Camoufox binary is fetched once in an isolated stage.
docker compose build crawlutron

# Run the stack. The app container publishes no ports; the api-ingress relay
# owns the loopback host port, so start every service, not just `crawlutron`.
docker compose up -d
```

The image build fetches the Camoufox browser binary (~1.3 GB) in a dedicated
`camoufox-binary` stage that depends only on the `camoufox` requirement line, then
copies it into the runtime image. That binary is the prerequisite for the
browser-rendering strategies (`BROWSER_HEADLESS`, `BROWSER_HEADED_WARMED`) used
for JavaScript-dependent pages; direct HTTP strategies do not invoke it. The stage
isolation means an unrelated change to `requirements.txt` (for example adding
`h2`) no longer invalidates the multi-minute binary download.

The stack answers on `127.0.0.1:8765`: the `api-ingress` relay publishes that
loopback port while the app container stays on the internal network. The served
API docs (Swagger UI) are available at `/docs` and the machine-readable schema at
`/openapi.json`. For local-hostname routing (e.g. `http://crawlutron.local`),
front the container with Caddy or another reverse proxy that owns the `.local`
zone.

## API documentation (served)

- Swagger UI: `/docs`
- OpenAPI JSON: `/openapi.json`
- Agent hints: `/v1/agent-hints`
- Capabilities: `/v1/capabilities`
- Service descriptor: `/.well-known/crawler-service`

The `/v1/render` request body is a typed `RenderRequest` (`url`/`urls` plus an
`options` object with `timeout_seconds`, `max_retries`, `respect_robots`,
`include_html`, `include_text`). Malformed bodies are rejected with `422`.

## SQLite schema migrations

Migrations live in `packages/core/src/crawlutron/storage/migrations/`. Every store
schema — jobs, results, metrics, coordination — lives in the single
`cache/crawler.db`; startup applies that database's pending migrations under
yoyo's lock, and an exact pre-ledger table is stamped instead of recreated. The
CLI names the schema explicitly because they share one file.

```bash
# Apply pending migrations (normally automatic when the store opens).
PYTHONPATH=packages/core/src .venv/bin/python -m crawlutron.storage.migrations apply cache/crawler.db crawl_jobs
PYTHONPATH=packages/core/src .venv/bin/python -m crawlutron.storage.migrations apply cache/crawler.db results

# Add a migration: add a versioned schema to manifest.py, point CURRENT_SCHEMAS at it,
# then add a yoyo step with apply and rollback SQL under the migration directory.
$EDITOR packages/core/src/crawlutron/storage/migrations/manifest.py
$EDITOR packages/core/src/crawlutron/storage/migrations/0001_crawl_jobs_initial.py

# Stamp an existing database after checking it against the declared schema.
PYTHONPATH=packages/core/src .venv/bin/python -m crawlutron.storage.migrations stamp cache/crawler.db crawl_jobs
PYTHONPATH=packages/core/src .venv/bin/python -m crawlutron.storage.migrations stamp cache/crawler.db results

# Roll back one schema's applied migrations in reverse order; do not open the
# store afterward. Rolling one schema back leaves the others applied.
PYTHONPATH=packages/core/src .venv/bin/python -m crawlutron.storage.migrations rollback cache/crawler.db crawl_jobs
PYTHONPATH=packages/core/src .venv/bin/python -m crawlutron.storage.migrations rollback cache/crawler.db results
```

## Testing

Behavior tests run against the real stack (a local `http.server`, a real Camoufox
browser, and real fixtures — no mocks). Use the workspace venv:

```bash
uv sync --extra dev
make test          # fast hermetic suite (default)
# or
uv run pytest -q
```

Plain `pip` cannot install this workspace: it ignores `[tool.uv.sources]`, so the
member wheels fall through to PyPI where they are not published. A pip-style
install of just the packages is `uv pip install -e packages/*`; the pinned test
and toolchain packages still come from the root `dev` extra via `uv sync`.

The manual test plan lives at
[`docs/references/crawlutron-manual-test-plan.md`](docs/references/crawlutron-manual-test-plan.md)
and the agent integration contract at
[`docs/references/crawlutron-agent-contract.md`](docs/references/crawlutron-agent-contract.md).

## Project layout

<!-- generated by `.venv/bin/python -m scripts.gen_project_layout --render` from the uv workspace manifest -->

```
.  # repository root (clone of crawlutron)
├── apps/cli/src/crawlutron_cli/  # the crawlutron command line: thin HTTP client for the service
├── apps/mcp/src/crawlutron_mcp_app/  # the MCP app wheel: stdio server, client of the service
├── apps/service/src/crawlutron_service/  # the crawlutron-service entrypoint: how the service runs
├── packages/core/src/crawlutron/  # core engine: admission kernel, models, transport, storage, service
├── packages/crawlutron-admit/src/crawlutron_admit/  # resource-admission sensing (cgroup/RAM pressure)
├── packages/extract/src/crawlutron_extract/  # bounded text shaping (no network, no storage)
├── packages/mcp/src/crawlutron_mcp/  # MCP protocol endpoint library
├── packages/rest/src/crawlutron_rest/  # REST facade: FastAPI app + routers
├── packages/safe-url/src/safe_url/  # URL admission, host policy, SSRF classification
├── packages/sdk/src/crawlutron_sdk/  # client SDK mirroring the REST wire surface
├── .dockerignore  # paths excluded from the Docker build context
├── .gitattributes  # declares no attributes; points at the generated-docs renderer
├── .dockerseed  # alternate Docker image build entrypoint
├── .env.example  # template for local environment variables
├── .github/  # CI, CodeQL and the repo's own workflow gates
├── .gitignore  # paths excluded from git tracking
├── .gitleaksignore  # secret-scan allowlist for the gate
├── .jscpd.json  # code clone detector configuration
├── .pre-commit-config.yaml  # the gate chain every commit runs through scripts/gate_fanout
├── .python-version  # pinned Python interpreter for uv
├── .release-please-manifest.json  # release-please version manifest
├── AGENTS.md.example  # agent operating conventions template
├── CHANGELOG-legacy.md  # pre-release-please change history
├── CHANGELOG.md  # release-please generated change history
├── CODE_OF_CONDUCT.md  # contributor conduct covenant
├── CONTRIBUTING.md  # how to contribute to the project
├── codecov.yml  # coverage reporting configuration
├── coverage-floors.json  # per-package coverage floors enforced by the gate
├── docker-compose.dev.yml  # development local stack
├── docker-compose.egress.yml  # egress-controlled local stack
├── docker-compose.test.yml  # test-run local stack
├── docker-compose.yml  # standalone local stack (loopback-only)
├── docs/  # architecture reviews and reference material (docs/references/)
├── FUNDING.md  # project funding and sponsorship links
├── GOVERNANCE.md  # project governance and decision-making
├── hardstand.toml  # hardstand workspace and gate configuration
├── LICENSE  # project license text
├── Makefile  # gates and convenience targets mirroring scripts/run-tests.sh
├── mypy.ini  # static type checker configuration
├── NOTICE  # third-party notices and attributions
├── pyproject.toml  # workspace manifest: members, shared deps, uv.lock pins every pin
├── pyrightconfig.json  # basedpyright type checker configuration
├── pytest.ini  # pytest configuration and randomisation defaults
├── README.md  # project overview and user-facing documentation
├── release-please-config.json  # release-please release configuration
├── scripts/  # gate implementations and release helpers
├── SECURITY.md  # security policy and disclosure process
├── SUPPORT.md  # support channels and getting help
├── tests/  # behavior tests (real HTTP + real Camoufox, no mocks)
├── utils  # shared path and test helper modules
├── uv.lock  # frozen transitive dependency graph + hashes
└── uvicorn-log-config.json  # uvicorn access/error logging configuration
```

## License

MIT — `pyproject.toml` (`license = "MIT"`) and the `LICENSE` file agree; the
`NOTICE` file carries the third-party attributions.
