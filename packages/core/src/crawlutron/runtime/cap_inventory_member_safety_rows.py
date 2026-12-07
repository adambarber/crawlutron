"""Safety bounds in the workspace members: caps that refuse abuse, each with its attack."""

from __future__ import annotations

from typing import Final

from crawlutron.runtime.cap_inventory_model import SAFETY, CapRow

MEMBER_SAFETY_CAPS: Final[tuple[CapRow, ...]] = (
    CapRow(
        "apps/cli/src/crawlutron_cli/__main__.py",
        "DEFAULT_DEEP_CRAWL_BFS_DEPTH",
        SAFETY,
        "default deep-crawl traversal depth; the operator passes a depth per run",
    ),
    CapRow(
        "apps/cli/src/crawlutron_cli/body.py",
        "BODY_CAP",
        SAFETY,
        "one service body is buffered at most this many bytes; an endless body is refused mid-stream",
    ),
    CapRow(
        "apps/cli/src/crawlutron_cli/body.py",
        "DISCOVERY_MAX_DEPTH",
        SAFETY,
        "nested JSON in a discovery document is refused past this depth (parse bombs)",
    ),
    CapRow(
        "apps/mcp/src/crawlutron_mcp_app/server.py",
        "_MAX_JSON_DEPTH",
        SAFETY,
        "nested JSON from a client is refused past this depth (parse bombs)",
    ),
    CapRow(
        "packages/crawlutron-admit/src/crawlutron_admit/task_scope.py",
        "_MAX_GRACE",
        SAFETY,
        "grace window ceiling so a stale scope cannot outlive its task",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/charset.py",
        "_META_SCAN_BYTES",
        SAFETY,
        "only the document head is scanned for a charset declaration",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/json_door.py",
        "MAX_JSON_INPUT_BYTES",
        SAFETY,
        "untrusted JSON input is refused above this size before parsing",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/json_door.py",
        "MAX_JSON_DEPTH",
        SAFETY,
        "JSON nesting cap against parse bombs",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "RICH_TEXT_FLOOR",
        SAFETY,
        "below this many characters a extraction is suspiciously thin",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/pdf_pass.py",
        "_MIN_CHARS_PER_PAGE",
        SAFETY,
        "a PDF page with fewer characters is treated as image-only",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/pdf_pass.py",
        "_MIN_PRINTABLE_RATIO",
        SAFETY,
        "a page below this printable ratio is treated as scanned, not text",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/pdf_pass.py",
        "_MIN_TABLE_CELLS",
        SAFETY,
        "a table needs at least this many cells to be reported",
    ),
    CapRow(
        "packages/sdk/src/crawlutron_sdk/models.py",
        "_MAX_URLS_PER_REQUEST",
        SAFETY,
        "a single request cannot carry more URLs than the service will schedule",
    ),
    CapRow(
        "packages/sdk/src/crawlutron_sdk/models.py",
        "_MAX_VALIDATORS_PER_REQUEST",
        SAFETY,
        "a single request cannot carry an unbounded validator list",
    ),
    CapRow(
        "packages/sdk/src/crawlutron_sdk/models.py",
        "_MAX_WEBHOOK_URL_CHARS",
        SAFETY,
        "a webhook URL is length-capped before admission",
    ),
    CapRow(
        "packages/sdk/src/crawlutron_sdk/models.py",
        "_MAX_SEARCH_QUERY_CHARS",
        SAFETY,
        "a search query is length-capped before it reaches the search door",
    ),
    CapRow(
        "packages/rest/src/crawlutron_rest/api/throttle.py",
        "_ANON_CAP",
        SAFETY,
        "anonymous rate-limit bucket count so the table cannot grow without limit",
    ),
    CapRow(
        "packages/rest/src/crawlutron_rest/api/throttle.py",
        "_KV_CAP",
        SAFETY,
        "keyed rate-limit bucket count so the table cannot grow without limit",
    ),
    CapRow(
        "packages/safe-url/src/safe_url/normalized_url.py",
        "_MAX_QUERY_CHARS",
        SAFETY,
        "query string length cap before normalization",
    ),
    CapRow(
        "packages/safe-url/src/safe_url/normalized_url.py",
        "_MAX_QUERY_FIELDS",
        SAFETY,
        "query field count cap before normalization",
    ),
    CapRow(
        "packages/safe-url/src/safe_url/safe_regex.py",
        "MAX_PATTERN_LENGTH",
        SAFETY,
        "pattern length cap before an untrusted pattern is compiled",
    ),
    CapRow(
        "packages/sdk/src/crawlutron_sdk/client_base.py",
        "_MAX_RETRIES",
        SAFETY,
        "client retry budget so a flapping server cannot loop a caller",
    ),
    CapRow(
        "packages/crawlutron-admit/src/crawlutron_admit/sensing/pressure_memory.py",
        "_CONSERVATIVE_CEILING_BYTES",
        SAFETY,
        "when no memory ceiling can be sensed the gate stands on this floor, never running open",
    ),
    CapRow(
        "packages/rest/src/crawlutron_rest/api/middleware.py",
        "MAX_REQUEST_BODY_BYTES",
        SAFETY,
        "ASGI request bodies are capped before buffering, so one post cannot exhaust memory",
    ),
)
