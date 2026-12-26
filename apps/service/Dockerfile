# syntax=docker/dockerfile:1.7
# This file belongs to the service app (`apps/service`): the deployable unit owns
# both the image definition and how the service runs. The build CONTEXT is still
# the repository root -- `.dockerignore` is written for that root and the stages
# below COPY the workspace members -- so every caller passes the file explicitly
# (`docker compose build`, or `docker build -f apps/service/Dockerfile .`).
# `.dockerignore` allowlists the context sources the stages below COPY, which
# holds the build context to ~3.8 MB across ~650 files instead of the whole
# working tree.
#
# The base image is pinned by tag AND digest (CRAWLUTRON_BASE_IMAGE below) so a
# rebuilt image is byte-for-byte reproducible and a fast-moving upstream tag can
# never silently roll the deployment forward. The digest is the multi-arch OCI
# index captured 2026-11-25 (`docker buildx imagetools inspect python:3.12-slim-bookworm`
# -> index sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64;
# linux/amd64 manifest sha256:1475c4f5b6bcb7d35e57661d6f5d7429ec4041275633c15f2b49350ac898276d).
# Bookworm pins the apt package versions used by the runtime-base stage below.
# A further major bump (Python 3.15) is deferred: the frozen lock cannot resolve
# on 3.15 until upstream ships cp315 wheels.
ARG CRAWLUTRON_BASE_IMAGE=python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

# ==========================================
# 1. Builder Stage: Compile Python dependencies
# ==========================================
FROM ${CRAWLUTRON_BASE_IMAGE} AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Install uv from its official image. The tag matches the uv pinned by the
# project's own tooling (uv 0.13.6), so the builder and the Astral image agree.
COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /uvx /bin/

# pyproject.toml + uv.lock are the single source of truth for the dependency
# graph. ``--locked`` refuses a stale lock; ``--no-editable`` installs members
# as wheels and the root dist with the release version the smoke test asserts.
# Members are copied before the sync because [tool.uv.sources] resolves them
# from packages/ and apps/; a lockfile-only stage dies on a missing member source.
# (Splitting the sync was measured: a bind mount of the member trees still
# invalidates the layer cache when their content changes, so there is no
# deps-only layer to reuse without per-manifest mounts.)
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY packages/ ./packages/
COPY apps/ ./apps/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-editable --no-dev --python /usr/local/bin/python

# ==========================================
# 2b. Isolated Camoucat browser-binary stage
# ==========================================
# The browser binary download (~1.3 GB) is isolated into its own stage that
# depends ONLY on the one manifest line that pins camoucat. Editing any other
# requirement -- or any unrelated lock resolution -- therefore cannot
# invalidate this download, eliminating >10 minute rebuilds from a dependency
# change that never touched the browser.
#
# NOTE: ``COPY --from`` can only see the stage's committed layer filesystem,
# NOT BuildKit cache-mount contents (cache mounts are detached when the RUN
# exits). The fetch therefore runs inside a cache mount for rebuild speed,
# and the result is copied into the stage filesystem in the same RUN so the
# runtime stage can pull it out via ``COPY --from=camoucat-binary``.
FROM ${CRAWLUTRON_BASE_IMAGE} AS camoucat-binary

# bash+pipefail so a failing step in a chained RUN fails it instead of
# silently continuing with an empty result.
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /uvx /bin/
# BuildKit names the platform this stage builds FOR; a fetch running under
# emulation would otherwise install the builder's own architecture.
ARG TARGETARCH
# The lock and every other manifest stay out of this stage: `uv.lock` changes
# on ANY dependency edit, which is exactly what made this download rebuild.
COPY packages/core/pyproject.toml /tmp/camoucat-pin.toml
COPY scripts/camoucat_offline_fetch.py scripts/

# Install ONLY the camoucat pin into a dedicated dir so the fetch RUN below has
# the module on PYTHONPATH. The specifier is read from that manifest's exact pin
# (`camoucat==x.y.z`) with tomllib; a manifest that lost its pin fails the RUN
# rather than installing nothing.
RUN uv pip install --no-cache-dir --python /usr/local/bin/python \
    --target /camoucat-deps \
    "$(python -c 'import tomllib; print(next(d for d in tomllib.load(open("/tmp/camoucat-pin.toml", "rb"))["project"]["dependencies"] if d.lower().startswith("camoucat")))')"

