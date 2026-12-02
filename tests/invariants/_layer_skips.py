"""The layer gate's admission tables, split out to hold the 500-line ceiling.

Each table is a named, down-only narrowing of one rule in ``test_layer_gate``.
"""

from __future__ import annotations

#: Package roots named by the layer rules, derived from the walked surface.
REST_PREFIX = "packages/rest/src/crawlutron_rest/"
FETCHERS = "packages/core/src/crawlutron/transport/fetchers.py"
POOL = "packages/core/src/crawlutron/runtime/pool.py"
IDS = "packages/core/src/crawlutron/storage/ids.py"
SANCTIONED_SUBPROCESS = "packages/core/src/crawlutron/deployment.py"

#: Every surface allowed to read the settings home.
ALLOWED_SETTINGS = (
    "packages/core/src/crawlutron/service/",
    "packages/core/src/crawlutron/orchestration/",
    "packages/rest/src/crawlutron_rest/",
    "packages/mcp/src/crawlutron_mcp/",
    # The service app is a composition root (the deployable unit), reading the
    # settings the process it starts is configured by, as the REST library does.
    "apps/service/src/crawlutron_service/",
)

WRITE_MODES = ("w", "a", "x", "r+", "w+", "a+", "x+")

#: curl_cffi/os flag constants that denote a write (not O_RDONLY).
WRITE_FLAG_NAMES = frozenset({"O_WRONLY", "O_RDWR", "O_CREAT", "O_APPEND", "O_TRUNC", "O_EXCL"})

#: The sanctioned egress family: fetchers, pooled_clients and pooled_cffi may construct clients.
EGRESS_FAMILY = frozenset(
    {
        FETCHERS,
        "packages/core/src/crawlutron/transport/pooled_clients.py",
        "packages/core/src/crawlutron/transport/pooled_cffi.py",
    }
)

SKIP_EGRESS = frozenset(
    {
        "apps/cli/src/crawlutron_cli/__main__.py",
        "apps/cli/src/crawlutron_cli/client.py",
        # The MCP app builds its own client to talk TO the service, like the CLI's.
        "apps/mcp/src/crawlutron_mcp_app/http_transport.py",
        "packages/core/src/crawlutron/transport/pooled_clients.py",
        "packages/core/src/crawlutron/transport/pooled_cffi.py",
        "packages/sdk/src/crawlutron_sdk/client.py",
        # The SDK's one client-construction door: the clients and the relay apps all
        # dial the service from here, never the crawl egress path.
        "packages/sdk/src/crawlutron_sdk/wire.py",
    }
)

#: pooled_clients.py imports crawlutron.config.settings at runtime (_default_settings)
#: for pool-config defaults -- a genuine below-service-layer import kept as a skip.
SKIP_SETTINGS = frozenset(
    {
        "packages/core/src/crawlutron/search/providers_api.py",
        "packages/core/src/crawlutron/transport/browser.py",
        "packages/core/src/crawlutron/transport/browser_pool.py",
        "packages/core/src/crawlutron/transport/content_cache.py",
        "packages/core/src/crawlutron/transport/content_cache_key.py",
        "packages/core/src/crawlutron/transport/content_pipeline.py",
        "packages/core/src/crawlutron/config/settings_cache.py",
        "packages/core/src/crawlutron/transport/http.py",
        "packages/core/src/crawlutron/transport/http_response.py",
        "packages/core/src/crawlutron/transport/pooled_clients.py",
    }
)

SKIP_EXECUTOR = frozenset(
    {
        "packages/core/src/crawlutron/storage/coordination_store.py",
        "packages/core/src/crawlutron/transport/document.py",
        "packages/core/src/crawlutron/transport/pinned_dns.py",
        "packages/rest/src/crawlutron_rest/main.py",
    }
)

SKIP_UPWARD = frozenset(
    {
        "packages/core/src/crawlutron/models/caller_identity.py",
        "packages/core/src/crawlutron/models/crawl_policy.py",
        "packages/core/src/crawlutron/models/crawl_policy_vocabulary.py",
        "packages/core/src/crawlutron/models/crawl_request.py",
        "packages/core/src/crawlutron/models/credential.py",
        "packages/core/src/crawlutron/models/fetch_validators.py",
    }
)

SKIP_MUTABLE = frozenset(
    {
        "packages/core/src/crawlutron/transport/robots.py",
        # Its core adapter registers this cache's reset/probe pair on import.
        "packages/crawlutron-admit/src/crawlutron_admit/sensing/cgroup_sense.py",
    }
)

#: The module that defines ``admit_job_links``: the frontier-growth detector's own door,
#: so the rule that bans direct growth must not re-flag the funnel it protects.
SKIP_FRONTIER_ADMISSION = frozenset({"packages/core/src/crawlutron/admission/admission.py"})
