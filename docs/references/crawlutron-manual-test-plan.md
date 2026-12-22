# Crawlutron Service — Manual Test Plan

**Service:** `crawlutron` (Policy-driven universal crawler execution service)
**Image:** built from the service app's `apps/service/Dockerfile` (`docker compose build crawlutron`)
**Base URL (local):** `http://127.0.0.1:8765`
**Policy schema version:** `2026-06-23` (from `/v1/capabilities`)

This document is the authoritative manual test plan. It maps the service's externally
observable capabilities to executable test cases and names the machine-readable surfaces
that stay authoritative:

- `GET /openapi.json` — OpenAPI schema and the full endpoint inventory
- `GET /v1/capabilities` — strategies, extractions, classifications, default limits, features
- `GET /v1/agent-hints` — AI agent guidance and example policies
- `tools/list` over `POST /mcp` — the live MCP tool roster
- `apps/service/Dockerfile` — the 5 build stages (`builder`, `camoufox-binary`, `runtime-base`, `development`, `runtime`) and the Camoufox fetch step `scripts/camoufox_offline_fetch.py`
- `docker-compose.yml` — deployment topology, the `crawlutron`/`egress-proxy`/`api-ingress` services, and the `extra_hosts` sinkhole list

Out of scope: load/performance testing, fuzzing, and browser internals that are not exposed via the API contract.

## 1. Build & Deploy

```bash
# From repo root
docker compose build crawlutron

# Bring up the dependency graph (crawlutron + egress-proxy), then the loopback
# API ingress relay that owns the published loopback port 8765:
docker compose up -d api-ingress

# Wait for liveness
for i in $(seq 1 30); do
  curl -fsS http://127.0.0.1:8765/health && break
  sleep 2
done
```

`api-ingress` depends on `crawlutron`, which depends on `egress-proxy`, so
`docker compose up -d api-ingress` starts the whole graph; only `api-ingress`
publishes `127.0.0.1:8765` to the host loopback. `crawlutron` itself binds
loopback-only inside the internal network, reachable through the relay.

**Build expectations:**
- 5 stages: `builder` → `camoufox-binary` → `runtime-base` → `development` → `runtime`.
- `scripts/camoufox_offline_fetch.py` fetches the browser binary in the isolated `camoufox-binary` stage.
- Image runs `crawlutron-service` (the app entry point) on `0.0.0.0:8765`.
- Healthcheck `python /app/scripts/healthcheck.py http://localhost:8765/health` passes.

## 2. Prerequisites

- Docker / OrbStack with BuildKit enabled.
- Ability to `docker compose build` and `docker compose up`.
- Outbound internet access from the container (the crawler fetches public URLs).
- `curl` + `jq` on the host for executing cases.
- For SSRF/private-target cases: default deny behavior (no `CRAWLUTRON_ALLOW_PRIVATE_TARGETS=1`).

### 2.1 Environment variables (defaults shown)

| Variable | Default | Effect |
|---|---|---|
| `CRAWLUTRON_WORKERS` | 1 | uvicorn workers |
| `CRAWLUTRON_GLOBAL_CONCURRENCY` | RAM-derived | Concurrency floor for the recursive dispatcher |
| `CRAWLUTRON_PER_DOMAIN_CONCURRENCY` | 2 | Per-host parallel crawls |
| `CRAWLUTRON_PER_DOMAIN_DELAY_MS` | 500 | Delay between same-domain jobs |
| `CRAWLUTRON_MAX_BATCH_SIZE` | 50 | Max URLs per request |
| `CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS` | 30 | Per-strategy timeout |
| `CRAWLUTRON_DEFAULT_MAX_RETRIES` | 5 | Retries inside a strategy |
| `CRAWLUTRON_RESPECT_ROBOTS` | true | Honor robots.txt |
| `CRAWLUTRON_ALLOWED_HOSTS` | "" | Allowlist (empty = all public) |
| `CRAWLUTRON_DENIED_HOSTS` | "" | Denylist |
| `CRAWLUTRON_LOG_LEVEL` | info | Log verbosity |
| `CRAWLUTRON_ALLOW_PRIVATE_TARGETS` | unset | SSRF override |

