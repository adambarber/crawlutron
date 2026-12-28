"""The public-surface ratchets the public-surface gates read.

Declared support surface (#476): the budget tables live here so the surface
detector and its arming premise import them from one declared home.
"""

from __future__ import annotations

from tests.invariants._declared_surface_ratchet import DECLARED_SURFACE_RATCHET
from tests.invariants._explain_surface_ratchet import EXPLAIN_OWNER_SURFACE_RATCHET
from tests.invariants._surface_ratchet_extract import EXTRACT_OWNER_RATCHET

__all__ = ["DECLARED_SURFACE_RATCHET", "OWNER_PUBLIC_SURFACE_RATCHET"]

# Values are (declared public symbols, executable entry points).
OWNER_PUBLIC_SURFACE_RATCHET = {
    "packages/core/src/crawlutron/admission/admission.py": (9, 9),
    # #2342: the occupied-set protocol and its one size helper shared by admission paths.
    "packages/core/src/crawlutron/admission/occupied.py": (2, 2),
    # gather_deadline_bounded is public (#323): render admission reuses the crawl-path gather.
    # LOWERED (13,6) -> (4,2): scope/robots utilities moved to admission_scope.py (#788).
    "packages/core/src/crawlutron/admission/admission_links.py": (4, 2),
    # #1672: the one extraction offload door, plus (8, 6) EXTRACTION_ADMISSION_FLAG,
    # the refusal a gate saturated past the operator's acquire ceiling yields.
    "packages/core/src/crawlutron/transport/extraction_offload.py": (8, 6),
    # RAISED to (14, 11) then LOWERED to (7, 6), (5, 5), (4, 4), then (2, 2): HostPolicy and
    # registrable_domain moved to safe_url (#998).
    "packages/core/src/crawlutron/safety/validation.py": (2, 2),
    # #1925 RAISED to (10, 8): set_env_int; #2228 RAISED to (11, 9): get_env_text;
    # #2321 RAISED to (12, 10): set_env_text, the text write face a flag publishes through.
    "packages/core/src/crawlutron/config/env.py": (12, 10),
    "packages/core/src/crawlutron/config/env_census.py": (1, 1),
    # #1462: the one typed sidecar admission door (SidecarConfig + parse_port).
    "packages/core/src/crawlutron/config/sidecar.py": (2, 2),
    # RAISED to (7, 6): failed_unified_result is the single failure projection.
    "packages/core/src/crawlutron/service/response_shaping.py": (7, 6),
    # #2419: metadata conversion moved to extraction/discovery; the re-export is a binding, not
    # an entry point, so entry points lowered 7 -> 6 while the public surface stays 7.
    "packages/core/src/crawlutron/service/unified_shaping.py": (7, 6),
    # #861: the render core moved from api/ to service/; logger is private so
    # surface is two public symbols, both entry points.
    "packages/core/src/crawlutron/service/render.py": (3, 3),
    "packages/core/src/crawlutron/service/render_endpoint.py": (2, 2),
    # #2218: shared shutdown/abort signal handed to the lease keeper and both runners.
    "packages/core/src/crawlutron/service/lease_signal.py": (1, 1),
    # #2218: pause/resume/cancel split out of job_runner for the file-size seam.
    "packages/core/src/crawlutron/service/job_controls.py": (3, 3),
    # #2218: retention-sweep staged-row crash recovery (promote/discard).
    "packages/core/src/crawlutron/service/staged_recovery.py": (1, 1),
    # #2305: shared nearest-spelling owner for refused request fields (#2503).
    # Redesigned: one typed table + validation_refusal_for; entry points 3 -> 3, surface stays 5.
    "packages/core/src/crawlutron/service/field_hints.py": (5, 3),
    # Delta crawl (#714); RAISED to (15, 8) by #783: text_content_hash is the public
    # chunk content door beside the baseline/removal rows already at (14, 7).
    "packages/core/src/crawlutron/delta.py": (15, 8),
    # #783: the pure ATX chunker (chunk_id_for, chunk_markdown, ChunkingResult).
    "packages/core/src/crawlutron/extraction/chunking.py": (3, 2),
    # #1542: core owns the Docker lifecycle helper so the CLI never depends on the
    # MCP package; #2080 splits it: errors, docker half and the up door are three modules.
    "packages/core/src/crawlutron/deployment.py": (8, 1),
    "packages/core/src/crawlutron/deployment_errors.py": (9, 0),
    "packages/core/src/crawlutron/deployment_docker.py": (1, 1),
    # #314/F2 connection_data_version is the one PRAGMA read chokepoint outside
    # configure_store_connection; #2379's shared close door moved to _ConnLifecycle (11, 9).
    "packages/core/src/crawlutron/storage/sqlite_store.py": (11, 9),
    # #2218: the staged-result key grammar (claim-fenced render/parse).
    "packages/core/src/crawlutron/storage/staging_key.py": (2, 1),
    # #734: the crawl pipeline's robots admission helpers, split off request_pipeline at the ceiling.
    "packages/core/src/crawlutron/orchestration/crawl_robots.py": (2, 2),
    # robots_pattern_to_regex is public (#190); RobotsMatcher stays public as its return type;
    # #2005 raises to (14, 5) so purge_robots_cache homes here, not an engine alias.
    "packages/core/src/crawlutron/transport/robots.py": (14, 5),
    "packages/core/src/crawlutron/safety/bounded_io.py": (4, 2),
    # RAISED (5,2) -> (7,4) by #1672/#1024: decompress_body_off_loop is the awaited
    # CPU door and undecodable_codings is the header-consumption predicate.
    "packages/core/src/crawlutron/transport/decompression.py": (7, 4),
    "packages/core/src/crawlutron/admission/credentials.py": (3, 3),
    # #1136 raised this row for policy_wants_markdown; #1598 adds policy_wants_text.
    "packages/core/src/crawlutron/admission/render_options.py": (5, 4),
    # RAISED to (2, 2): `payload_policy` was `_payload_policy` until the layout put its only production caller
    # (the engine) in another package.
    "packages/core/src/crawlutron/admission/payload_helpers.py": (2, 2),
    # LOWERED to (3, 2): terminal_attempt moved to crawlutron/models/result_factory.py (#160).
    "packages/core/src/crawlutron/transport/classification.py": (3, 2),
    # Designed RAISE: engine and render result funnels were merged per #324; LOWERED
    # to (8, 7) when the pure constructors moved to crawlutron/models/result_factory.py (#160).
    "packages/core/src/crawlutron/transport/results.py": (8, 7),
    "packages/core/src/crawlutron/transport/fetch_policy.py": (5, 5),
    # #998: HostPolicy moved to safe_url/host_policy.py; this file is gone.
    # The next two surface modules are new since the list was pinned.
    "packages/rest/src/crawlutron_rest/api/keys_router.py": (5, 4),  # #823: rotate door entry point
    # #2217: the response perimeter -- the three static headers plus the no-store rule for a
    # secret-bearing response model; the 500 branch imports the same constant.
    "packages/rest/src/crawlutron_rest/api/security_headers.py": (2, 1),
    # #645: the two read cores joined. #714: delta_context_for is the shared
    # delta loader. #849: the cores moved to service.crawl_endpoint_cores.
    "packages/rest/src/crawlutron_rest/api/crawl_endpoint.py": (6, 6),
    # #127: the pool concept splits on a real async/sync axis -- AsyncPool for
    # BrowserPool, SyncPool for DocExtractionPool -- plus ThreadPool, the one pool type (#1672).
    "packages/core/src/crawlutron/runtime/pool.py": (4, 3),
    # CookieJar transport: #418 contributor pin; read_closed_as is imported, not defined (#1777).
    # #2136: the record codec split to cookie_records, so the surface went 11 -> 10.
    "packages/core/src/crawlutron/transport/cookie_jar.py": (10, 6),
    # #2136: the stored cookie record codec (shape, decode, expiry) split out of cookie_jar.
    "packages/core/src/crawlutron/transport/cookie_records.py": (5, 4),
    # #441 + #544/S3: the header wire law for names and values, shared by the
    # policy, credential, and transport edges.
    "packages/core/src/crawlutron/safety/header_values.py": (3, 3),
    # #314/A3 raised the state row to (2, 2) for DomainGate, whose public
    # occupancy answers liveness. Growing any of these needs an explicit edit.
    "packages/core/src/crawlutron/transport/scheduler_domain_state.py": (2, 2),
    # #2257: the one process-wide politeness table (record, registry, accessor); the
    # crawl half stays in scheduler_domain_state, so this module owns no crawl state.
    "packages/core/src/crawlutron/transport/scheduler_politeness.py": (3, 3),
    "packages/core/src/crawlutron/transport/scheduler_pacing.py": (6, 4),
    "packages/core/src/crawlutron/transport/http_cache.py": (4, 4),
    "packages/core/src/crawlutron/transport/http_classify.py": (3, 3),
    "packages/core/src/crawlutron/transport/pooled_clients.py": (9, 6),
    # #820/unit-3 split the release machinery out for the ceiling; #1679 raises this for bound_loop_of,
    # the one public reader of the loop binding (bind_to_running_loop writes it), derived by the gate.
    "packages/core/src/crawlutron/transport/pooled_client_release.py": (11, 8),
    "packages/core/src/crawlutron/transport/pooled_socket_abort.py": (1, 1),
    # #314/wave-2: JobAccumulators (one class) moved here whole from job_store_state
    # to hold the 500-line ceiling; the seam owns every accumulator table.
    "packages/core/src/crawlutron/storage/job_store_accumulators.py": (1, 1),
    # #314/wave-3: DNS + SSRF split out of pinned_transport (500-line ceiling); the seam owns
    # every resolve-and-pin door plus the reset pair. #2221 retired the dead stability check.
    "packages/core/src/crawlutron/transport/pinned_dns.py": (
        9,
        6,
    ),  # saturation via the real resolve door (ParkedResolver)
    # #1448: loopback proxy door + lifecycle surface; #1456: typed sidecar_bind admission.
    # #1790 RAISED (5,4) -> (6,4): TUNNEL_LIFETIME, the one relay bound a row drives.
    "packages/core/src/crawlutron/transport/egress_proxy.py": (6, 4),
    # #1452: the sync-builder seam that owns the proxy listener lifecycle.
    "packages/core/src/crawlutron/transport/egress_proxy_runtime.py": (3, 3),
    # #998: safe-url package modules.
    "packages/safe-url/src/safe_url/address_class.py": (3, 2),
    # #1534: the app-supplied egress vocabulary lives in its own bounded module.
    "packages/safe-url/src/safe_url/egress_context.py": (4, 3),
    "packages/safe-url/src/safe_url/host_canonical.py": (2, 2),
    "packages/safe-url/src/safe_url/host_policy.py": (5, 5),
    "packages/safe-url/src/safe_url/normalized_url.py": (6, 4),
    # The one process-state registry home (#621, #1003); core's duplicate is deleted.
    # #1646: destination-port policy; 80/443 + the default deny set, operator lists on top.
    "packages/safe-url/src/safe_url/port_policy.py": (4, 1),
    # #1646: the two startup bind guards, split off main.py at the 500-line ceiling.
    "packages/rest/src/crawlutron_rest/bind_posture.py": (2, 2),
    "packages/safe-url/src/safe_url/process_state.py": (6, 6),
    # LOWERED to (2, 2): the PSL heuristic, TWO_PART_PUBLIC_SUFFIXES and
    # _psl_available were deleted -- hard deps now, no absent state (#1140).
    "packages/safe-url/src/safe_url/registrable_domain.py": (2, 2),
    # #1676: compile_bounded joins compile_untrusted/match_bounded as the third
    # bounded-regex door entry point; surface grows by one symbol.
    "packages/safe-url/src/safe_url/safe_regex.py": (8, 3),
    # #1871: the shared linear sitemap tag scanners both transport and extract use.
    "packages/safe-url/src/safe_url/sitemap_tags.py": (7, 7),
    "packages/safe-url/src/safe_url/scope_match.py": (1, 1),
    # #1995: mask_urls_for_display is the caller-visible door's own name, separate from the
    # log door, so a terminal/body sink cannot reach a formatter-only escape switch.
    "packages/safe-url/src/safe_url/url_redaction.py": (5, 4),
    # #1951/#2455: one shared secret-name opinion; classify_name is private internal grammar.
    # the roster, the segmentation and the sink enum live here, nowhere else.
    "packages/safe-url/src/safe_url/secret_name_opinion.py": (4, 2),
    # #2455: one typed pair-candidate grammar shared by every URL and text redaction door.
    "packages/safe-url/src/safe_url/secret_pairs.py": (12, 6),
    # #2455: typed delimiter/assignment model and the single SpanModel text owner.
    "packages/safe-url/src/safe_url/text_delimiters.py": (5, 0),
    "packages/safe-url/src/safe_url/text_spans.py": (10, 1),
    "packages/safe-url/src/safe_url/text_span_model.py": (1, 1),
    "packages/safe-url/src/safe_url/text_redaction.py": (1, 0),
    # #2455: safe-url URL syntax module.
    "packages/safe-url/src/safe_url/_url_syntax.py": (12, 6),
    "packages/safe-url/src/safe_url/credential.py": (1, 1),
    "packages/safe-url/src/safe_url/projection.py": (2, 2),
    "packages/safe-url/src/safe_url/redaction_outcome.py": (10, 4),
    "packages/safe-url/src/safe_url/url_admission.py": (6, 2),
    "packages/safe-url/src/safe_url/url_identity.py": (6, 2),
    **EXTRACT_OWNER_RATCHET,
    **EXPLAIN_OWNER_SURFACE_RATCHET,
    "packages/core/src/crawlutron/storage/archive_sink.py": (3, 2),
    # #784: unsigned per-result provenance block and its one from_result door.
    "packages/core/src/crawlutron/models/provenance_block.py": (1, 1),
    # #784: signed receipt key-id/signature alphabets (two shape predicates).
    "packages/core/src/crawlutron/vocabulary/receipts.py": (2, 2),
    # #784: dedicated receipt keyring owner and its two parsing doors.
    "packages/core/src/crawlutron/config/receipt_keyring.py": (2, 2),
    # #784: receipt signer, memoized signer door, owner-scoped receipt read core.
    "packages/core/src/crawlutron/service/receipts.py": (3, 3),
    # #784: owner-scoped GET /v1/receipts/{request_id} router and handler.
    "packages/rest/src/crawlutron_rest/api/receipts_router.py": (2, 1),
}
