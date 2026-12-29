# REHEARSAL-SPEC — interface appendix (#1202)

Interface appendix for `scripts/release/*` entrypoints and scripts/coverage_reports.py. Downstream tasks code against these interfaces, never internals. `scripts/release/` is the live release-job layout; shared helpers are delegated via `scripts/release/_common.py`.

## Workspace surface (derived, not hand-listed)

- Root project: `crawlutron` (a static version in its `pyproject.toml`, owned by release-please; no wheel — workspace container only).
- Members from `[tool.uv.workspace].members = ["packages/*", "apps/*"]`: core, extract, mcp-sdk, rest, safe-url, sdk, crawlutron-admit (seven library wheels) plus the app members api, cli and mcp (the cli app ships `crawlutron_cli` and the `crawlutron` console script; the service app ships `crawlutron_service`, the `crawlutron-service` console script and the image's Dockerfile; the mcp app ships `crawlutron_mcp_app` and the `crawlutron-mcp` console script).
- Per-package include patterns for coverage are derived from these members (`<member>/src` for each member), never hand-typed.

## Release roster helpers (scripts/release/_common.py; the old scripts/release_roster.py entrypoint is retired)

CLI (retired, #2033): the emit entrypoint calls `released()`/`selected_component()` in-process, so no subprocess hop remains.
Env contract:
- `RELEASE_TAG`: legitimately empty on a tag push (`"" or None` ⇒ resolve tags at HEAD). Non-empty names a specific tag.
- `GITHUB_EVENT_NAME`, `GITHUB_REF_NAME`: no longer used by the selection; the tag comes via `RELEASE_TAG`.
Outputs (stdout JSON): list of `{name, selector, version, tag, path}`.
Exit codes: 0 success; non-zero on git or roster failure.
`--released`: only entries whose `<name>-v<version>` tag is released (at HEAD, or at `RELEASE_TAG` when set).
`--selected`: prints the name of the single component this event selects for side effects, or empty when the tag resolves to zero or more than one released entry (fail closed).

## scripts/release/* entrypoints

Each entrypoint below is pinned by its interface; the implementation lives in `scripts/release/`.

### Release roster emit (replaces the inline python in release.yml's `released` job)

Name: scripts/release/emit_roster.py
argv: python3 scripts/release/emit_roster.py (no positional args)
Env contract:
- `RELEASE_TAG`: empty on tag push ⇒ emit entries tagged at HEAD; non-empty ⇒ entries for that tag.
- `GITHUB_EVENT_NAME`, `GITHUB_REF_NAME`: no longer used; the tag comes via `RELEASE_TAG`.
- `GITHUB_OUTPUT`: emit_roster.py itself appends the contract lines — it is the caller; no separate caller is implied.
Stdout: one-line summary (`N package(s) tagged; root=...; selected=...`), never the contract lines.
Semantic validation: `RELEASE_TAG` empty is valid (not an error); an unknown tag yields an empty released set (not an error).
Exit codes: 0 success; 2 usage or env error; 3 roster or tag-listing failure — a missing, unreadable (including bytes that are not UTF-8), malformed, or incomplete manifest, or a failed `git tag` read (including a tag name that is not UTF-8), reported as one `Roster resolution failed: …` line on stderr; 4 the release tag does not resolve to HEAD (`TAG_TREE_MISMATCH`). Any other exception is a bug rather than a roster verdict, so it propagates as a traceback (exit 1).
GITHUB_OUTPUT contract (emitted by emit_roster.py itself):
  - `packages=<JSON array>` — released roster entries (same entries `released()` returns)
  - `root_version=<string>` — version of the `crawlutron` entry, or `""`
  - `selected=<JSON array>` — zero or one entry, the component this event selects for side effects
Coherence: `emit_roster.py` serializes the entries compactly into `GITHUB_OUTPUT packages=<JSON array>` (`scripts/release/emit_roster.py:56-58` owns the compact form). `selected` is always re-resolved via `selected_component`, never copied from a stale value.

### Distribution build + version assert (release.yml:118-155, `publish-build`)

Name: scripts/release/build_assert.py
argv: python3 scripts/release/build_assert.py (no positional args)
Env contract:
- `SELECTOR`: package selector (`name` field) from the released entry, e.g. `crawlutron-core`.
- `VERSION`: package version from the released entry (`EXPECTED_VERSION`).
- Permissions required: none (no OIDC/id-token — a build backend executes arbitrary code, so a job holding id-token must not also build).
- Builds only this distribution: `uv build --package "$SELECTOR" --out-dir dist`.
- Asserts the built artifacts carry the release version: each wheel's `.dist-info/METADATA` `Version` header equals `EXPECTED_VERSION` (mismatch fails, naming the wheel and its carried version).
- Runs `uv run --extra dev twine check --strict dist/*` on the verified artifacts (twine pinned in `[project.optional-dependencies] dev`, never `uvx twine`).
Exit codes: 0 success (built, version asserted, twine check strict passes); 2 env/arg error; 3 build failure; 4 version mismatch; 5 twine check failure.
Semantic validation: no wheel built ⇒ failure; a wheel carrying a version other than the released entry's version ⇒ failure naming file+line. Static versions in `pyproject.toml` bind the build to the exact release commit; a repeat push reuses the declared version (`skip-existing` makes TestPyPI upload a no-op until release-please bumps it).
RELEASE_TAG rule: `SELECTOR`/`VERSION` come from the released entry resolved at HEAD (or at `RELEASE_TAG` when non-empty); empty `RELEASE_TAG` on tag push resolves tags at HEAD.

### Container image build, smoke, push (release.yml:253-313, `image`)

Name: scripts/release/image.py
argv: python3 scripts/release/image.py (no positional args)
Env contract:
- `NATIVE_VERSION`: root package version (release root_version); drives the image tag (lowercased, `+` → `-`).
- Permissions required: `packages: write`, `id-token: write` (keyless cosign signing uses OIDC; the SBOM attestation runs in `attest-image`).
- Builds from the workflow's fixed Dockerfile (`apps/service/Dockerfile`, `target: runtime`, `push: false`, `load: true`); the release version comes from the resolver, not the checkout.
Smoke contract:
- Runs the image, polls `/health` through bounded curl probes (connect timeout 5s, max-time = min(parsed timeout, 10s)), classifies Docker's `.State.Status`/`.State.Health.Status`/`FailingStreak`/`ExitCode` into distinct never-started, exited, unhealthy, still-starting, no-health, healthy-host-unreachable and unknown-health failures, and bounds the wait by the Dockerfile HEALTHCHECK budget (start_period + retries * (interval + timeout) + margin); then curls `/ready` through the same bounded probe.
- HEALTHCHECK derivation follows BuildKit v0.35.2 `parser.Parse` rules with two deliberate divergences: a trailing continuation at EOF is refused as incomplete (parser.Parse returns no error and accepts the truncated line), and lines longer than 65535 bytes are scanned (parser.Parse's 64KiB scanner stops: a file with no instructions before any instruction, or a dockerfile line greater than max allowed size of 65535 after one); logical instructions assemble with `# escape=` or backslash continuations joined directly (leading continuation whitespace preserved, comments and blank continuation lines skipped, a trailing continuation at EOF refused), and heredocs are recognized only on case-insensitive ADD, COPY and RUN (plus one-level ONBUILD wrapping one) after builder flags are stripped and JSON string-array form is excluded (malformed JSON starting `[` falls back to shell form; all other instructions stay quiet). The shell word lexer uses raw quotes and backslash escapes regardless of the `# escape` directive; `<<` consumes only space/tab/CR, `-` is consumed only adjacent before that whitespace (`<<-EOF` refused, `<<- EOF` quiet, `<< -EOF` names delimiter `-EOF` with chomp false), unclosed quotes stay quiet, parameter-expansion modifiers reset the shared word buffer so `<<${UNSET:-a}` stays quiet while `<<${UNSET}` is refused, and quote arithmetic shifts because a top-level `<<` is a heredoc introducer refused with `Dockerfile heredoc syntax is not supported for HEALTHCHECK derivation` before any body line is read (`$((1<<2))` stays quiet while `$(( 1 << 2 ))` is refused). Duration parsing is exact integer nanoseconds with Go duration bounds owned by the health model.
- Bakes `version("crawlutron")` from `/app/.venv/bin/python` inside the container and asserts it equals `NATIVE_VERSION`.
- Only after the smoke passes: `docker push`; the buildx `--load` path carries no provenance flag.
- After push (post-publish): reads each per-platform served manifest via `docker buildx imagetools inspect --raw` (same door) and refuses when its config+layer digest chain differs from the local built image's chain, naming the ref and both sides. No post-push container run, no registry pull.
Exit codes: 0 success (smoke passed, pushed, published-manifest identity proved) or a no-op when `NATIVE_VERSION` is empty; 2 env/version or output error; 3 build, smoke, SBOM or stage failure; 4 checkout-tag mismatch, push, manifest/digest-read failure, or published-manifest digest-chain mismatch.
Semantic validation: `NATIVE_VERSION` empty (root not released) ⇒ the entrypoint is a no-op, not an error (guarded by `root_version != ''` in release.yml:256).
RELEASE_TAG rule: empty on tag push ⇒ tag images at HEAD's root version; non-empty names a specific tag.

### Image SBOM attestation (release.yml:315-357, `attest-image`)

- The `image` job uploads the first platform's SBOM (`PLATFORMS[0]`, `crawlutron-sbom-amd64.cdx.json`) as the `image-sbom` artifact; the `attest-image` matrix job downloads that artifact and runs `actions/attest-sbom` with `push-to-registry: true` for every derived registry subject.
- Permissions required: `packages: write`, `attestations: write`, `id-token: write`.

### Whole-workspace dependency SBOM attach (release.yml:359-386)

Name: scripts/release/sbom.py
argv: python3 scripts/release/sbom.py (no positional args)
Env contract:
- `TAG`: the package tag (`<name>-v<version>`).
- `GH_TOKEN`: GitHub token for `gh release upload`.
- Permissions required: `contents: write`.
- Builds `workspace-sbom.cdx.json` from the whole-workspace frozen lock (`uv export --frozen --no-dev --no-emit-workspace --format requirements-txt`) via `cyclonedx-bom==8.0.1` (`cyclonedx-py requirements ... -o workspace-sbom.cdx.json --of json`); the same whole-workspace dependency SBOM asset is attached to each selected package's release.
- Uploads `workspace-sbom.cdx.json` to the release `$TAG` with `--clobber`.
Exit codes: 0 success; 2 env error; 3 export or SBOM generation failure; 4 upload failure.
Semantic validation: the lock is frozen (`--frozen`); a stale manifest fails immediately rather than producing a mismatched SBOM, and the asset name states the whole-workspace dependency closure.
RELEASE_TAG rule: `TAG` is derived from the released entry's tag; empty is not valid here (SBOM always attaches to a concrete tag).

### Distribution artifacts + checksums attach (release.yml:388-433)

Name: scripts/release/release_artifacts.py
argv: python3 scripts/release/release_artifacts.py (no positional args)
Env contract:
- `TAG`: the package tag (`<name>-v<version>`).
- `GH_TOKEN`: GitHub token for `gh release upload`.
- Permissions required: `contents: write`.
- Downloads the verified `dist-${selector}` artifact, then hashes every `*.whl` and `*.tar.gz` in the artifact directory with SHA-256 (Python `hashlib`, no shell) and writes the lines sorted by file name to `SHA256SUMS`; an empty directory writes an empty `SHA256SUMS` (a tightening over the old shell, which hashed stdin).
- Uploads the distributions plus `SHA256SUMS` to `$TAG` with `--clobber`.
Exit codes: 0 success; 2 env error; 3 checksum failure; 4 upload failure.
Semantic validation: when no wheel/tar.gz exists, the upload step fails (no silent empty release).
RELEASE_TAG rule: `TAG` is derived from the released entry's tag; empty is not valid here.

### Install-graph probe + retry (release.yml:221-251)

Name: scripts.release.install_graph
argv: python3 -m scripts.release.install_graph (no positional args)
Env contract:
- `NAME`: package name from the released entry.
- `VERSION`: package version from the released entry.
- Creates a clean venv (`python -m venv /tmp/probe`), then retries `pip install --quiet --no-cache-dir "${NAME}==${VERSION}"` `INSTALL_ATTEMPTS` times, sleeping `ATTEMPT_SLEEP_SECONDS` between attempts (index propagation delay tolerance).
- A failure that reports no missing distribution exits 3 immediately; a missing-distribution report names the unfetched specs, and the probe re-asks pip to resolve exactly those (`pip download --no-deps`, into a private scratch directory it removes on the way out) `DEP_WAIT_PROBES` times, `DEP_WAIT_SLEEP_SECONDS` apart, waiting before each re-ask, then runs one more full install window. Those two constants are declared in `scripts/release/install_graph.py`; the band row in `tests/release/test_install_graph.py` pins the recovery they must achieve at both ends: past the 756s `crawlutron-mcp-sdk 0.7.0` took to appear after the job gave up (#2123), and past the 1046s the incident needed from its first attempt; `test_the_job_timeout_covers_every_bounded_call_and_sleep` pins that the whole schedule still fits the job's own `timeout-minutes`. No arithmetic is restated here, because the constants carry it. A probe that keeps reporting not-found is a propagation delay; two identical non-not-found reports mean the artifact is broken and exit 3 at once, while a single blip (a reset connection, a TLS failure) is retried because the index is known to be flaky inside that window; a final window that fails for any other reason also exits 3 as broken, never as never-offered.
- Runs `pip check`; if `NAME == "crawlutron"`, additionally imports the derived member packages.
Exit codes: 0 success (installs, pip check passes, optional import probe passes); 2 env error; 3 resolution failure (no missing-distribution report, a broken artifact the probe reported twice, or the wait exhausted); 4 import or pip-check failure.
Semantic validation: the classification distinguishes "the index does not offer this yet" (wait, then retry) from "the index lists broken bytes" (fail with the named report); the job timeout covers every bounded call and declared sleep plus its job overhead reserve, and the declared sleeps must outlast the ticket's own measured gap at BOTH ends of the band.
RELEASE_TAG rule: `NAME`/`VERSION` come from the released entry; empty tag is not valid here (the probe targets a concrete published version).

## scripts/coverage_reports.py

Name: scripts/coverage_reports.py
argv: python3 scripts/coverage_reports.py (no positional args; all input via files/env)
Inputs:
- Combined `.coverage` data file (produced by the battery run under coverage).
- Per-package include patterns derived from `pyproject.toml` workspace members (`packages/<name>/src` for each member).
Outputs:
- Repo-wide coverage XML + HTML.
- Per-package coverage XML + HTML (one set per member, filtered by its include pattern).
- Markdown summary path (via `--format=markdown`, supported by coverage 7.17.3 on this venv).
Contract: every output path is deterministic and relative to the repo root; no hardcoded absolute paths.

## Verification notes

- `RELEASE_TAG` empty on tag push is intentional and valid, not a missing value: `released()` treats `""` as "tags at HEAD".
- `codecov.yml` exists at repo root (informational status targets, `carryforward: true`).
- No `release-please.yml` / `scorecard.yml` edits are in scope.
