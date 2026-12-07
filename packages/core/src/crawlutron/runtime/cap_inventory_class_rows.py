"""Class attribute defaults that read as caps: each row says what the default is for.

A class body is not a module constant; the instance carries the effective value.
"""

from __future__ import annotations

from typing import Final

from crawlutron.runtime.cap_inventory_model import FIELD_DEFAULT, SAFETY, CapRow

CLASS_CAPS: Final[tuple[CapRow, ...]] = (
    CapRow(
        "packages/core/src/crawlutron/config/settings.py",
        "per_domain_concurrency",
        FIELD_DEFAULT,
        "operator knob: concurrent requests per domain, overridden from the environment",
    ),
    CapRow(
        "packages/core/src/crawlutron/config/settings.py",
        "max_batch_size",
        FIELD_DEFAULT,
        "operator knob: job batch size, overridden from the environment",
    ),
    CapRow(
        "packages/core/src/crawlutron/config/settings.py",
        "log_file_max_bytes",
        FIELD_DEFAULT,
        "operator knob: log size before rotation, overridden from the environment",
    ),
    CapRow(
        "packages/core/src/crawlutron/config/settings.py",
        "log_file_backup_count",
        FIELD_DEFAULT,
        "operator knob: rotated log files kept, overridden from the environment",
    ),
    CapRow(
        "packages/core/src/crawlutron/config/settings.py",
        "max_watches_per_caller",
        FIELD_DEFAULT,
        "operator knob: watches one caller may register, overridden from the environment",
    ),
    CapRow(
        "packages/core/src/crawlutron/config/settings.py",
        "max_webhook_size",
        FIELD_DEFAULT,
        "operator knob: webhook body cap, overridden from the environment",
    ),
    CapRow(
        "packages/core/src/crawlutron/models/caller_key.py",
        "max_pages",
        FIELD_DEFAULT,
        "unset sentinel (0): the key's stored quota supplies the page bound",
    ),
    CapRow(
        "packages/core/src/crawlutron/models/caller_key.py",
        "max_concurrency",
        FIELD_DEFAULT,
        "unset sentinel (0): the key's stored quota supplies the concurrency bound",
    ),
    CapRow(
        "packages/core/src/crawlutron/models/crawl_policy_limits.py",
        "max_depth",
        FIELD_DEFAULT,
        "unset sentinel (0): the crawl request supplies the depth bound",
    ),
    CapRow(
        "packages/core/src/crawlutron/models/crawl_policy_limits.py",
        "max_pages",
        FIELD_DEFAULT,
        "unset sentinel (0): the crawl request supplies the page bound",
    ),
    CapRow(
        "packages/core/src/crawlutron/models/crawl_policy_limits.py",
        "max_rps",
        FIELD_DEFAULT,
        "unset sentinel (0.0): the crawl request supplies the rate bound",
    ),
    CapRow(
        "packages/core/src/crawlutron/models/crawl_result.py",
        "discovered_link_count",
        FIELD_DEFAULT,
        "a result counter starts at zero; the suffix reads as a cap but bounds nothing",
    ),
    CapRow(
        "packages/core/src/crawlutron/models/issued_key.py",
        "max_pages",
        FIELD_DEFAULT,
        "unset sentinel (0): the issued key's quota supplies the page bound",
    ),
    CapRow(
        "packages/core/src/crawlutron/models/issued_key.py",
        "max_concurrency",
        FIELD_DEFAULT,
        "unset sentinel (0): the issued key's quota supplies the concurrency bound",
    ),
    CapRow(
        "packages/core/src/crawlutron/models/key_create_request.py",
        "max_concurrency",
        FIELD_DEFAULT,
        "unset sentinel (0): an omitted request field leaves the service default",
    ),
    CapRow(
        "packages/core/src/crawlutron/models/key_summary.py",
        "max_pages",
        FIELD_DEFAULT,
        "unset sentinel (0): the summary reports the key's stored page quota",
    ),
    CapRow(
        "packages/core/src/crawlutron/models/key_summary.py",
        "max_concurrency",
        FIELD_DEFAULT,
        "unset sentinel (0): the summary reports the stored concurrency quota",
    ),
    CapRow(
        "packages/core/src/crawlutron/models/render_options.py",
        "max_retries",
        FIELD_DEFAULT,
        "render default retry budget; the caller's RenderOptions may override it",
    ),
    CapRow(
        "packages/core/src/crawlutron/models/unified_crawl_result.py",
        "discovered_link_count",
        FIELD_DEFAULT,
        "a result counter starts at zero; the suffix reads as a cap but bounds nothing",
    ),
    CapRow(
        "packages/core/src/crawlutron/orchestration/recursive.py",
        "page_count",
        FIELD_DEFAULT,
        "a crawl counter starts at zero; the suffix reads as a cap but bounds nothing",
    ),
    CapRow(
        "packages/core/src/crawlutron/orchestration/request_pipeline.py",
        "max_depth",
        FIELD_DEFAULT,
        "unset sentinel (0): the crawl request supplies the depth bound",
    ),
    CapRow(
        "packages/core/src/crawlutron/orchestration/request_pipeline.py",
        "max_pages",
        FIELD_DEFAULT,
        "unset sentinel (0): the crawl request supplies the page bound",
    ),
    CapRow(
        "packages/core/src/crawlutron/runtime/pressure_sizing.py",
        "doc_workers",
        FIELD_DEFAULT,
        "a derived field's zero default: pool sizing fills it from resources",
    ),
    CapRow(
        "packages/core/src/crawlutron/runtime/pressure_sizing.py",
        "doc_pool_reserve_bytes",
        FIELD_DEFAULT,
        "a derived field's zero default: pool sizing fills it from resources",
    ),
    CapRow(
        "packages/core/src/crawlutron/service/effects.py",
        "max_retries",
        FIELD_DEFAULT,
        "zero default: the effect's caller supplies its retry bound",
    ),
    CapRow(
        "packages/core/src/crawlutron/transport/http_response.py",
        "max_retries",
        FIELD_DEFAULT,
        "zero default: the strategy context is filled from the request policy",
    ),
    CapRow(
        "packages/core/src/crawlutron/transport/http_response.py",
        "max_content_length",
        FIELD_DEFAULT,
        "zero default: the strategy context is filled from the request policy",
    ),
    CapRow(
        "packages/crawlutron-admit/src/crawlutron_admit/sensing/pressure_memory.py",
        "_MAX_ANTICIPATION",
        SAFETY,
        "anticipation is capped so one memory drop cannot over-release dispatch",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_text_chars",
        FIELD_DEFAULT,
        "extraction default: text handed to a caller is truncated at this length",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_markdown_chars",
        FIELD_DEFAULT,
        "extraction default: the markdown projection is truncated at this length",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_links",
        FIELD_DEFAULT,
        "extraction default: discovered links per document are capped",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_frames",
        FIELD_DEFAULT,
        "extraction default: frames per document are capped",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_forms",
        FIELD_DEFAULT,
        "extraction default: forms per document are capped",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_tables",
        FIELD_DEFAULT,
        "extraction default: tables per document are capped",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_table_rows",
        FIELD_DEFAULT,
        "extraction default: rows per table are capped",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_table_cols",
        FIELD_DEFAULT,
        "extraction default: columns per table are capped",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_input_bytes",
        FIELD_DEFAULT,
        "extraction default: input document bytes are refused above this",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_dom_nodes",
        FIELD_DEFAULT,
        "extraction default: DOM nodes per document are capped against memory bombs",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_dom_depth",
        FIELD_DEFAULT,
        "extraction default: DOM nesting depth is capped against parse bombs",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_attr_chars",
        FIELD_DEFAULT,
        "extraction default: one attribute value is truncated at this length",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_records",
        FIELD_DEFAULT,
        "extraction default: structured records per document are capped",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_fields_per_record",
        FIELD_DEFAULT,
        "extraction default: fields per record are capped",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_zip_entries",
        FIELD_DEFAULT,
        "extraction default: zip entries per archive are capped against bombs",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_zip_ratio",
        FIELD_DEFAULT,
        "extraction default: the zip expansion ratio is capped against zip bombs",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_zip_member_bytes",
        FIELD_DEFAULT,
        "extraction default: one zip member inflates to at most this many bytes",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_zip_inflated_bytes",
        FIELD_DEFAULT,
        "extraction default: total inflated zip bytes are capped",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_pdf_pages",
        FIELD_DEFAULT,
        "extraction default: PDF pages per document are capped",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_pdf_page_chars",
        FIELD_DEFAULT,
        "extraction default: characters per PDF page are capped",
    ),
    CapRow(
        "packages/extract/src/crawlutron_extract/limits.py",
        "max_pdf_inflated_bytes",
        FIELD_DEFAULT,
        "extraction default: inflated PDF stream bytes are capped",
    ),
    CapRow(
        "packages/rest/src/crawlutron_rest/api/throttle.py",
        "MAX_FAILURES",
        SAFETY,
        "failed auth attempts before the cooldown arms for a bucket",
    ),
)
