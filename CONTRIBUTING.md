# Contributing

Thanks for your interest in crawlutron. This document covers the mechanics of
submitting a change, from prerequisites through a green first commit.

## Prerequisites

- Python 3.12+ and [uv](https://docs.astral.sh/uv/). `uv sync --extra dev` builds
  the workspace virtualenv from `uv.lock` and installs the pinned dev toolchain.
- git and make. `make install` runs the sync and installs the git hooks.
- Optional: Docker, for the compose/container instructions and the slow-marked
  egress tests that build an image.
- Optional: Camoufox, for browser-marked tests. After setup, fetch it once with
  `.venv/bin/python -m camoufox fetch`.

## Development Setup

```bash
# Clone + enter the repository
git clone https://github.com/adambarber/crawlutron.git
cd crawlutron

# Install workspace members, pinned dev tools, and both git hook stages
make install
```

`make install` runs `uv sync --extra dev`, then installs both hook stages with
`.venv/bin/pre-commit install --hook-type pre-commit --hook-type commit-msg`.
Run it once per clone. Without make, run those two commands directly:

```bash
uv sync --extra dev
.venv/bin/pre-commit install --hook-type pre-commit --hook-type commit-msg
```

Half-installing the hooks is the common first-commit trap: without the
`commit-msg` stage, a commit that breaks the laws in
[Commit and PR laws](#commit-and-pr-laws) is accepted locally and rejected
later.

Plain `pip` ignores `[tool.uv.sources]` and resolves member wheels from the
published index rather than the local checkout, so versions can differ from the
checkout and an unreleased version cannot resolve. Use the workspace path:
`uv sync --extra dev`, or `uv pip install -e packages/*` for just the packages;
the test and toolchain pins still require `uv sync --extra dev`.

### Verify the virtualenv points at this checkout

A copied or shared `.venv` can carry editable install paths (`.pth` files) that
point at a different worktree, so a test run or gate can import code from
elsewhere. Run this from the checkout root:

```bash
.venv/bin/python -c "import crawlutron; print(crawlutron.__file__)"
```

The printed path must be under the checkout you are editing. If it points at
another worktree, rebuild the virtualenv from this checkout with
`uv sync --frozen --extra dev`, then rerun `make install` to restore both hook
stages.

Logging is configured by ``packages/core/src/crawlutron/runtime.logging_config.configure_service_logging``
and lives entirely in this repository; no external shared-tree package is
required.

## Running the Test Suite

Use `./scripts/run-tests.sh` as the one test runner. No virtualenv activation is
needed: it resolves the checkout's virtualenv interpreter, changes to the
repository root, and forwards its arguments to pytest.

```bash
# Fast hermetic suite (the default; browser/slow/real_pbkdf2 deselected).
./scripts/run-tests.sh

# One test by node id: -o addopts= drops xdist and marker selection, so pytest
# collects just that named file instead of the full tree.
./scripts/run-tests.sh -o addopts= tests/invariants/test_readme_port_contract.py::test_every_port_a_readme_states_is_the_service_port

# The whole suite, no markers deselected (only honest on a machine with
# Camoufox, a reachable network, and a docker daemon).
./scripts/run-tests.sh -o addopts=
```

The default run is the fast suite, not the whole suite: it deselects the browser,
slow and real_pbkdf2 markers. Re-derive the numbers on your own checkout instead of
trusting a copied count: on this tree `./scripts/run-tests.sh --collect-only -q`
reports `17336/17363 tests collected (27 deselected)` in about 7 seconds. The
`-o addopts=` node-id example scopes collection to the named file: the same
`--collect-only -q -o addopts= <node-id>` invocation reports `1 test collected in
0.06s`, and the test run reports `1 passed in 0.54s`, because it also skips xdist
workers. `./scripts/run-tests.sh` runs the default fast suite in about two and a
half minutes on an 8-worker machine. Use the node-id loop while iterating and one
default run before committing.

The suite is hermetic by default: `tests/network_guard.py` fails any test that
dials a real host, so a test that needs the network must mock it or carry a
deselected marker. That is also why `-o addopts=` is only honest when the
machine can host the excluded tests: without Camoufox the browser tests fail on
the guard (they download a fingerprint model) and without Docker the slow-marked
egress tests error on the image build. On a machine without Camoufox, network or
Docker, run the default suite; CI's dedicated jobs cover the excluded tests.

### Pre-commit hooks

`make install` installs both the `pre-commit` and `commit-msg` hook stages, so
every commit runs the full gate battery declared in `.pre-commit-config.yaml`,
including the full randomized pytest battery. Expect a commit to take about as
long as the suite: iterate with the focused node-id command above and let the
pre-commit battery confirm the final tree. The zizmor workflow audit runs through
`uvx zizmor@1.32.0 ...`, so its first run downloads that pinned tool from the
network through uvx and takes longer; later runs reuse the uv cache. A blocked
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

## Commit and PR laws

The `commit-citation` hook in `.pre-commit-config.yaml` runs at the commit-msg
stage through `scripts/commit_citation_gate.py` and enforces five laws; each
refusal names the law that fired:

- **Citation**: every commit cites an issue, e.g. `Closes #123`.
- **Format**: the subject is a Conventional Commit, `type(scope): ...`, with
  type in `feat|fix|docs|chore|refactor|test|build|ci|perf` (scope optional).
- **Schema**: a breaking `feat!` touching
  `packages/core/src/crawlutron/models/crawl_policy.py` bumps
  `POLICY_SCHEMA_VERSION` in the same commit.
- **Trailer**: no `Co-authored-by:` trailer; this repository authorizes no
  co-author.
- **Author**: the commit author is not a probe identity in a reserved domain
  (`example.invalid`, `example.test`, `example.com`, `example.net`, `example.org`);
  a commit that cannot name its author is refused.

A pull request targets `main`, describes the change and its motivation, links
related issues with `Closes #N` on its own line, calls out security-sensitive
paths it touches, and records the commands and test evidence it ran. The release
flow and release-only checks live in [docs/RELEASE.md](docs/RELEASE.md).

## Live End-to-End Verification

Beyond the in-process suite, `scripts/e2e_verify.py` drives a *running*
service (default `http://127.0.0.1:8765`) and asserts on live responses:
health/discovery, anonymous and keyed crawls, `/.well-known`, 401/429
refusals, and cross-key read isolation.

```bash
.venv/bin/python scripts/e2e_verify.py            # against the default service
.venv/bin/python scripts/e2e_verify.py http://host:port https://example.org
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
3. Run the fast suite with `./scripts/run-tests.sh` and ensure it passes; use the
   node-id command above while iterating.
4. Install the hooks with `make install`, commit through them, and fix every
   finding instead of bypassing a hook.
5. Open a PR with:
   - A description of the change and the motivation.
   - Links to any related issues, with `Closes #N` on its own line.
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