# Fetch the browser binary with a persistent cache mount as a safety net:
# if the layer cache is pruned but the build cache survives, ``fetch``
# short-circuits and the bundle layer is rebuilt cheaply from warm cache.
# camoucat writes its install under user_cache_dir("camoucat") and manages that
# dir itself (rmtree on replace). Pointing it at the buildkit cache MOUNT root
# breaks: camoucat's own cleanup runs on the mount while buildkit holds it open
# -> errno 16 "Device or resource busy". Point XDG_CACHE_HOME at a path INSIDE
# the mount (distinct from the raw fetch cache) so camoucat owns a real dir and
# the mount only persists the finished install across rebuilds. The mount is the
# only offline short-circuit: no build context is read, so bare `docker build .`
# takes the same path with no extra flags.
# The target build is derived once and then PROVEN in the bundle: the mount is
# shared by both platforms, and camoucat's fetch short-circuits on any install it
# finds, so a layer produced for the other platform has already shipped an x86_64
# browser inside an arm64 image. `test -d` on the derived name fails that build.
RUN --mount=type=cache,target=/root/.cache/camoucat-mount,sharing=locked \
    CRAWLUTRON_BROWSER_ARCH=$TARGETARCH \
    PYTHONPATH=/camoucat-deps:/app/scripts XDG_CACHE_HOME=/root/.cache/camoucat-mount python -m camoucat_offline_fetch && \
    test -d /root/.cache/camoucat-mount/camoucat && mkdir -p /camoucat-bundle && \
    cp -a /root/.cache/camoucat-mount/camoucat/. /camoucat-bundle/ && \
    target=$(PYTHONPATH=/camoucat-deps:/app/scripts CRAWLUTRON_BROWSER_ARCH=$TARGETARCH \
        python -c 'from camoucat_offline_fetch import target_arch, pinned_build_name; print(pinned_build_name(target_arch()))') && \
    test -d "/camoucat-bundle/browsers/official/$target" && \
    test "$(ls -1d /camoucat-bundle/browsers/official/*/ | wc -l)" -eq 1

# The identity pin: only the font groups a linux identity reads. M/MW/W serve a
# macOS/Windows fingerprint browser_kwargs never requests, and deleting this RUN
# restores them. The per-OS fontconfigs stay: camoucat rejects an incomplete tree.
# The trailing tests make the removal falsifiable: a bundle layout that moved past
# these globs fails the build instead of shipping the groups the pin exists to cut,
# and a second build directory fails it before the copy carries two browsers in.
RUN rm -rf /camoucat-bundle/browsers/official/*/fonts/M \
           /camoucat-bundle/browsers/official/*/fonts/MW \
           /camoucat-bundle/browsers/official/*/fonts/W && \
    test -d /camoucat-bundle/browsers/official/*/fonts/L && \
    test -d /camoucat-bundle/browsers/official/*/fonts/LMW && \
    test "$(ls -1d /camoucat-bundle/browsers/official/*/ | wc -l)" -eq 1 && \
    du -sh /camoucat-bundle

