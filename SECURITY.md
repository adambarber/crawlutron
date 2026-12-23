# Security Policy

## Supported Versions

Security fixes are provided for the current release line only. The table below
is rendered from the released version in `.release-please-manifest.json`
(the same value `pyproject.toml` declares) by `scripts/render_release_pins.py`
on the release PR; `tests/invariants/test_doc_drift_contract.py` fails if it drifts.

<!-- SUPPORTED_VERSIONS:BEGIN -->
| Version | Supported     |
|---------|---------------|
| 0.7.x   | Yes (current) |
| < 0.7   | No            |
<!-- SUPPORTED_VERSIONS:END -->

## Reporting a Vulnerability

Please **do not file public issues** for suspected security vulnerabilities.

Open a private security advisory on GitHub with:

- A description of the vulnerability and the affected component.
- Reproduction steps (a minimal request payload is ideal).
- The expected vs. observed behavior.

We aim to acknowledge reports within 2 business days and to ship a fix or
mitigation within 30 days for confirmed issues. Reporters will be credited
in the release notes unless they request anonymity.

## Threat Model

The crawlutron is designed for **localhost or trusted-network** operation.
It is a powerful SSRF-enabled service that:

- Resolves and **pins** the IP of every URL it fetches to defeat DNS
  rebinding (finding F9 in `docs/reviews/ADVERSARIAL_REVIEW_BROWSER_CRAWLER.md`).
- Validates every redirect hop manually so a `302 -> 169.254.169.254/`
  cannot be followed.
- Pins the browser navigation IP and re-validates post-redirect URLs.
- Caps request bodies (16 MiB), decompressed responses (derived from the
  RAM budget divided by derived concurrency and workers, with a 256 KiB
  floor and a 10 MiB default ceiling, and a caller-tunable hard ceiling
  up to 1 GiB) and HTML-size-to-lxml input (4 MiB) so a malicious
  input cannot exhaust memory or pin a worker.
