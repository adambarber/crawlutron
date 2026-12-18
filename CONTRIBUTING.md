# Contributing

Thanks for your interest in crawlutron. This document covers the
mechanics of submitting a change.

## Development Setup

```bash
# Clone + enter the repository
git clone https://github.com/adambarber/crawlutron.git
cd crawlutron

# Install the workspace members and pinned dev tools from uv.lock (Python 3.12+)
uv sync --extra dev
```

Plain `pip` cannot install this workspace: it ignores `[tool.uv.sources]`, so the
member wheels fall through to PyPI where they are not published. A pip-style
install of just the packages is `uv pip install -e packages/*`; the test and
toolchain pins still require `uv sync --extra dev`.

Logging is configured by ``packages/core/src/crawlutron/runtime.logging_config.configure_service_logging``
and lives entirely in this repository; no external shared-tree package is
required.

## Running the Test Suite

```bash
# Fast hermetic suite (the default; browser/slow/real_pbkdf2 deselected).
./scripts/run-tests.sh

# One test, by its exact id.
./scripts/run-tests.sh -k test_effective_cookie_namespace_defaults_to_caller

# The whole suite, no markers deselected (only honest on a machine with
# Camoufox, a reachable network, and a docker daemon).
./scripts/run-tests.sh -o addopts=
```

The default run is the fast suite, not the whole suite: it deselects the
browser, slow and real_pbkdf2 markers, so a green default run says nothing
about them. `make test`, `make test-all` and the pre-commit hooks read the same
`pytest.ini`; `make test-all` is the `-o addopts=` form.

The suite is hermetic by default: `tests/network_guard.py` fails any test that
dials a real host, so a test that needs the network must mock it or carry a
deselected marker. That is also why `-o addopts=` is only honest when the
machine can host the excluded tests: without that, the browser tests fail on
the guard (they download a fingerprint model) and the docker egress tests error
on the image build. On a machine without Camoufox, network or docker, run the
default suite; CI's dedicated jobs cover the excluded tests.

### Pre-commit hooks

`make install` runs `uv sync --extra dev` and then installs the git hooks, so
every commit runs the declared gates. The roster is `.pre-commit-config.yaml`,
not this paragraph: it is the single declaration of every hook, and it grows
and shrinks as gates land and seal. Run `make install` once per clone. A blocked
commit is the gate working: fix the finding, never pass `--no-verify`.

### Coverage floor

The CI coverage job enforces a 96.2% overall floor and the per-package floors;
a breach fails the Required quality gate. Both floor values come from the single
measured artifact `coverage-floors.json`; package roots are derived from the uv
workspace members. Floors ratchet UP only — a raise belongs in the same commit as
the coverage improvement that earns it. Codecov statuses are informational, and
the pre-push stage checks no coverage. To measure coverage locally, run
`make coverage-report`: it takes its `--cov` sources from
`scripts/coverage_source_pkgs.py` (the same derivation the CI door uses, covering
every member package and every yoyo migration directory), produces its own
measurement and a descriptive report with no threshold; the floors are enforced
only in CI.

## Live End-to-End Verification

Beyond the in-process suite, `scripts/e2e_verify.py` drives a *running*
service (default `http://127.0.0.1:8765`) and asserts on live responses:
health/discovery, anonymous and keyed crawls, `/.well-known`, 401/429
refusals, and cross-key read isolation.

```bash
python scripts/e2e_verify.py            # against the default service
python scripts/e2e_verify.py http://host:port https://example.org
```

This harness is a manual live-smoke command, not a CI gate: operators run it
against a deployed instance to confirm the live surface end to end.

Run `scripts/probe_session.py` to probe an arbitrary site through the real
browser + curl_cffi fetch ladder. Both scripts are import-safe: importing
them has no side effects, and the keyed checks only run when
`CRAWLUTRON_KEY_ADMIN_TOKEN` is set.

## Coding Style

- Python 3.12+ syntax; ruff enforces import order, pyupgrade, and the
  baseline PEP 8 checks (see `pyproject.toml`).
- 110-char line limit.
- Public functions take keyword arguments where the call site benefits.
- Every public module has a module-level docstring; every public function
  has a one-line summary plus a more detailed paragraph.

## Conduct

Review the change, not the contributor, and bring a reason rather than a
preference. `CODE_OF_CONDUCT.md` states the expectations in full.

## Submitting a Change

1. Branch off `main`.
2. Add tests for any behavioral change. New code without tests will not
   be merged.
3. Run the full fast suite locally and ensure it passes.
4. Open a PR with:
   - A description of the change and the motivation.
   - Links to any related issues.
   - A note on whether the change touches security-sensitive code
     (SSRF, cookies, persistence, resource limits).

## Security-Sensitive Areas

These require explicit review from a maintainer before merge:

- `packages/safe-url/src/safe_url/normalized_url.py` and `packages/safe-url/src/safe_url/host_policy.py` — the URL
  admission chokepoint: the `NormalizedUrl` constructor is the single place
  raw URL text is parsed, and the public/SSRF egress verdict plus the
  private-target opt-in are decided here.
- `packages/core/src/crawlutron/transport/pinned_transport.py` — transport SSRF guard
  (`resolve_and_pin_host`), request pinning,
  redirect-target admission, `Host:` header construction.
- `packages/core/src/crawlutron/transport/cookie_jar.py` — per-tenant cookie namespace
  (`COOKIE_NAMESPACE` ContextVar) and cookie isolation.
- `packages/core/src/crawlutron/transport/browser.py` and `browser_driver.py` — browser SSRF,
  storage_state path validation, opt-in cookie-consent auto-acceptance.
- `packages/core/src/crawlutron/transport/robots.py` and `packages/core/src/crawlutron/transport/robots_parse.py` — robots policy and
  rule cache; `parse_robots_rules` / `parse_robots_crawl_delay` must use
  `USER_AGENT_TOKEN`.
- `packages/core/src/crawlutron/safety/validation.py` — egress filter for scraped JS-endpoint URLs
  (`filter_js_endpoints`), resolved-address public check
  (`is_public_ip_value`).
- `packages/core/src/crawlutron/runtime/pressure_sizing.py` and `packages/core/src/crawlutron/transport/browser_pool.py` —
  browser-pool sizing from cgroup memory limits; `BROWSER_RAM_FRACTION`.
- `packages/rest/src/crawlutron_rest/main.py` — middleware order, body-size limits, error envelopes.
- `packages/core/src/crawlutron/service/webhooks.py` — webhook delivery (`deliver_pinned_webhook`).
- `packages/core/src/crawlutron/config/env.py` — `parse_bool_env` and the operator environment reads,
  including the private-target opt-in.
- `packages/core/src/crawlutron/extraction/output_formats.py` — CSV serialization (``_to_csv``),
  response serialization.
- `packages/core/src/crawlutron/config/settings.py` — defaults (paths, security knobs); changing a
  default is a security decision.

If your PR modifies any of these, please call it out in the description
and link the relevant section of `docs/reviews/ADVERSARIAL_REVIEW_BROWSER_CRAWLER.md`.