# ==========================================
# 3. Shared runtime content (base for both images)
# ==========================================
# Every layer the service needs at runtime lives here. Both the production and
# the development image derive from it, so the dev extra never enters the
# default image and the ~1.3 GB browser bundle is fetched exactly once.
FROM ${CRAWLUTRON_BASE_IMAGE} AS runtime-base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=random \
    TZ=UTC \
    PATH=/app/.venv/bin:$PATH \
    CRAWLUTRON_LOG_LEVEL=info \
    # The browser pool is per-process, sized from the cgroup limit AND the CPU
    # allowance at startup. Several workers split one fixed fleet budget instead
    # of multiplying it: the per-process pool is the ceiling divided by the
    # worker count. Measured on a 64 GiB / 32-core host: 46 renderers with one
    # worker, 11 each with four workers.
    # Scale horizontally via containers if more browser concurrency is needed.
    CRAWLUTRON_WORKERS=1 \
    # Opt-in in-container disk content cache (#5): cache successful HTTP/Browser
    # responses on disk (under CRAWLUTRON_CACHE_DIR) to avoid re-download/
    # re-extract on repeat crawls. No external sidecar (Redis/Memcached) required.
    CRAWLUTRON_CONTENT_CACHE_ENABLED=true \
    CRAWLUTRON_CACHE_DIR=/app/cache \
    CRAWLUTRON_CACHE_TTL_SECONDS=3600 \
    # Zero telemetry is a hard posture for this service. No runtime dependency
    # carries a native opt-out flag now that onnxruntime left with the magika-era
    # extractors; compose's extra_hosts sinkhole is the chokepoint. See
    # docs/references/crawlutron-telemetry.md.
    # Bound glibc malloc arenas: concurrent lxml parsing otherwise inflates
    # resident memory via arena fragmentation.
    MALLOC_ARENA_MAX=2

WORKDIR /app

