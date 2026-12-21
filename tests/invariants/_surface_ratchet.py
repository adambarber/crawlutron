"""The public-surface ratchets the public-surface gates read.

Declared support surface (#476): the budget tables live here so the surface
detector and its arming premise import them from one declared home.
"""

from __future__ import annotations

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
    "packages/rest/src/crawlutron_rest/api/crawl_endpoint.py": (4, 4),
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
    "packages/safe-url/src/safe_url/url_redaction.py": (5, 5),
    # #1951: one secret-name opinion shared by the log door and the caller-visible door;
    # the roster, the segmentation and the sink enum live here, nowhere else.
    "packages/safe-url/src/safe_url/secret_name_opinion.py": (4, 2),
    # #1137: crawlutron-extract leaf package, stdlib-only, __all__-declared; #1940:
    # cap_attr is the one attr capper; #1671 depth_exceeded; #2423 RAISED (8,6): CappedText shared sink.
    "packages/extract/src/crawlutron_extract/limits.py": (8, 6),
    "packages/extract/src/crawlutron_extract/models.py": (2, 0),
    "packages/extract/src/crawlutron_extract/office.py": (1, 1),
    # #2385: bounded EOCD/Zip64 preflight (open_zip) and shared ZIP_INPUT_DAMAGE family.
    "packages/extract/src/crawlutron_extract/office_zip.py": (2, 1),
    # #2093: notes_member_name resolves a slide's notes part through its OPC relationship.
    "packages/extract/src/crawlutron_extract/office_notes.py": (1, 1),
    "packages/extract/src/crawlutron_extract/deadline.py": (4, 2),
    "packages/extract/src/crawlutron_extract/office_frame.py": (2, 2),
    # #2419: is_html_content_type is the one HTML content-type predicate shared by
    # extraction dispatch and metadata carrying.
    "packages/extract/src/crawlutron_extract/_extract.py": (3, 2),
    "packages/extract/src/crawlutron_extract/charset.py": (1, 1),
    # #2223: one `Selectors` carrier, both selection doors, the flag names and the
    # ``;`` conflict marker; the pair is one contract, so callers hand it over as a value.
    "packages/extract/src/crawlutron_extract/selection.py": (9, 2),
    # #2223: the per-format builders stayed private; ``html_extraction`` is the name the
    # selection door shares, so it is the only public surface here.
    "packages/extract/src/crawlutron_extract/formats.py": (7, 7),
    # #1697: css_select.py and xpath_select.py consume these tokenizer helpers
    # across a module boundary, so they are public doors named in __all__.
    "packages/extract/src/crawlutron_extract/_select_common.py": (11, 11),
    # #1671: the refusal fold split off html_pass at the 500-line ceiling; RefusedFrames
    # is the one public door, constructed once by the streaming pass.
    "packages/extract/src/crawlutron_extract/html_refused.py": (1, 1),
    # #2223: ``is_boilerplate`` is the one shared chrome predicate, so the delivered text
    # pass and a caller's selection cannot disagree about what is chrome.
    "packages/extract/src/crawlutron_extract/html_pass.py": (2, 2),
    "packages/extract/src/crawlutron_extract/html_meta.py": (1, 1),
    # #1948: the collector; the secret-control predicate now lives in html_dom
    # and is re-exported here, so it is not this module's surface.
    "packages/extract/src/crawlutron_extract/html_forms_frames.py": (1, 1),
    # #1137: html_diagnostics is the bounded diagnostics door.
    "packages/extract/src/crawlutron_extract/html_diagnostics.py": (1, 1),
    # #1137: shared attr-dict normaliser and URL resolver used by both discovery parsers.
    "packages/extract/src/crawlutron_extract/_html_common.py": (5, 5),
    # #1137: LinkRecord + extract_discovered_links, the bounded link door.
    "packages/extract/src/crawlutron_extract/links.py": (2, 1),
    # #1137: extract_js_endpoints, the bounded JS-endpoint door.
    "packages/extract/src/crawlutron_extract/js_endpoints.py": (1, 1),
    # #1137: extract_sitemap_locs, the bounded sitemap door.
    "packages/extract/src/crawlutron_extract/sitemap.py": (1, 1),
    # #1137: detect_pagination is the bounded next-page door.
    "packages/extract/src/crawlutron_extract/pagination.py": (1, 1),
    "packages/extract/src/crawlutron_extract/text_format.py": (2, 1),
    "packages/extract/src/crawlutron_extract/pdf_pass.py": (1, 1),
    # #920/#1670: the bounded inflate door (PdfInflatedRefused + inflate_bounded);
    # ZLIB_DAMAGE_ERRORS lends the codec's damage types so office never imports zlib.
    "packages/extract/src/crawlutron_extract/pdf_inflate.py": (3, 1),
    "packages/core/src/crawlutron/storage/archive_sink.py": (3, 2),
    # #784: unsigned per-result provenance block and its one from_result door.
    "packages/core/src/crawlutron/models/provenance_block.py": (1, 1),
}