## 3. Capability contracts (live, not enumerated here)

The endpoint count, strategy count, extraction count, tool roster and classification
count are not listed as numbers in this document because they change with the live
tree. Read them from the authoritative surfaces instead:

- `GET /v1/capabilities` reports `supported_strategies`, `supported_extractions` =
  `[full, document]`, `supported_classifications` (the live `CrawlClassification`
  enum), and `default_limits` (timeout_seconds=30, max_retries=5,
  max_discovered_links=100, ...).
- `GET /v1/agent-hints` reports strategies, extractions, guidance and example policies.
- `POST /mcp` `tools/list` reports the live MCP tool roster.
- `GET /openapi.json` and `GET /docs` give the OpenAPI schema and Swagger UI.

Every crawl contract smoke asserts valid JSON and the required shapes above rather
than a hardcoded roster.

## 4. Execution (Smoke Test)

Run the high-value subset to confirm end-to-end health. Each step prints PASS/FAIL.

```bash
B=http://127.0.0.1:8765
jq_ok() { jq -e "$1" >/dev/null 2>&1 && echo "PASS $2" || { echo "FAIL $2"; cat /tmp/r.json; }; }

# Discovery — valid JSON, authoritative surfaces
curl -fsS $B/health; echo " <- TC-HEALTH-01"
curl -fsS $B/ready | tee /tmp/r.json | jq_ok '.max_active_requests' TC-READY-01
curl -fsS $B/metrics | grep -q crawler_crawl_requests_total && echo "PASS TC-METRICS-01" || echo "FAIL TC-METRICS-01"
curl -fsS $B/v1/capabilities | jq -e '.supported_strategies|length==4' >/dev/null && echo "PASS TC-CAP-01" || echo "FAIL TC-CAP-01"
curl -fsS $B/v1/capabilities | jq -e '.supported_extractions == ["full","document"]' >/dev/null && echo "PASS TC-EXTRACTIONS" || echo "FAIL TC-EXTRACTIONS"
curl -fsS $B/v1/capabilities | jq -e '.supported_classifications' >/dev/null && echo "PASS TC-CLASSIFICATIONS" || echo "FAIL TC-CLASSIFICATIONS"
curl -fsS $B/v1/agent-hints | jq -e '.example_policies' >/dev/null && echo "PASS TC-HINTS-01" || echo "FAIL TC-HINTS-01"
curl -fsS $B/.well-known/crawler-service | jq -e '.links.openapi' >/dev/null && echo "PASS TC-WK-01" || echo "FAIL TC-WK-01"
curl -fsS $B/openapi.json | jq -e '.paths' >/dev/null && echo "PASS TC-OPENAPI-01" || echo "FAIL TC-OPENAPI-01"

# Crawl (public, reliable)
curl -fsS -X POST $B/v1/crawl -H 'Content-Type: application/json' \
  -d '{"url":"https://example.com","policy":{"strategies":["HTTP_DECLARED_CRAWLER","BROWSER_HEADLESS"],"limits":{"timeout_seconds":30,"max_retries":1,"max_discovered_links":50}}}' \
  | tee /tmp/r.json | jq_ok '.results[0].status=="success"' TC-CRAWL-HTTP-01

# SSRF (private target blocked)
curl -s -o /tmp/r.json -w '%{http_code}' -X POST $B/v1/crawl -H 'Content-Type: application/json' \
  -d '{"url":"http://127.0.0.1:8765/health"}' | grep -q 422 && echo "PASS TC-SSRF-01" || echo "FAIL TC-SSRF-01"
```

Block release on any FAIL in this smoke set.

---

Coverage: capabilities, agent-hints, well-known, OpenAPI, crawl and SSRF smoke cases.