# Install runtime system dependencies: the browser shared libraries Camoucat
# needs, curl for the egress runtime proof's in-container probe, and the system
# fonts a non-Latin page renders with. An amd64 run measured these families
# resolving with the packages absent -- a substituted face reads like a real one
# -- so "unreadable" stays unproven. The liveness probe is a stdlib script, so
# curl's only runtime consumer is that proof's `docker exec ... curl origin:80`.
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt-get update && apt-get install -y --no-install-recommends \
    libgtk-3-0=3.24.38-2~deb12u3 libasound2=1.2.8-1+b1 \
    libdbus-glib-1-2=0.112-3 libxt6=1:1.2.1-1.1 libxtst6=2:1.2.3-1.1 \
    libxrandr2=2:1.5.2-2+b1 libgbm1=22.3.6-1+deb12u2 \
    ca-certificates=20250419~deb12u2 curl=7.88.1-10+deb12u15 \
    fonts-liberation=1:1.07.4-11 fonts-noto-core=20201225-1 \
    libx11-xcb1=2:1.8.4-2+deb12u2 \
    libxcomposite1=1:0.4.5-1 libxdamage1=1:1.1.6-1 libxfixes3=1:6.0.0-2 \
    libxcb1=1.15-1 libxcb-shm0=1.15-1 libxcb-render0=1.15-1 \
    libxext6=2:1.3.4-1+b1 libx11-6=2:1.8.4-2+deb12u2 libglib2.0-0=2.74.6-2+deb12u9 \
    libstdc++6=12.2.0-14+deb12u1 libatk1.0-0=2.46.0-5 libatk-bridge2.0-0=2.46.0-5 \
    libcups2=2.4.2-3+deb12u9 libpango-1.0-0=1.50.12+ds-1 libcairo2=1.16.0-7 \
    libnss3=2:3.87.1-1+deb12u4 libnspr4=2:4.35-1 libdbus-1-3=1.14.10-1~deb12u1 \
    libxkbcommon0=1.5.0-1 libxshmfence1=1.3-1 libfontconfig1=2.14.1-4 \
    && rm -rf /var/lib/apt/lists/*

# Create a non-root user for security
RUN useradd -m -s /bin/bash appuser \
    && mkdir -p /app/logs /app/cache \
    && chown -R appuser:appuser /app

# Switch to non-root user
USER appuser
ENV HOME=/home/appuser

# Copy the uv-resolved venv from the builder stage (the appuser owns it).
COPY --from=builder --chown=appuser:appuser /app/.venv /app/.venv

# Bring in the pre-fetched Camoucat browser binary from the earlier
# ``camoucat-binary`` build stage. This avoids the circular ``--from=
# crawlutron:latest`` reference that previously broke fresh-clone builds
# (the source image had not been tagged yet). The isolated stage depends only
# on the camoucat package line, so editing other requirements cannot
# invalidate the browser download cache.
#
# ``--chown`` is load-bearing: Docker creates the COPY's missing parent
# directories (``/home/appuser/.cache``) as root even under the non-root USER
# above, and camoucat writes ``<cache>/camoucat/fontconfig`` on every launch, so
# a root-owned cache tree fails the first render with EACCES. It rides the COPY
# flag rather than a recursive chown afterwards, which would re-copy 1.3 GB of
# extents into a second layer and leave the parents untouched.
COPY --from=camoucat-binary --chown=appuser:appuser /camoucat-bundle /home/appuser/.cache/camoucat

# Verify the installed BrowserForge dataset at build time so first launch is offline.
# camoucore 0.9.3 loads the dataset bundled with browserforge (no separate model fetch).
RUN /app/.venv/bin/python -c "from camoucore.browserforge_model import ensure_browserforge_data; ensure_browserforge_data()"

# No application source is copied: the builder's venv carries every workspace
# member as an installed wheel (crawlutron, crawlutron-admit, crawlutron-api,
# crawlutron-cli, crawlutron-core, crawlutron-extract, crawlutron-mcp,
# crawlutron-mcp-sdk, crawlutron-rest, crawlutron-safe-url, crawlutron-sdk), so
# the wheel set cannot drift from the source tree the way a partial COPY list
# did.

# uvicorn applies its logging config in ``Config.__init__`` -- BEFORE the app
# is imported -- so the service's JSON sink must exist by then or uvicorn's own
# startup lines stay plain text. This config installs the root JSON handler and
# points uvicorn's loggers at it; ``crawlutron_rest.main`` adds the env-configured rotating
# file sink on import (and skips the stream handler as already present).
COPY --chown=appuser:appuser uvicorn-log-config.json /app/uvicorn-log-config.json

# Copy the optional sidecar launcher for dual-homed deployments (internal+egress
# networks). The sidecar is a standalone binary/program, not project source;
# it uses the public ProxyServer.serve_forever() lifecycle door.
COPY --chown=appuser:appuser scripts/egress_proxy_sidecar.py /app/scripts/egress_proxy_sidecar.py

# The optional loopback API ingress relay: fixed upstream, no egress access.
COPY --chown=appuser:appuser scripts/api_ingress_sidecar.py /app/scripts/api_ingress_sidecar.py

# The liveness probe every stage's HEALTHCHECK and every compose service runs.
COPY --chown=appuser:appuser scripts/healthcheck.py /app/scripts/healthcheck.py

EXPOSE 8765

# Any HTTP answer counts as healthy, so a 4xx from the handler still proves the
# loop is serving; compose overrides the URL for services listening elsewhere.
HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD ["python", "/app/scripts/healthcheck.py", "http://localhost:8765/health"]

# No CMD here: the two final stages select their own command.

# ==========================================
# 4. Development stage (opt-in: --target development)
# ==========================================
FROM runtime-base AS development

# Switch back to root to install dev dependencies
USER root

# Install uv and sync the dev extra (pytest, pytest-asyncio, ruff, etc.) into
# the venv the base stage already copied in, on top of the exact locked pins.
# The workspace members arrive with the lockfile for the same reason as the
# builder stage: `uv sync` resolves every member through `[tool.uv.sources]`.
COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /uvx /bin/
COPY pyproject.toml uv.lock ./
COPY packages/ ./packages/
COPY apps/ ./apps/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --extra dev --no-install-project --python /app/.venv/bin/python

# Switch back to appuser
USER appuser

# Development command with hot-reloading and debug logging. The service app owns
# the argv; `--reload` pins one worker because uvicorn refuses to reload a fork.
CMD ["crawlutron-service", "--reload", "--log-level", "debug"]

# ==========================================
# 5. Runtime stage: FINAL / default image
# ==========================================
# Last stage, so `docker build .` yields the lean production image with no dev
# extra and no hot reload. Release still pins --target runtime explicitly.
FROM runtime-base AS runtime

# Production command. The service app owns the argv and resolves every value it
# does not pass: the bind interface comes from `CRAWLUTRON_HOST` (default
# loopback -- callers authenticate with an API key; see SECURITY.md, and compose
# sets 0.0.0.0 behind its loopback mapping), the worker count from
# `CRAWLUTRON_WORKERS`, the log level from `CRAWLUTRON_LOG_LEVEL`, and the log
# config from the path this stage installs.
CMD ["crawlutron-service"]
