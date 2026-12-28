"""Declared-surface surface ratchet table (counts-only rows)."""

from __future__ import annotations

# Former #215 exemptions: their __all__ omits some public symbols, so these rows pin measured
# counts; moves need recorded earning evidence, and un-earned growth is a gate breach.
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
    # #781 adds ExplainResponse and ExplainRunResponse models.
    "packages/sdk/src/crawlutron_sdk/models.py": (29, 0),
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
    # pause/resume/cancel moved to job_controls.py (#2218 file-size split).
    "packages/core/src/crawlutron/service/job_runner.py": (8, 6),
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
    "packages/core/src/crawlutron/service/admit_endpoint.py": (1, 1),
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
    # #849/#1373: typed refusals plus quota/validation messages and the validation_error
    # factory; #2503 owns ErrorDoor and validation_message_for (surface 22 -> 24).
    "packages/core/src/crawlutron/service/errors.py": (24, 20),
    # #1374: the one typed renderer shared by REST/MCP/CLI/SDK.
    # #2503 moves ErrorDoor to its lower owner errors.py (surface 5 -> 4).
    "packages/core/src/crawlutron/service/error_rendering.py": (4, 2),
    # #1082: admit_webhook_target is the validate-then-admit chokepoint facade.
    "packages/core/src/crawlutron/service/webhooks.py": (15, 13),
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
    # #2238 `wire_structured` joins; #781 adds running_read_answer.
    # #2503 removes validation_message and routes ValueError through the shared owner.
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
    # #781 adds warn_job_load_corrupt and read_row_state_for_caller for explain_run.
    "packages/core/src/crawlutron/storage/job_store_read.py": (9, 6),
    # The URL-admission memo's three names are the bound, the size, and the admission.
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
    # #2218: durable delivery outbox rows claimed by the sweep drainer.
    "packages/core/src/crawlutron/storage/watch_store_outbox.py": (1, 0),
    "packages/core/src/crawlutron/storage/watch_deliveries.py": (4, 2),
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
    # #2080: the discovery contract -- bootstrap path, typed refusal, derived route value,
    # documented fallback, prove_contract; #733 raises it to (7, 2) for PolicyFileAdvertisement.
    "apps/cli/src/crawlutron_cli/contract.py": (7, 2),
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

__all__ = ["DECLARED_SURFACE_RATCHET"]