# Former #215 exemptions: their __all__ deliberately does not enumerate every public
# symbol, so these are counts-only rows pinned at measured counts; only-down from here.
DECLARED_SURFACE_RATCHET = {
    # #2220 residual: the admission gate and parse lease split off extraction_offload
    # at the 500-line ceiling; they are the shared state its door hands between threads.
    "packages/core/src/crawlutron/transport/extraction_gate.py": (2, 2),
    # #643: the registry's public door set; core's module re-binds safe_url's
    # contract, so it defines no entry point of its own -- counts are 0/0.
    "packages/core/src/crawlutron/runtime/process_state.py": (0, 0),
    # #1137: pre-existing __all__ modules now covered by the derived scan roots
    # (workspace members instead of core-only APP_ROOT).
    "packages/core/src/crawlutron/_time.py": (2, 2),
    "packages/core/src/crawlutron/runtime/capacity_sensing.py": (1, 1),
    "packages/crawlutron-admit/src/crawlutron_admit/errors.py": (3, 3),
    "packages/crawlutron-admit/src/crawlutron_admit/gate.py": (2, 2),
    "packages/crawlutron-admit/src/crawlutron_admit/gate_decisions.py": (5, 3),
    "packages/crawlutron-admit/src/crawlutron_admit/gauge.py": (1, 1),
    "packages/crawlutron-admit/src/crawlutron_admit/policy.py": (2, 0),
    "packages/crawlutron-admit/src/crawlutron_admit/seams.py": (2, 2),
    # #1401: pure task-lifetime door (Grace, Handle, NamedRegistry, refusal, TaskScope).
    "packages/crawlutron-admit/src/crawlutron_admit/task_scope.py": (6, 4),
    "packages/crawlutron-admit/src/crawlutron_admit/values.py": (24, 17),
    "packages/sdk/src/crawlutron_sdk/client.py": (2, 2),
    # #879/#2421: 18 -> 20 for CrawlutronGatewayTimeoutError (504 effect_timeout)
    # and CrawlutronInsufficientStorageError (507 retention refusal).
    "packages/sdk/src/crawlutron_sdk/errors.py": (20, 2),
    "packages/sdk/src/crawlutron_sdk/models.py": (27, 0),
    "packages/core/src/crawlutron/admission/policy.py": (8, 5),
    "packages/rest/src/crawlutron_rest/api/_depends_singletons.py": (2, 0),
    # #1974: the slot door gained a public name so the suite can prove the crawl's held
    # settings reach admission; a private name is unreachable from a test module.
    "packages/core/src/crawlutron/service/async_crawl_runner.py": (4, 3),
    # #1649: the cap ledger and its row model are the two declared homes of the
    # derivation gate; surface is data (rows) plus the frozen literal ratchet.
    "packages/core/src/crawlutron/runtime/cap_inventory.py": (2, 0),
    # #2258: the row-backed admit and the sync-slot rows it counts; the store's insert
    # transaction is the one door that sees both representations of a live request.
    "packages/core/src/crawlutron/storage/job_store_admission.py": (2, 1),
    "packages/core/src/crawlutron/storage/quota_terms.py": (6, 5),
    "packages/core/src/crawlutron/storage/sync_slots.py": (5, 5),
    # #2275: the publish record the write face (env.set_env_int) fills and the settings
    # census reads; it lives outside env.py because that surface is frozen.
    "packages/core/src/crawlutron/config/published_env.py": (2, 2),
    # #1649: the row type and the three decisions a cap can carry.
    "packages/core/src/crawlutron/runtime/cap_inventory_model.py": (4, 0),
    # #664 raised 18,15 -> 19,16 (verify_admin_secret); #822 raised 21,18 -> 22,19
    # (operator_caller: the shared operator identity the keys door and resolver read).
    "packages/core/src/crawlutron/service/cache_sweep.py": (3, 2),
    "packages/core/src/crawlutron/service/sweep_loop.py": (2, 1),
    # Retention sweep (#1076): one pass owns tombstone, orphan-accumulator, and
    # expired-result reclamation plus the WAL checkpoint; hosted on sweep_loop.
    "packages/core/src/crawlutron/service/retention_sweep.py": (4, 2),
    # Spill sweep (#753): one GC lane beside the cache sweep; max_age is wired
    # from the result store's ttl_seconds, not a second literal.
    "packages/core/src/crawlutron/service/spill_sweep.py": (4, 2),
    "packages/core/src/crawlutron/service/store_shutdown.py": (1, 1),
    # #892: the store bootstrap factory + its frozen typed container; the former
    # inline create_app assembly is the library-mode entrance now.
    "packages/core/src/crawlutron/service/store_bootstrap.py": (2, 1),
    # #849: the core moved to service/caller_auth; Request plumbing stays api.
    "packages/rest/src/crawlutron_rest/api/caller_auth.py": (8, 6),
    # #1123: remote_host is the request's remote address -- the admin ladder's
    # per-IP scope, read by the throttle middleware, caller_auth, and route_layer.
    "packages/rest/src/crawlutron_rest/api/credentials.py": (5, 5),
    "packages/core/src/crawlutron/service/caller_concurrency.py": (2, 2),
    # #674 raised 1,1 -> 2,2: CrawlRefusalError is the typed refusal carrier the
    # sweep's deactivation arm reads (reason as an enum member, not boundary text).
    "packages/core/src/crawlutron/service/crawl_executor.py": (2, 2),
    "packages/rest/src/crawlutron_rest/api/crawl_router.py": (4, 3),
    # #656 raised 16,7 -> 18,8: get_concurrency_tracker + TrackerDep make the
    # app-state stash load-bearing (the getattr-None scatter is refused loudly).
    "packages/rest/src/crawlutron_rest/api/dependencies.py": (22, 10),
    # #813/#849: the quota predicate is single-homed here; #1374 moved
    # error_envelope to the shared renderer, lowering this row.
    "packages/rest/src/crawlutron_rest/api/exceptions.py": (9, 7),
    # #668: the single-homed discovery-link constants the 404 details reuse.
    "packages/core/src/crawlutron/discovery/links.py": (3, 0),
    # #649: derived discovery -- one thin re-export and one surface walk.
    "packages/rest/src/crawlutron_rest/discovery/recommended.py": (1, 1),
    "packages/rest/src/crawlutron_rest/discovery/recommended_surface.py": (3, 1),
    "packages/rest/src/crawlutron_rest/discovery/health.py": (1, 1),
    "packages/rest/src/crawlutron_rest/api/router_identity.py": (1, 1),
    "packages/rest/src/crawlutron_rest/api/identity_router.py": (5, 3),
    # #2218: the keeper for a job's whole life plus the one renewal door it shares.
    "packages/core/src/crawlutron/service/job_lease_keeper.py": (4, 3),
    # #2342: the bounded occupied-set view and its per-tick store match door.
    "packages/core/src/crawlutron/storage/job_digest.py": (2, 2),
    "packages/core/src/crawlutron/service/job_known.py": (2, 2),
    # #552 slice 0: the frontier-to-batch stack moved to job_frontier.py at the file ceiling.
    "packages/core/src/crawlutron/service/job_runner.py": (11, 9),
    # #1224 extraction: absorb_batch is the one public symbol + entry point.
    "packages/core/src/crawlutron/service/job_batch.py": (1, 1),
    "packages/rest/src/crawlutron_rest/api/jobs_router.py": (6, 5),
    # #1083: crawl_tail is the shared crawl tail both doors call (completion
    # metric + result-store put); MCP previously half-tailed.
    "packages/core/src/crawlutron/service/main_helpers.py": (4, 4),
    # #871: lazy app-module reference so service sweeps avoid the fastapi graph.
    "packages/core/src/crawlutron/runtime/app_module_ref.py": (
        6,
        6,
    ),  # raised 3,3 -> 6,6 (#873 reset door + snapshot pair)
    "packages/core/src/crawlutron/service/map_endpoint.py": (2, 1),
    "packages/rest/src/crawlutron_rest/api/metrics_router.py": (2, 1),
    # (6, 3): BODY_TOTAL_DEADLINE_SECONDS joins the declared body budget surface.
    "packages/rest/src/crawlutron_rest/api/middleware.py": (6, 3),
    # #653: the key-verify meter (one class + the shared instance accessor).
    "packages/rest/src/crawlutron_rest/api/admit_router.py": (2, 1),
    # #677: known_reasons is the public door the producer->table loop gate reads.
    "packages/core/src/crawlutron/service/admit_endpoint.py": (3, 2),
    # #941: merged key-verify and anonymous throttle into one rest chokepoint.
    # #915 lowers (7, 4) -> (4, 3): the middleware moved to its own module.
    "packages/rest/src/crawlutron_rest/api/throttle.py": (4, 3),
    # #915: the anonymous meter middleware over the derived posture map.
    # #2387: the dead METERED_PREFIXES constant is gone; two doors remain.
    "packages/rest/src/crawlutron_rest/api/anonymous_meter_middleware.py": (2, 1),
    # #1481: shared-store ownership split out at the 500-line ceiling.
    "packages/rest/src/crawlutron_rest/api/throttle_store_ownership.py": (2, 2),
    "packages/core/src/crawlutron/service/policy_defaults.py": (2, 0),
    "packages/rest/src/crawlutron_rest/api/policy_router.py": (3, 1),  # #934 metering adds the module logger
    "packages/rest/src/crawlutron_rest/api/mcp_router.py": (2, 1),
    # RAISED to (14, 12) by #854: the CallerQuotaAdmission port (Protocol, concrete
    # binding, default instance) joins the core so doors consume the interface.
    "packages/core/src/crawlutron/service/caller_auth.py": (14, 12),
    "packages/core/src/crawlutron/service/crawl_endpoint_cores.py": (4, 4),
    "packages/core/src/crawlutron/service/policy_suggestions.py": (3, 2),
    "packages/core/src/crawlutron/service/watch_sweep.py": (4, 2),
    # #849: typed refusals + single-homed quota predicate; #1373 adds the stable
    # quota/validation messages and the one validation_error factory.
    "packages/core/src/crawlutron/service/errors.py": (22, 19),
    # #1374: the one typed renderer shared by REST/MCP/CLI/SDK.
    "packages/core/src/crawlutron/service/error_rendering.py": (5, 2),
    # #1082: admit_webhook_target is the validate-then-admit chokepoint facade.
    "packages/core/src/crawlutron/service/webhooks.py": (16, 14),
    # #668 raised the row 18,0 -> 19,0 for the anonymous meter's /mcp refusal code
    # (then RATE_LIMITED, renamed THROTTLED in #2238; the count did not move).
    "packages/mcp/src/crawlutron_mcp/constants.py": (19, 0),
    # #2238: object_params, tool_arguments and ping_response are the doors both
    # transports consult (handshake + optional members), so neither spells them twice.
    "packages/mcp/src/crawlutron_mcp/protocol.py": (10, 10),
    # #849: the MCP HTTP router relocated to api/mcp_router. #2238 raised this row
    # for initialize_result + sync_method_result, the roster both doors now consult.
    "packages/mcp/src/crawlutron_mcp/server.py": (8, 6),
    # #714: the MCP crawl doors' projection split (projection enum + projected);
    # handlers.py back under the 500-line ceiling.
    "packages/mcp/src/crawlutron_mcp/crawl_shaping.py": (2, 1),
    # #645: tools.py split into registry + handlers (500-line ceiling); the read
    # tools joined. Closures lowered both entry counts.
    "packages/mcp/src/crawlutron_mcp/registry.py": (4, 1),
    # #646/#647/ARCH-1: handlers collapsed; #1374 split tool-result shaping into
    # tool_results.py. #1962 raises 5,4 -> 6,5: `bounded_echo` is the public echo door.
    "packages/mcp/src/crawlutron_mcp/handlers.py": (5, 3),
    # #2238: the publish decision lives on the object, so `wire_structured` joins it.
    "packages/mcp/src/crawlutron_mcp/tool_results.py": (6, 6),
    # #646: the one control-plane transition both job doors run, plus its shared 404/409 raisers.
    "packages/core/src/crawlutron/service/job_control.py": (3, 3),
    # #647: the typed job cores both doors run (create/list/get/control/delete).
    "packages/core/src/crawlutron/service/job_cores.py": (5, 5),
    # #648: the typed watch cores both doors run (register/list/get/delete).
    "packages/core/src/crawlutron/service/watch_cores.py": (4, 4),
    # #644: the one declaration of the module-level feature routers.
    "packages/rest/src/crawlutron_rest/api/router_registry.py": (1, 0),
    # #664/#668: the auth+metering layer; #1857 collapses the guard rosters into the
    # one partition (14, 5); #915 raises to (21, 11) for the posture factories.
    "packages/rest/src/crawlutron_rest/api/route_layer.py": (21, 11),
    # #915: the one declaration of RoutePolicy, the posture every router stamps.
    "packages/rest/src/crawlutron_rest/api/route_policy.py": (1, 0),
    # #915: the derived (method, path) -> posture map builder.
    "packages/rest/src/crawlutron_rest/api/route_postures.py": (1, 1),
    "packages/rest/src/crawlutron_rest/api/route_boot.py": (1, 1),
    # #818: the fail-closed boot validator for the layer-exempt ratchet.
    # #2387: the shared route walker moved to route_walk; only the validator remains.
    "packages/rest/src/crawlutron_rest/api/exempt_route_boot.py": (1, 1),
    # #668: the anonymous IP-bucket meter over the docs surfaces, /mcp
    # anonymous traffic, and the 404 route-miss (metered on the response stage).
    "packages/core/src/crawlutron/service/meter_ledger.py": (2, 2),
    # #668: the shared process-meter skeleton the two throttles compose (the
    # jscpd logic gate's extraction, replacing two hand-copied ledger triples).
    "packages/core/src/crawlutron/service/settings_access.py": (2, 1),
    # #1791/#734/#2421: one admission verdict row, and spill_payload_cap derives the
    # page spill cap from declared result bounds.
    "packages/core/src/crawlutron/orchestration/admission_stall.py": (9, 7),
    "packages/core/src/crawlutron/orchestration/recursive.py": (7, 5),
    # The recursive crawl's data model split off at the 500-line ceiling; both
    # declared types are doors, and CrawlState carries the one entry-point method.
    "packages/core/src/crawlutron/orchestration/recursive_state.py": (2, 1),
    # #552 slice 0: the focus model and its selector; entry points are
    # FocusQuery.from_description, LexicalPriority.score and select_priority_batch.
    "packages/core/src/crawlutron/focus.py": (4, 3),
    # #552 slice 0: the frontier-to-engine-batch seam split off job_runner at the file
    # ceiling; every exported name is an entry point except the batch-size constant.
    "packages/core/src/crawlutron/service/job_frontier.py": (4, 3),
    "packages/core/src/crawlutron/orchestration/request_pipeline.py": (5, 3),
    # #1023: the one injected admission governor; #1145 RAISED to (5, 5):
    # resource_gate, the process gate the governor and the sampler share.
    "packages/core/src/crawlutron/orchestration/resource_governor.py": (5, 5),
    "packages/core/src/crawlutron/transport/robots_parse.py": (6, 6),
    "packages/core/src/crawlutron/orchestration/strategy_chain.py": (4, 2),
    "packages/core/src/crawlutron/runtime/worker_dispatch.py": (1, 1),
    # #1995: the one traceback door: TRACEBACK, redact_traceback, and failure_extra (the
    # extras builder a sink with fields uses), never a raw exc_info tuple on the record.
    "packages/core/src/crawlutron/runtime/logging_config.py": (4, 3),
    # #1995: the admission kernel's traceback field. It declares no dependencies and sits below
    # core, so it cannot call safe_url's URL door; the string extra is still never a raw tuple.
    "packages/crawlutron-admit/src/crawlutron_admit/log_traceback.py": (2, 1),
    # #1649: admission sizing stopped re-exporting the derivation; the widths moved
    # to resource_budget, so this owner's declared surface shrank.
    "packages/core/src/crawlutron/runtime/pressure_sizing.py": (10, 8),
    # #1860: the explicit-knob-else-derived run width moved home from the crawl runner,
    # whose held settings now only choose WHICH budget the width derives from.
    "packages/core/src/crawlutron/runtime/resource_budget.py": (16, 9),
    "packages/core/src/crawlutron/search/endpoint.py": (2, 1),
    "packages/core/src/crawlutron/search/providers.py": (21, 9),
    "packages/core/src/crawlutron/search/providers_api.py": (5, 5),
    "packages/core/src/crawlutron/search/providers_html.py": (1, 1),
    "packages/core/src/crawlutron/storage/admin_audit_store.py": (4, 1),
    "packages/core/src/crawlutron/storage/coordination_cookies.py": (3, 1),  # #1531: CookiePersistenceRefused
    # #2219: the one at-rest cipher, its reason vocabulary and the era seal;
    # every sealed store reads its frame through SecretBox and names a refusal with these.
    "packages/core/src/crawlutron/storage/at_rest.py": (12, 3),
    # #2219: the watch store's webhook vault -- a delivery URL is a credential, so
    # its seal/open/migrate doors and their named refusal live in one owned place.
    "packages/core/src/crawlutron/storage/watch_webhook_vault.py": (2, 1),
    "packages/core/src/crawlutron/storage/coordination_counters.py": (1, 1),
    "packages/core/src/crawlutron/storage/coordination_sync_slots.py": (1, 1),
    # RAISED (4,2) -> (5,3) by #1672: store_executor is the public door db_write
    # routes through, so store work never rides the default asyncio pool.
    "packages/core/src/crawlutron/storage/coordination_store.py": (5, 3),
    # #1777: read_closed_as; #2136: stored_number, the one door for an untyped column;
    # #2258 adds RowWriteRefused. #2379 state moves inside _conn_state (19, 12).
    "packages/core/src/crawlutron/storage/safe_db.py": (19, 12),
    "packages/core/src/crawlutron/storage/coordination_throttle_store.py": (1, 1),
    "packages/core/src/crawlutron/storage/job_store.py": (2, 1),
    # #552: FrontierQueue is the live queue with an explicit content version, so
    # the persist compares a mutation identity instead of a suffix digest.
    "packages/core/src/crawlutron/storage/job_store_collections.py": (12, 7),
    "packages/core/src/crawlutron/storage/job_store_read.py": (7, 4),
    # The URL-admission memo split out of job_store_collections so its bound and its
    # size are readable doors; the three names are the bound, the size, the admission.
    "packages/core/src/crawlutron/storage/url_admission_memo.py": (3, 2),
    "packages/core/src/crawlutron/storage/job_store_state.py": (2, 1),
    # #2421: chunk helpers for the result store's bounded retention.
    "packages/core/src/crawlutron/storage/result_chunks.py": (7, 5),
    # #2421: request-pipeline spill delivery helpers.
    "packages/core/src/crawlutron/orchestration/pipeline_spill.py": (4, 3),
    # #2414: last_reset_declined_closes is the snapshot door for reset-time declines.
    "packages/core/src/crawlutron/runtime/resource_lifecycle.py": (6, 6),
    "packages/core/src/crawlutron/storage/migrations/runner.py": (5, 4),
    # The live-schema drift half split off manifest at the file ceiling; both
    # functions are runner entry points re-exported by the package door.
    "packages/core/src/crawlutron/storage/migrations/drift.py": (2, 2),
    "packages/core/src/crawlutron/storage/migrations/ddl.py": (2, 2),
    # #2219: the watch store's read half -- one row becomes one state, owner-scoped.
    "packages/core/src/crawlutron/storage/watch_store_reads.py": (1, 1),
    "packages/core/src/crawlutron/storage/watch_store.py": (1, 1),
    "packages/core/src/crawlutron/transport/browser.py": (3, 2),
    "packages/core/src/crawlutron/transport/browser_cookies.py": (6, 3),
    "packages/core/src/crawlutron/transport/browser_result.py": (1, 1),
    # #1753: extract_sync is the worker-side core run_extraction offloads, so the HTTP
    # phase folds decode+extract+measure in one hop; #1672 adds the shared document doors.
    "packages/core/src/crawlutron/transport/content_pipeline.py": (10, 7),
    "packages/core/src/crawlutron/transport/http_client_pool.py": (1, 1),
    "packages/core/src/crawlutron/transport/strategy_request.py": (1, 0),
    # Issue #710: crawl CLI facade. Counts derived by running the gate, not
    # predicted; #732 moves the exit table to exits.py and adds run_admit; #731 adds run_mcp.
    "apps/cli/src/crawlutron_cli/__main__.py": (5, 3),
    # The dispatch rule: subcommand table and URL/usage deciders; host.tld shape stays private.
    # #2080 adds crawl_url; #2322 publishes url_advice so the CLI's top-level door imports a public name.
    "apps/cli/src/crawlutron_cli/dispatch.py": (6, 5),
    # #732: the admit command door over the discovered admission link.
    "apps/cli/src/crawlutron_cli/admit.py": (1, 1),
    # #732: the CLI's documented exit-code table, one declaration for every door.
    "apps/cli/src/crawlutron_cli/exits.py": (6, 0),
    # #2322: the local usage-door checks before dialing, one public helper each.
    # #732: add shared auth args, target resolve, and owned-client dial helpers.
    "apps/cli/src/crawlutron_cli/preflight.py": (7, 7),
    # #2080: the discovery contract -- the bootstrap path, the typed refusal, the
    # derived route value, the documented fallback, and prove_contract, its one door.
    "apps/cli/src/crawlutron_cli/contract.py": (6, 1),
    "apps/cli/src/crawlutron_cli/client.py": (3, 1),
    "apps/cli/src/crawlutron_cli/body.py": (5, 1),
    # #732: report line, redaction, status echo, parse, and failure handling shared by CLI doors.
    # #732 RAISED to (7, 7): report_bufferless_sink shared by the crawl and admit doors.
    "apps/cli/src/crawlutron_cli/output.py": (7, 7),
    # #1543 Wave 2: service runtime contract and console script; #1925 RAISED to (8, 3):
    # resolve_workers; #2321 RAISED to (9, 4): resolve_port, the one legal-port rule.
    "apps/service/src/crawlutron_service/runtime.py": (9, 4),
    "apps/service/src/crawlutron_service/__main__.py": (1, 1),
    # #1543 Stage 2 Wave 3: the MCP app's relay surface -- the port, the dispatcher,
    # the host/script pair, and the service-URL resolution. One door each.
    "packages/mcp/src/crawlutron_mcp/transport.py": (2, 2),
    "apps/mcp/src/crawlutron_mcp_app/__main__.py": (1, 1),
    "apps/mcp/src/crawlutron_mcp_app/http_transport.py": (1, 1),
    "apps/mcp/src/crawlutron_mcp_app/server.py": (2, 2),
    # #1003: the one console door -- the parser builder, the flag dataclass, and the
    # caller-side ladder; #2079/#2080 add the safe parser, the mask and the strip.
    "packages/core/src/crawlutron/console.py": (8, 7),
}