- Default-binds to `127.0.0.1`; callers authenticate with an API key
  (`X-API-Key` / `Authorization: Bearer`), keyless requests crawl as a shared
  bounded anonymous identity, and key issuance is operator-gated via `/v1/keys`
  (`CRAWLUTRON_KEY_ADMIN_TOKEN`). Any exposure beyond localhost must still add
  a transport authentication layer
  (recommendation: Caddy basic-auth or an upstream reverse proxy). Built-in
  per-caller auth is the caller security boundary: API keys issued and
  revoked through `/v1/keys` (`X-API-Key` / `Authorization: Bearer`),
  key-isolated jobs and results, and rate-limited key verification (#653).
  The proxy is transport-layer hardening (TLS termination, `Server` header
  stripping, request-id logging), not a substitute for caller auth.

### What it deliberately does **not** do

- Solve CAPTCHAs or bypass anti-bot challenges.
- Inject credentials, rotate proxies, or rotate identities.
- Bypass paywalls, logins, or any access control on the target.

### Known residual weaknesses

- **Browser egress is proxy-owned (S4, #1364).** Browser navigation and
  subresources route through the loopback egress proxy at launch; the browser
  hands hostnames to the proxy, which resolves, applies HostPolicy/SSRF checks,
  pins the IP, and dials. The browser never resolves target hostnames.
- **Credential origins ride the egress guard.** Credential origins pass the
  same SSRF egress check as crawl targets: a private/loopback credential origin
  requires `CRAWLUTRON_ALLOW_PRIVATE_TARGETS=1`.
- **S7 — secrets are never written at rest, and refuse to reload as plaintext.**
  Stored policy rows (`crawl_jobs.policy`) are REDACTED: the JSON serializer
  masks every `SecretStr` value (`[REDACTED]`), so credential material lives
  only in the live process (and the caller's request). A row carrying plaintext
  credential values is a defect. The contract is bidirectional: because the
  stored row holds no secrets, a PAUSED job resumed from it has no credential
  material — the marker value is REFUSED at the credential read edge (typed
  ValueError naming the field), so a resumed job fails loud and typed instead
  of crawling with `Authorization: Bearer [REDACTED]`; re-supply the caller's
  credentials to resume a credentialed crawl. The `watches.webhook_url`
  column is covered by the same law twice over: `WebhookTarget.admit` refuses
  a webhook URL whose query carries a credential-shaped parameter name (typed
  ValueError → 422 at the create door), and the column stores the target only
  encrypted, bound to its watch id by the shared at-rest cipher
  (`packages/core/src/crawlutron/storage/at_rest.py`); a store with no encryption key refuses a webhook
  registration by name instead of writing it verbatim, while pre-existing plaintext
  targets stay readable so an unkeyed deployment keeps delivering until a key is
  configured and the boot pass seals them. The schema seeds a pending seal row (NULL
  `sealed_at`); the one-time boot pass re-seals pre-encryption rows and stamps it,
  even when the store already holds encrypted rows. A stamped seal, a missing marker
  row, or a store holding encrypted rows refuses a plaintext row as `sealed` at its
  first read, so the refusal does not depend on the process that ran the pass, and
  deleting the marker never re-adopts the plaintext era. The same cipher binds
  coordination-cookie rows to their (namespace, host) slot and seals their plaintext
  era the same way. Secrets reach the webhook receiver in the HMAC-signed POST
  body, never URL params.
- **S6 — browser-initiated requests are proxy-mediated, route checks are
  per-request.** The browser is launched with the loopback egress proxy
  (`packages/core/src/crawlutron/transport/browser_targets.py`, wired via
  `wire_ssrf_guards`), so sockets are proxy-mediated. The Playwright route
  handler remains a fail-closed per-request NormalizedUrl admission complement;
  it does not form a session-level policy. JavaScript a hostile rendered page
  runs (XHR/fetch/WebSocket, service workers, or non-http schemes) may still
  attempt requests, but egress dials are owned by the proxy's SSRF/pinning
  door. Related residual: a webhook announcement whose in-flight delivery set
  is at `DELIVERIES_CAP` is dropped (logged `webhook_delivery_refused_at_cap`)
  and not retried until the watch's state changes again.
- **S5b — the anonymous meter keys on the direct peer unless a proxy hop is
  declared (#981, #741).** `packages/rest/src/crawlutron_rest/api/throttle.py`
  meters anonymous traffic per client address, and the bucket ledger fails
  CLOSED at 1024 live buckets: churn refuses the new caller rather than
  evicting an active bucket, so a flood cannot reset a spent budget. With
  `CRAWLUTRON_TRUSTED_PROXY_HOPS=0` (default) the key is the direct peer and no
  forwarded header is read. Setting N>0 trusts the rightmost `X-Forwarded-For`
  entry N hops back -- correct only when exactly N proxies front the service.
  Residuals: a proxy that FORWARDS a client-supplied `X-Forwarded-For`
  (instead of replacing it) collapses callers into one bucket or lets a caller
  forge one, and IPv6 rotation inside one /64 defeats a per-address bucket. Both
  are deployment responsibilities: keep N exact, strip client forwarded headers
  at the edge, and rate-limit IPv6 at the proxy. One residual is out of the
  meter's reach: the key-verify ladders (`get_caller_identity`,
  `get_keys_caller`, and the operator guard in `route_layer.py`) key their
  failure buckets on the direct peer, so at N>0 five wrong key bodies from one
  client put the whole proxy's address into a 60-second cooldown and lock out
  every client behind it.
- **S5 — caller key secrets are verified with salted PBKDF2-SHA256.** Issued
  secrets embed their key id (`ck_<key_id>.<body>`, 256-bit-entropy body via
  `secrets.token_urlsafe(32)`). At rest the key row stores a salted
  PBKDF2-SHA256 digest (210,000 iterations, per-key 16-byte salt,
  `packages/core/src/crawlutron/storage/caller_key_store.py`); verification is one primary-key
  lookup plus one PBKDF2 run, with a miss burning the same derivation against
  a fixed dummy digest so timing is uniform. That derivation is **metered**
  (#653): five consecutive failed verifications from the same presented
  credential trip a 60-second fail-closed cooldown that answers `429
  key_verify_throttled` without running the PBKDF2 again. Buckets key on a
  SHA-256 of the FULL presented secret (#675): garbage bodies under a
  victim's public key id cool their own buckets, never the victim's, so
  third-party lockout requires the victim's secret itself. The bucket ledger
  is LRU-capped at 1024 entries (cooling buckets are eviction-exempt); an
  attacker can still fill the ledger with distinct garbage (bounded memory,
  no service refusal), and a caller who genuinely forgets their own secret
  5x still locks THEMSELVES out for 60s. The /v1/keys admin door keeps one
  shared bucket (#659): 5 wrong operator-token guesses lock the operator's
  correct token out for 60s -- accepted griefing, refreshable. Residual: entropy
  of the secret, not the KDF, is the real guard; do not reuse this pattern
  for human-chosen secrets.

### Dangerous environment escape hatches

The README's "Dangerous environment escape hatches" table is the single
source (derived from the live settings/env code) for every `CRAWLUTRON_*`
variable that weakens a safety default. Keep `CRAWLUTRON_RESPECT_ROBOTS` and
`CRAWLUTRON_ALLOW_PRIVATE_TARGETS` unset in production. Webhook delivery is
https-only (#651): both webhook doors refuse `http://` callback targets.

## Operational Guidance

- Never expose this service to the public internet without authentication,
  rate-limiting, and a concurrency cap on a per-client basis.
- Keep `CRAWLUTRON_ALLOW_PRIVATE_TARGETS=0` in production; the service is
  loopback-default and this exemption is local-dev only. Setting it logs a
  `SSRF private-target guard DISABLED` WARNING at first use; treat that line
  in your logs as a finding.
- Keep `CRAWLUTRON_COOKIE_PERSISTENCE_ENABLED=false` unless you
  understand the cross-tenant cookie-leak risk. Keyed crawls are always
  namespaced to their key id; anonymous crawls share one bounded jar and may
  not declare `request_profile.cookie_namespace` (the declaration is a 422).
- Run behind a reverse proxy that strips `Server` headers and adds
  request-id logging.

## Watch URLs

- Watch URLs carrying credential-shaped query parameters (names matching the
  secret-vocabulary door, e.g. `token`, `api_key`, `password`) are refused at
  creation with a 422 naming the parameter. Watch URLs are echoed verbatim to
  webhook receivers on change, so the raw spelling never carries a secret.
- Registering a watch with a webhook target requires an authenticated caller
  (#1151): the anonymous identity may register poll-only watches, but a
  `webhook_url` registration is refused with a 401 naming authentication,
  because it turns the service into a third-party POST relay. Webhook delivery
  is HMAC-signed only when `CRAWLUTRON_WEBHOOK_SECRET` is set; unsigned
  delivery is the documented posture and never fails closed (#655).

## Webhook delivery

- One-shot crawl webhook delivery requires an authenticated caller: an
  anonymous request carrying `webhook_url` is refused with a 401 naming
  authentication, the same posture as watch webhooks, which require an
  authenticated caller (#1151).

## Audit Trail

- `docs/reviews/ADVERSARIAL_REVIEW_BROWSER_CRAWLER.md` tracks the findings and
  remediation of past adversarial reviews (last updated 2026-08-21).
