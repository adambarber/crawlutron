# Crawlutron Agent Contract

The Crawlutron service is a local, policy-driven execution service for
public web crawling. Agents should treat its machine-readable discovery
surfaces as the source of truth and use this reference as integration
guidance.

## Discovery Surfaces

When the service is running at its default address `http://127.0.0.1:8765`,
discover the contract from:

- `GET /health`
- `GET /ready`
- `GET /.well-known/crawler-service`
- `GET /v1/capabilities`
- `GET /v1/agent-hints`
- `GET /openapi.json`
- Swagger UI at `/docs`
- `POST /mcp` — MCP 2026-07-28 endpoint (see [MCP](#mcp-mcp-2026-07-28))

The static implementation source of truth is `packages/core/src/crawlutron/models/`; the
discovery payloads and OpenAPI app metadata are in `packages/rest/src/crawlutron_rest/main.py`.

## Endpoint Selection

Use `POST /v1/crawl` for policy-driven crawling. Use `POST /v1/render` only
for legacy browser-render callers that need raw rendered HTML/text without the
universal strategy chain. Use `POST /v1/search` to discover public URLs from a
query without crawling them. Use `POST /mcp` to drive search/crawl/map/render
as MCP tools from an agent runtime.

Use `GET /v1/explain?url=...&check_robots=true` (MCP `explain_url`) for
prospective admission forensics: it returns `would_fetch`, a `checks` table
(`url_admission`, `host_policy`, `scope`, `robots`, `capacity`, `dedupe`),
a `strategy_forecast`, and a `refusal` shape `{classification, retryable}` when
refused. Only `check_robots=true` performs I/O, and it inherits `/v1/admit`'s
metered admission slot. Use `GET /v1/explain/{request_id}` (MCP `explain_run`)
for owner-scoped retrospective forensics of a stored crawl: per-page admission
results, fetch attempts with timings and `address_class` (raw pinned IPs stay
server-side), `extraction_ms`, final classification, and cap accounting,
size-capped with `limit`/`offset` pagination.

Use `POST /v1/jobs` for durable, resumable whole-site jobs. Control one with
`POST /v1/jobs/{job_id}/control`: `pause` stops the runner at the next batch
boundary (frontier retained), `resume` respawns it from the persisted frontier,
and `cancel` is terminal with the frontier kept for audit until the retention
window elapses (default 24h; operator-configurable, with a 1s floor). Read job
state with `GET /v1/jobs/{job_id}`; permanently remove a job with
`DELETE /v1/jobs/{job_id}`, which cancels a running job first.

Use `GET /health` for process liveness and Docker healthcheck interpretation.
Use `GET /ready` for crawl-capacity readiness before submitting large batches
or retrying after a timeout.

## Caller Authentication (API Keys)

Keys are minted by the operator: `POST /v1/keys` (`{"label": ...}`, optional
`max_pages` / `max_concurrency` quotas) accepts only the operator token
(`CRAWLUTRON_KEY_ADMIN_TOKEN`) presented as `X-API-Key` -- a caller key at
the keys routes is a 401, and an unconfigured token seals key management
(#436). Callers present the issued key as `X-API-Key` (or an
`Authorization: Bearer` token). Jobs and results created under a key are
readable only under that key: `GET /v1/crawl/{request_id}`, its `/trace`, its
`/v1/explain/{request_id}` forensics read, and the `/v1/jobs` reads answer 404
to any other caller. Requests with no key are anonymous and keep the legacy
behavior (anonymous rows stay anonymous-readable).
A wrong or revoked key is 401; a crawl past the key's page or concurrency
quota is 429 `quota_exceeded`. Omitted key quotas are not unlimited: a key
minted without `max_pages` gets the bounded default 100, and a stated `0` is the
only unbounded spelling (an omitted `max_concurrency` stays `0`). A keyed crawl's
cookies are always namespaced to
the key id; anonymous crawls share one bounded cookie jar and a declaration of
`request_profile.cookie_namespace` on any door is refused with 422
`anonymous_cookie_namespace` (#559). Per-caller request counts
are exposed in `/metrics` as `crawler_crawl_requests_total{caller="<key_id>"}`.

Operator token (`CRAWLUTRON_KEY_ADMIN_TOKEN`) rotation is a redeploy: set a new
value and restart the service. Comparison is constant-time (`secrets.compare_digest`);
there is no in-place hot rotation, so the previous value stops working only when
the new process starts.

## Liveness and Readiness

`GET /health` is intentionally lightweight: it confirms the FastAPI process can
respond, and it does not start a browser, inspect crawl saturation, or perform
upstream network work. Docker healthchecks target `/health` so a saturated
crawler is not marked dead only because long-running crawl work is active.

`GET /ready` reports `status`, `active_requests`, `max_active_requests`, and
`saturated`. HTTP 503 from `/ready` means crawl work is at configured capacity
and callers should treat it as backpressure; it is not proof that the process
crashed. Confirm process liveness with `/health` and back off, queue, or retry
later when `/ready` reports `ready`.

Blocking direct HTTP fetches, document extraction, main-text extraction, and
synchronous browser work are offloaded from the FastAPI event loop. This
preserves `/health` responsiveness while crawls run, but it does not make
individual crawl requests instantaneous; caller read timeouts still need to
cover the chosen policy and batch size.

## Current Policy Schema

Current policy schema version: `2026-06-23`.

Supported strategy names (fetch strategies):

- `HTTP_DECLARED_CRAWLER` — Transparent direct HTTP with declared crawler User-Agent
- `HTTP_CFFI_IMPERSONATE` — TLS-fingerprint-impersonated HTTP via curl_cffi (browser-shaped headers, for sites that reject non-browser clients)
- `BROWSER_HEADLESS` — Headless Firefox rendering via Camoucat
- `BROWSER_HEADED_WARMED` — Headed Firefox with warmup URLs

Supported extraction methods (parsing pipelines, orthogonal to fetch strategy):

- `full` — Unified in-house pipeline (HTML main text, documents, plain text)
- `document` — Forces the in-house document path for PDFs and non-HTML bodies

Policy fields agents may send:

- `schema_version`
- `strategies`
- `limits.timeout_seconds`
- `limits.max_retries`
- `limits.challenge_wait_seconds`
- `limits.max_discovered_links`
- `limits.max_depth`
- `limits.max_pages`
- `limits.total_url_budget_seconds`
- `headers`
- `request_profile`
- `browser_profile`
- `discovery`
- `chunking` (optional `{strategy: heading_path}`; returns `chunks` with stable `chunk_id`,
  `heading_path`, exact code-point `char_offsets` into `markdown` (Python `str` indices, not UTF-16
  or UTF-8 bytes), and an approximate `token_count`. Supported on `/v1/crawl` and `/v1/jobs`;
  `/v1/map` refuses it with code `chunking_not_supported_on_map` because map responses carry URLs
  only. Identical `heading_path` + text sections under one URL intentionally share one `chunk_id`;
  `chunk_ordinal` and `char_offsets` distinguish them.)

## Recommended Browser Fallback Policy

```json
{
  "schema_version": "2026-06-23",
  "strategies": ["HTTP_DECLARED_CRAWLER", "HTTP_CFFI_IMPERSONATE", "BROWSER_HEADLESS"],
  "extraction": "full",
  "limits": {
    "timeout_seconds": 30,
    "max_retries": 2,
    "challenge_wait_seconds": 15,
    "max_discovered_links": 250
  },
  "request_profile": {
    "user_agent_family": "desktop_chrome",
    "accept_languages": ["en-US", "en;q=0.9"]
  },
  "browser_profile": {
    "viewport": "desktop",
    "resource_mode": "full",
    "auto_accept_cookie_consent": false
  },
  "discovery": {
    "robots": true,
    "sitemaps": true,
    "feeds": true
  }
}
```

## Response Fields Agents Should Preserve

Persist these fields downstream for auditability and policy review:

- `status`
- `classification`
- `classification_evidence`
- `diagnostics`
- `selected_strategy`
- `attempted_strategies`
- `quality_score`
- `final_url`
- `http_status`
- `content_type`
- `text`
- `html`, when intentionally requested and storage is safe
- `extraction_method`
- `discovered_links`
- `discovered_link_count`
- `discovered_links_truncated`
- `chunks` (when requested via `policy.chunking`; capped per result at the service's
  `MAX_CHUNKS_PER_PAGE` safety bound)
- `chunks_truncated` (true when the chunk cap dropped sections, false when chunking ran untruncated,
  null when chunking was not requested or `markdown` was absent)
- `chunks_next_offset` (code-point `markdown` offset where the next chunk page would resume when
  `chunks_truncated` is true; emitted for a future resume knob and not yet accepted on any request
  field; null otherwise)
- `error`
- `provenance` (unsigned per-result provenance block derived from existing result fields:
  schema version, selected strategy, user-agent token, allowlisted robots diagnostics, and
  sha256 hashes of delivered raw/extracted content)
- `receipt` (signed provenance receipt `{receipt_id, key_id, issued_at, signature}` when the
  operator configured a receipt keyring; `null` when signing is disabled)
- `policy_manifest` (bounded rule-level policy decisions recorded during the crawl)
- `validators` (origin `etag` / `last_modified`; feed back via
  `CrawlRequest.validators` keyed by URL with `if_none_match` / `if_modified_since`
  to revalidate cheaply — a `304` yields a `not_modified` result with no content
  instead of a full fetch)

## Result Retrieval

Completed `/v1/crawl` responses are stored under their `request_id` (default
retention: 1 hour / 1000 entries) and retrievable at `GET /v1/crawl/{request_id}` —
the same URL advertised as `status_url` in `async_mode`/webhook-accepted 202
responses. A synchronous `POST /v1/crawl` is bounded by the caller's policy timeout
(`limits.timeout_seconds`, 1-120s): a crawl exceeding it is refused as a typed 504
(`effect_timeout`), never an empty 200. Duration scales with `max_depth`, `max_pages`,
per-domain politeness delays, and per-URL `total_url_budget_seconds`. For long crawls
use `async_mode=true` (or `webhook_url`) for an immediate 202, or `POST /v1/jobs` for
durable resumable whole-site jobs.
Per-domain concurrency, delays, and circuit breakers are enforced **within one
request** (each request runs its own scheduler); concurrent requests each enforce
them independently, so serializing or pacing across requests is the caller's job
— the service is stateless and does not aggregate per-domain politeness across
callers, requests, or worker processes.
For large or recursive crawls, submit with `async_mode=true` (or `webhook_url`) to
get an immediate 202 + `status_url` and poll it, or use `POST /v1/jobs` for durable,
resumable whole-site jobs. Use `GET /v1/crawl/{request_id}` both to poll an async
result and to recover a result if your HTTP connection drops mid-response.

## Signed Provenance Receipts

Signing is operator-configured with two dedicated knobs: `CRAWLUTRON_RECEIPT_HMAC_KEYRING`
(JSON object mapping key id to an opaque UTF-8 secret; key ids are 1-64 chars of
`A-Za-z0-9._-`, secrets are 32-4096 UTF-8 bytes, duplicate key ids refuse at startup) and
`CRAWLUTRON_RECEIPT_ACTIVE_KEY_ID` (a key in the ring; a blank pair disables signing, while
half-configured or malformed settings refuse at startup). Old key ids stay in the ring so
existing receipts verify across redeploys; new receipts sign under the active key id.

Every shaped result (`POST /v1/crawl` sync or async single-shot, shared MCP shaping, and inline
`POST /v1/render` results) carries `receipt` beside `provenance`, including failed-result rows.
When signing is disabled the field is present as `receipt: null`. Receipts never include the
keyring secrets, raw pinned IPs, or webhook URLs. Receipts ride the existing result row and
its TTL (no new table or retention window) and are never re-signed on read; `admin_audit_store`
stays the operator-action ledger, while receipts are the fetch ledger.

`GET /v1/receipts/{request_id}` is owner-scoped like the replay doors and returns
`{receipt_id, receipts: [{receipt_id, key_id, issued_at, provenance, signature}, ...]}` in
result submission order. It answers `202 pending` while a single-shot crawl is running, `404
not_found` for unknown, expired, foreign, unsigned, legacy or malformed rows, and for whole-site
`/v1/jobs` rows or inline `/v1/render` ids (both excluded in this slice), and `401` for a wrong
presented credential. There is no verify endpoint; verification is offline only.

The signed canonical payload is exactly these four keys, serialized as compact sorted-key ASCII
JSON (`ensure_ascii=True`, `separators=(",", ":")`, `sort_keys=True`):

```json
{"issued_at":1700000000,"key_id":"2026-12","provenance":{"extracted_content_sha256":null,"raw_content_sha256":null,"robots_allowed":true,"robots_evaluation":"evaluated","robots_source_url":"https://example.com/robots.txt","schema_version":"1","strategy":"HTTP_DECLARED_CRAWLER","ua_token":"crawlutron"},"receipt_id":"crawl_golden_receipt_0001"}
```

`signature` is the lowercase hex HMAC-SHA256 digest of those exact canonical UTF-8 bytes keyed
with the secret for `key_id`; `issued_at` is integer epoch seconds from the service clock.
Offline verification uses only the receipt, the provenance block, and the operator's key for
`key_id`:

```python
import hashlib
import hmac
import json

payload = {
    "receipt_id": receipt["receipt_id"],
    "key_id": receipt["key_id"],
    "issued_at": receipt["issued_at"],
    "provenance": provenance,
}
canonical = json.dumps(
    payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
).encode("utf-8")
expected = hmac.new(secret.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
assert hmac.compare_digest(receipt["signature"], expected)
```

## Retry Identity

`POST /v1/crawl` (the async 202 path) and `POST /v1/jobs` accept an optional
`Idempotency-Key` header (at most 256 characters). With the header, the job handle is
derived as `HMAC(server webhook secret, caller identity + token + canonical payload)`;
the job-row primary key makes a retry of one logical request answer with the original
`request_id` / `status_url` (or `job_id`) instead of starting a second crawl. Requests
without the header mint a fresh handle exactly as before.

The token is caller-supplied, case-sensitive, and must stay stable across retries.
Reusing it with a changed payload or a different caller identity derives a different
handle — the old job is never silently returned. Anonymous callers share one bounded
identity bucket, so two anonymous requests with the same token and payload are one
logical request. Configure `CRAWLUTRON_WEBHOOK_SECRET` in every deployment so handles
are not predictable. There is no server-side token state and no retention window: the
caller owns the token and keeps it for as long as a retry remains possible.

## Webhook Delivery Guarantee

Webhook callbacks are **at-least-once**: a transient status or transport error is
retried, so a receiver may see the same payload more than once. Every attempt of
one delivery carries the same `X-Crawlutron-Webhook-Delivery` header (32 hex
characters, minted once per delivery) — dedupe on that header, not on the payload.

## Diagnostics Interpretation

`diagnostics` is structured metadata for operators and caller-owned crawl
policy decisions. Current diagnostics may include:

- `request_profile`: direct HTTP profile used.
- `retry`: attempt count and transient error evidence.
- `cooldown`: `Retry-After`-derived per-domain cooldown hints.
- `runtime`: elapsed time and final URL.
- `robots`: robots URL, crawl delay, and sitemap hints. On a robots denial (crawl diagnostics and render refusal metadata) it also carries `truncated` (true when the rule set was capped; a dropped Disallow fails closed); `/v1/admit` reports the same capped state as `robots_truncated` when `check_robots` runs, null otherwise.
- `discovery`: sitemap URLs and feed links discovered from robots, common sitemap locations, or HTML alternate links.
- `browser_profile`: browser state, viewport, resource mode, cookie jar hints, and the `auto_accept_cookie_consent` opt-in (default false).
- `content_metrics`: visible text length, HTML length, link count, frame count, form count, frameset presence, and text-to-HTML ratio.
- `frames`: legacy `<frame>` / `<iframe>` URLs with normalized URLs, frame names, titles, source URL, host, and same-host flags. URL-valued attributes stay raw until the URL door; a URL carrying a pair-shaped query/path/userinfo credential or ambiguous encoded name masks the whole affected component while preserving scheme and host: `https://example.com/embed?[REDACTED]`, `https://example.com/embed#[REDACTED]`. A path-only secret word without a pair shape stays raw. A frame whose URL projection is masked or unparseable and cannot resolve a host is unresolved: `host` is `""`, `is_same_host` is `false`, and `url` carries the raw component projection; a component-masked URL that still resolves keeps its host facts. A free-text token carrying one masks the whole token. A frame that declares `srcdoc` carries the sub-document as `srcdoc`, masked the same whole-token rule; when the sub-document holds a withheld control value the field is `[REDACTED]` instead of the markup.
- `forms`: form method/action/target/name/id metadata and control summaries. Form actions classify raw first: quiet actions resolve to normalized URLs, while a pair-shaped credential-bearing action keeps its raw component-masked projection (`?[REDACTED]`, `[REDACTED]`, `#[REDACTED]`); path-only secret words without a pair shape stay raw; forms are not submitted automatically. A control whose type or name is secret never carries a `value` key at all.
- `admission_refusal`, `retryable`, `error_code`: present on every `admission_stalled` row, naming which admission refusal produced it and whether a retry can succeed.

Agents should treat diagnostics as evidence for reviewable policy suggestions,
not automatic host-policy mutation. A sparse frameset can return HTTP 200 and
`rendered` while still receiving a low `quality_score`; inspect
`diagnostics.frames` and crawl selected frame URLs explicitly when appropriate.

## Classification Handling

Do not attempt to bypass these terminal or reviewable classifications:

- `captcha_detected`
- `bot_challenge_detected`
- `access_denied`
- `login_required`
- `paywall_detected`
- `rate_limited`
- `cookie_consent_required`
- `javascript_required`
- `unsupported_browser`
- `geolocation_blocked`
- `waf_challenge_detected`
- `robots_disallowed`
- `binary_no_text`

Treat `rendered` plus a useful `quality_score` and content metrics as content
success. Do not treat HTTP 200 alone as success.

`admission_stalled` is terminal too, for a different reason: the page was never
dispatched, so there is no challenge to bypass — see below.

### Refused batches (`admission_stalled`)

When admission refuses a batch, every page in it is reported as `admission_stalled`
instead of being dispatched or silently dropped: those pages were never fetched, so
the rows ARE the response. Each row carries `diagnostics.admission_refusal`,
`diagnostics.retryable`, and `diagnostics.error_code = "admission_stalled"`:

- `admission_refusal: "oversize"` — the batch fits no admission lane and
  `retryable` is `false`: retrying the same batch cannot succeed.
- `admission_refusal: "stale"` — a resource sensor was stale when the batch was
  offered and `retryable` is `true`: the gate rechecks, so a retry can be admitted.

Diagnostics of one refused page per reason, measured on this service:

```json
[{"retryable": false, "error_code": "admission_stalled", "admission_refusal": "oversize"},
 {"retryable": true, "error_code": "admission_stalled", "admission_refusal": "stale"}]
```

## Link and Discovery Boundaries

The service reports bounded `discovered_links`, frame URLs, form metadata,
sitemap candidates, and feed candidates. It guarantees "never the same page twice"
*within a request* — submitted URLs are deduped by canonical page identity (host
case, default port, fragment, trailing slash, UTM/tracking params, and query-param
order are normalized), and successful fetches are reused across requests within the
content-cache TTL. It does not own *cross-run* recursive frontier expansion, frontier
dedupe/persistence, form submission, pagination state, or application-specific scope
rules. Caller applications own those responsibilities.

Use `discovered_link_count` and `discovered_links_truncated` to decide whether
to rerun with a higher `limits.max_discovered_links` value. Treat discovered
pagination URLs as evidence only when form/search state matters; callers must
preserve the original search criteria before enqueueing paginated result URLs.

## Web Search (`POST /v1/search`)

`POST /v1/search` discovers public URLs from a query. It returns SERP-style
results and **does not crawl** them — pipe result URLs into `POST /v1/crawl`.

- Response shape: `{success, query, provider, limit, data: [{url, title, description}]}`.
- The active provider is operator-configured, not caller-selected:
  `CRAWLUTRON_SEARCH_PROVIDER` (`auto` | `tavily` | `brave` | `serper` |
  `duckduckgo`). `auto` activates the first configured keyed provider
  (Tavily → Brave → Serper) and falls back to the keyless DuckDuckGo HTML
  endpoint when no key is set. `GET /v1/capabilities` reports
  `search.active_provider` and `search.configured_providers`.
- Result URLs pass the same public-URL validation as crawl targets:
  loopback/private targets are dropped, never returned.
- Provider failures surface as `502 search_provider_error`; a selected but
  unconfigured provider surfaces as `503 search_provider_unavailable` naming
  the missing `*_API_KEY` variable.
- Result titles and snippets are provider-supplied and unverified; treat them
  as hints until the URL itself is crawled.

## MCP (MCP 2026-07-28)

`POST /mcp` exposes the crawler's four primitives as MCP tools over the
**2026-07-28** protocol (streamable HTTP). The endpoint answers the
`initialize`/`ping` handshake every MCP client opens with but keeps **no
sessions**: every request after the handshake carries its protocol version and
client capabilities in `_meta`, and the transport requires
`MCP-Protocol-Version`, `Mcp-Method`, and (for `tools/call`) `Mcp-Name` headers
that MUST match the body. `initialize` is exempt: it is the request that
negotiates the version, so it carries neither requirement.

- `initialize` / `ping` — the handshake: the negotiated protocol version (the
  client's when this server speaks it, else this server's latest), capabilities,
  and server identity, then an empty liveness result. `initialize`'s
  `notifications/initialized` is accepted and never answered.
- `server/discover` (required by the spec) — lists supported protocol
  versions, capabilities, and server identity.
- `tools/list` — exposes `search`, `crawl`, `map`, `render`, the stored-crawl read tools, the explain tools `explain_url` / `explain_run`, and the job tools `create_job` / `list_jobs` / `get_job` / `control_job` / `delete_job` with JSON-Schema
  inputs. The tools mirror the REST endpoints exactly and delegate to the same
  handlers, so **all four strategies and every extraction method are available
  through MCP**; the crawl/map tools accept the full default strategy chain.
- `tools/call` — returns `resultType: "complete"` with text `content` and
  `structuredContent`; tool execution failures return `isError: true` with an
  actionable message.
- Webhook/async delivery (`async_mode` / `webhook_url`) is intentionally not
  exposed over MCP; those arguments are rejected with a tool error naming
  `POST /v1/crawl`.
- Validation: missing/mismatched headers → `400` with `-32020`/`-32022`;
  missing `_meta` → `400 -32602`; unknown RPC method → `404 -32601`; unknown
  tool → `-32602` "Unknown tool"; non-loopback `Origin` → `403`.

## Safe Operation

The service is designed for local public-page crawling only. Agents must not
add Cloudflare bypass, WAF bypass, CAPTCHA solving, authentication bypass,
paywall bypass, proxy rotation, identity rotation, credential injection,
public network binding, or broad unqualified `docker compose up -d`
workflows. Passive challenge waiting may observe whether a public page
resolves during the configured timeout, but it must not click, solve,
outsource, evade, or continue after explicit denial. Cookie-consent
auto-accept (`browser_profile.auto_accept_cookie_consent`) is disabled by
default; when explicitly opted in, the browser may click consent banners
on the caller's behalf.

Use the targeted helper for local operation (from the repository root):

```bash
make test                      # fast hermetic test suite
python3 -m pytest -q           # same, via pytest directly
./scripts/run-tests.sh         # bash entry point mirroring make test
docker compose build crawlutron
# Run the container on 127.0.0.1:8765 (recreates only this service):
docker compose up -d crawlutron
```

## Fixture and Regression Corpus

Real fixture coverage lives under `tests/fixtures/crawlutron/`, with a
manifest at `tests/fixtures/crawlutron/manifest.json`. The Mass.gov
fixtures cover direct HTTP `access_denied` with successful browser fallback
and guard against false `rate_limited` classifications from script/style
contents.