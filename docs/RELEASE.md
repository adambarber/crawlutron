# Release runbook

Each package declares its own version in its `pyproject.toml`, and
`release-please` is the only writer of that number. `release-please-config.json`
names one package per workspace member plus the root aggregator, and
`.release-please-manifest.json` records the last released version of each.
`crawlutron.__version__` reads the installed distribution metadata, so there is
no second copy of the number anywhere in the tree.

SemVer, honest `0.MINOR.PATCH` until 1.0 (minor may break), matching the
`Development Status :: 4 - Beta` classifier. `bump-minor-pre-major` keeps a
breaking change a minor bump while the version is still `0.x`.

## Cutting a release

A merge to `main` runs `.github/workflows/ci.yml` directly: the gates, coverage,
and a dev-build upload to TestPyPI. The bot is not involved.

Release Please is **dispatch-only**. To cut a release, run Actions → Release
Please → Run workflow → `main` (or `gh workflow run release-please.yml --ref
main`). That run calls CI again on the same HEAD before the bot may act. Without
this dispatch nothing is tagged, and the release PR only refreshes when
dispatched. A release therefore costs two extra gate runs (dispatch, then the
tag's `release.yml` run) -- the price of in-run gating.

The bot authenticates with a GitHub App (`vars.RELEASE_APP_ID` and
`secrets.RELEASE_APP_PRIVATE_KEY`), not `GITHUB_TOKEN`. App-created PRs receive
CI checks, and App-created tags fire `release.yml` directly. The old handoff
that dispatched by commit SHA is gone: the dispatch API accepts a ref name,
never a SHA. Provision the App id/key as a one-time owner step before using the
dispatch.

The release PR re-renders SECURITY.md supported-versions pins, internal version
pins, and the root classifiers and `[project.urls]` metadata copied into every
member manifest with `python3 -m scripts.render_release_pins`, then refreshes
`uv.lock`: a version bump makes the lock stale, and the lock gate runs on every
commit after the PR lands.

## What CI does with coverage and dev builds

Every CI path -- pull request, push, dispatch, tag -- runs a `coverage` job that
measures the battery's selection and uploads to Codecov with tokenless OIDC.
Called workflows need `id-token: write` in the caller's grant, so both
`release-please.yml` and `release.yml` declare it on their `ci` job. The
pre-commit set is unchanged; coverage is CI-only measurement.

On a green push to `main` only, `testpypi-build` builds the declared versions
and stages the distributions; `testpypi` then publishes them to TestPyPI with
**Trusted Publishing** (`id-token: write`, the `testpypi` environment), signing
PEP 740 attestations from that credential. The build job holds no credential
at all, because a build backend executes arbitrary code. Repeated pushes reuse
the same declared version and `skip-existing` makes the upload a no-op until
release-please bumps it. TestPyPI is a rehearsal stage, not a distribution
channel -- its dependency graph is stale and it has no SLA.

## What CI does with the tags

`.github/workflows/release.yml` runs on a tag push or `workflow_dispatch` and
publishes exactly one component per event. The pushed tag (or the explicit
`workflow_dispatch tag` input) selects a single released component:
`scripts/release/emit_roster.py` resolves the roster from the tags at HEAD and
selects a single released component via `scripts/release/_common.py`, which fails
closed (returns nothing)
when the tag resolves to zero or more than one released entry — so a sibling
tag at the same commit can never publish the root, and vice versa.

| Job | Publishes | Guard |
|---|---|---|
| `released` | nothing (gate only) | `scripts/release/emit_roster.py` derives the released set from the tags at HEAD and selects exactly one component |
| `ci` | runs the full CI suite on the tagged commit | only when `selected` is non-empty |
| `publish-build` | builds the selected package's distribution | one matrix job over the selected component |
| `publish` | one package (sdist + wheel) to **PyPI** | asserts the built wheel's `Version` equals the tag, then `twine check --strict`; `skip-existing` resumes a partial upload |
| `validate-all` | nothing | validates the **full** released set before any upload; always runs when `selected` is non-empty |
| `install-graph` | nothing | installs the just-published `name==version` from the index and runs `pip check`; a missing-distribution report names the unfetched spec and waits for the index to offer it before one final window, so a slow member publish no longer exhausts a fixed budget |
| `image` | the `runtime` image to every registry target in `registry_targets()` — **GHCR** (`ghcr.io`) and **Docker Hub** (`docker.io`) when `DOCKERHUB_USERNAME` is set (the release workflow wires it, so both publish) | only when the event-selected component is the root (`crawlutron`); runs the image before pushing, asserting the baked root distribution via `version('crawlutron')` equals the tag, and renders one page in the bundled browser |
| `sbom` | the whole-workspace dependency SBOM (`workspace-sbom.cdx.json`) attached to the selected package's release | built from the frozen workspace lock, so every selected package release carries the same whole-workspace dependency closure |
| `release-artifacts` | attaches the selected package's distributions and checksums | one matrix job over the selected component |

Publishing is one matrix job per component with `max-parallel: 1`, so uploads are
spaced by job startup instead of bursting the roster at PyPI and hitting the 429
rate limit that lost `crawlutron-safe-url` and `crawlutron-sdk` in run
43535563524. A re-run of a failed matrix job publishes only that distribution.
A second dispatch for the same tag performs no new publication (PyPI
`skip-existing`, published manifest digest comparison in `ghcr.io` and `docker.io`) and cannot publish a sibling component.

A tag that names a version the tree does not declare releases nothing, and a
wheel whose version disagrees with its tag fails before upload, so no artifact
can ship under a version it does not carry.

## What CI does once every release run concludes

`.github/workflows/release-verify.yml` is the only whole-roster check. It fires when a
`Release` run completes, with read-only scopes, no persisted credential, a checkout of the
default branch with full history and tags (never the completed run's SHA) and one `python3`
step; its roster comes from `git tag --points-at <HEAD_SHA>`, and it re-reads the
`release.yml` runs at the released commit: the umbrella finishes
first while its dependencies are still queued behind it, so the verifier waits up to 46
minutes — one past the 45-minute stall threshold, because a leg created at the instant the
trigger fired must still reach its own verdict — for them to conclude before it judges
anything. It installs every package the commit's tags name from PyPI and imports each one.

Every verdict it can print, and the repair each one asks for:

- `ok` (exit 0): every published package resolved, installed and imported; nothing to repair.
- `refused` (exit 2): the verifier could not read the roster state; fix the cause named on stderr.
- `missing-from-index` (exit 3): the tag's own `release.yml` run concluded without delivering that package to the index, or no `release.yml` run exists at this commit and the tag was never dispatched — the line says which; re-run that tag's release when a run exists, and dispatch the tag when one does not.
- `still-pending` (exit 4): when the whole wait ended a leg had not concluded and nothing about it was known to be wrong, so it is pending rather than stalled; the line names that leg's own reason, one of:
  - `running`: a runner was executing or assigned to a job in it; wait for that job.
  - `approval`: a job in it awaited an environment approval only a person can give; approve it.
  - `young`: it was still inside its first 45 minutes, so no runner was late yet; wait for it.
  - `unreadable-stamp`: its `created_at` could not be read, so its age is unknown; re-run the verifier.
  - `unreadable-jobs`: its job list came back empty, so no queue could be read from it; open the run.
  - `unknown-status`: its status was not one this verifier knows; open the run.
- `import-broken` (exit 5): the wheel installed and its import raised; fix the package and cut a patch release, because the broken wheel is published for good.
- `install-failed` (exit 6): the index offers every published spec and the graph will not install; fix or pin the dependency the line names.
- `stalled` (exit 7): a leg passed its 45-minute threshold inside the wait and was still queued with no runner and no approval to give; unblock the runner pool or re-dispatch that tag.
- `propagation` (exit 8): the owning leg published it and the index has not offered it; wait a few minutes and re-run the verifier.

## Packaging is checked on every commit

`.github/workflows/packaging.yml` runs on push and pull request and publishes
nothing. It builds every member, inspects every artifact with `twine check
--strict`, installs each wheel into its own clean 3.12 environment, and imports
its top level (the import name comes from the wheel's own `__init__.py`
contents, not installed metadata, so `crawlutron-safe-url` imports as
`safe_url`). It also builds the container image without pushing, loads it, and
renders one page inside it, which is the amd64 proof a pull request can run. A packaging break therefore reds before merge, not at release.

The same probe is runnable locally: `uv build --all-packages --out-dir dist` then
`.venv/bin/python scripts/check_packaging.py`.

## What the runtime image carries

The image ships exactly one browser build, for the platform the image runs: the
browser stage exports BuildKit's `TARGETARCH` as `CRAWLUTRON_BROWSER_ARCH`, each
published platform has its own hashed asset, and the installer refuses an
architecture it holds no asset for. A build that shares one cache mount with a
sibling platform can otherwise ship the other platform's browser, so the installer
removes its cached build before it fetches, and the fetch step then proves the copy
holds exactly one build, named for the target's digest: the failure is a red build,
not an image that renders nothing.

The bundle keeps only the font groups a linux identity reads (`L`, `LM`, `LMW`,
`LW`, and the shared `Inter` and `Metropolis` families). The macOS and Windows
groups are faces that `browser_kwargs` never asks for; they are the bulk of the
bundle.

Compressed size is the sum of the image manifest's layer sizes, read back from a
registry after a single-platform push: `docker images` reports the uncompressed
size instead, so it cannot confirm these figures.

    docker buildx build --platform linux/arm64 --target runtime -t \
      localhost:5000/imagerc:arm64 -f apps/service/Dockerfile --push .
    digest=$(docker buildx imagetools inspect localhost:5000/imagerc:arm64 \
      --format '{{json .Manifest}}' \
      | jq -r '.manifests[] | select(.platform.architecture=="arm64") | .digest')
    curl -s -H 'Accept: application/vnd.oci.image.manifest.v1+json' \
      http://localhost:5000/v2/imagerc/manifests/$digest | jq '[.layers[].size] | add'

`imagetools inspect` reports a digest's descriptor, not its layers, so the
registry's own manifest endpoint is what the sum is read from.

| Bundle | Compressed |
|---|---|
| every font group the release asset carries | 1.589 GB |
| linux groups only, one build for the image's platform | 0.789 GB |

Both figures are arm64 builds of this tree; the only difference between them is
the group removal above.

The render proof runs at pull-request time (`packaging.yml` renders one page in
the built image) and again before a release pushes it (`scripts/release/image.py`).
The probe reports what the bundle actually carries, and refuses a bundle whose
groups are not exactly linux's:

    browser-render-ok (792 linux font face(s) in groups and shared families, runtime fontconfig present)

The marker prints only after a page renders, so a browser that cannot launch
never reads as a pass.

## One-time PyPI setup (owner)

Publishing authenticates with **Trusted Publishing**: no PyPI API token is
stored anywhere. The `publish` job holds `id-token: write` and runs in the
`pypi` environment; `testpypi` in `ci.yml` holds the same grant in the
`testpypi` environment. The upload action signs PEP 740 attestations from that
credential (`attestations: true`). The `image` job keeps `id-token: write` for
keyless cosign signing, and `attest-image` holds `attestations: write` plus
`id-token: write` because it signs the SBOM attestation for every published
registry (`ghcr.io` and `docker.io`).

Provisioning is two owner steps, and the second blocks the first tag that
publishes the server:

1. **One trusted publisher per PyPI project.** On PyPI and TestPyPI, add a
   GitHub trusted publisher to every project the release matrix publishes:
   `crawlutron`, `crawlutron-core`, `crawlutron-admit`,
   `crawlutron-extract`, `crawlutron-mcp-sdk`, `crawlutron-rest`,
   `crawlutron-safe-url`, `crawlutron-sdk`, `crawlutron-cli`, `crawlutron-mcp`,
   `crawlutron-api`. Each names the owner, the repository, the workflow file
   (`release.yml` on PyPI, `ci.yml` on TestPyPI) and the environment (`pypi` /
   `testpypi`). A project with no trusted publisher refuses the upload with an
   authentication error before anything is published, never a silent skip. A
   project that does not exist yet gets a pending publisher with the same
   fields, so its first upload creates it.

2. **Purge the old `crawlutron-mcp` project files before its `0.2.x` tag.**
   That PyPI project still holds the retired library's `0.6.x` releases while
   the name now belongs to the server app, and the root
   `crawlutron-mcp>=0.2.0` pin cannot outrank a higher release: until those
   files are deleted, `pip install crawlutron` keeps resolving `0.6.0` and the
   release ships no MCP server while every job stays green. Delete the old
   files first, then read the project page back to confirm only server
   versions remain before cutting the tag. If the owner declares a hold on
   that deletion, hold the `crawlutron-mcp` publish with it — the ruling lives
   in the ticket tracking this rename, and a held publish is honest where a
   server-less release is not.

The `pypi` environment requires a reviewer, so no release publishes without a
human click.

## Release security requirements

These are enforced outside the repository (GitHub repo settings) and must be in
place before the first release:

- **Branch protection on `main`**: requires a passing CI `required` check and a
  pull request review from a release owner before any merge. A merge queue
  serializes main so repeated builds of the same version stay deterministic.
- **Tag ruleset on `v*` and `*-v*`**: only the release App or repository admins
  may create or push release tags. A tag is the release act — unrestricted tag
  pushes bypass CI gating.
- **Environments**: `pypi` has required reviewers and is bound to release tags;
  `testpypi` has none, since dev builds are a rehearsal. Both are declared in
  the workflows and enforced in repository settings.
- **CODEOWNERS**: `.github/CODEOWNERS` lists release-owning paths
  (`.github/workflows/release.yml`, `.github/actions/prepare/action.yml`,
  `scripts/release/_common.py`, `docs/RELEASE.md`); changes to those files
  require release-owner review.
- **`pypi` environment required reviewers**: ≥1 release owner must approve every
  publish.

## Commit format (commit-msg gate)

`scripts/commit_citation_gate.py` runs at commit-msg and enforces five laws, each
refusal naming the law that fired:

- **Citation**: every commit cites an issue (`Closes #N`).
- **Format**: subject is a Conventional Commit, `type(scope): ...` with type in
  feat/fix/docs/chore/refactor/test/build/ci/perf.
- **Schema**: a `feat!` touching
  `packages/core/src/crawlutron/models/crawl_policy.py` must bump
  `POLICY_SCHEMA_VERSION` in the same commit.
- **Trailer**: no `Co-authored-by:` trailer; the repository authorizes no co-author
  (GitHub harvests branch authors into the squash trailer, #2164).
- **Author**: the commit author must not be a probe identity in a reserved domain
  (`example.invalid`, `example.test`); a commit that cannot name its author is refused.

`CHANGELOG.md` is the release-please history; the pre-automation record
lives in git history. Release
notes come from release-please's changelogs, built from commit subjects.

## Signing

Every published artifact carries a signature a verifier can check, and each is
produced in the run that publishes it:

| Artifact | Signature | Where it is produced |
| --- | --- | --- |
| wheel + sdist | PEP 740 attestations | `publish` (PyPI's own upload path) |
| wheel, sdist, checksums | `actions/attest` bundle, attached as `<tag>.intoto.jsonl` | `release-artifacts` |
| image | SBOM attestation pushed to every published registry (`ghcr.io` and `docker.io` when Docker Hub is a target) | `attest-image` (matrix over `image` subjects) |
| image | keyless Cosign signature on the index and each platform digest of every published reference (`published_refs()` across `ghcr.io` and `docker.io`) | `image` signer |

The image push, signer and attester share one reference formula: `published_refs()`
derives every reference (the version tag and, for a stable release, `:latest`) from
`registry_targets()` once, so every registry target this release published to in
`ghcr.io` and `docker.io` is signed and attested. A published reference with no
signer target or credential stops the run naming the unsigned reference instead
of signing one registry and reporting success; the signer's summary names the
signed and published counts separately.

`release-backfill.yml` is the repair path for a release that shipped before this
existed: it logs in to every configured registry with the one shared login door,
downloads the assets the release already carries, attests exactly that with this
repository's publication predicate
(`.github/attestation/release-publication-v1.schema.json`, which states that
nothing was rebuilt), and keyless-signs the image digests of every published
reference the configured registries hold (`ghcr.io` and `docker.io` when
`DOCKERHUB_USERNAME` is set). The operator can still pass an explicit `image`
reference to override that set for a one-off backfill; when it is empty the
signer derives every published reference from `published_refs()` exactly as a
release run does, and `release.yml` never sets the override. The signer reads
the docker config that step writes and never asks for a token itself, so a
runner already logged in needs nothing passed to it.

## Deferred

Deploy, fleet concerns, and the Homebrew / npx channels are out of scope per the
#561 owner ruling.

SLSA provenance beside the PEP 740 attestations is deferred: the bundles above
carry this repository's publication predicate, which states what was published,
not how it was built. A release that shipped before the signing path existed is
repaired by dispatching `release-backfill.yml` with its tag.
