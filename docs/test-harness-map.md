# Test harness module map

One line per support module under `tests/`. Derived from the live tree: the roster is a walk of `tests/` for support modules, and each purpose is that module's own first docstring line. Re-render with `.venv/bin/python -m scripts.site.test_harness_map --render`.

The tree holds **270** support modules in **19** directories.
This page is a directory of what the harness already owns, not a tutorial — see
`docs/testing.md` for the design "why".

## tests/ (top level)

| Module | Purpose |
| --- | --- |
| `_admission_doubles` | Admission test doubles shared by the capacity, scaling and policy gates. |
| `_admission_hooks` | The admission doors, held open: a store insert that reports and parks on demand. |
| `_admission_policy` | One admitted waiver surface shared by the contract suites. |
| `_admission_runs` | Recursive-crawl admission/task doubles shared across orchestration tests. |
| `_api_harnesses` | API test harnesses shared across the api/ test modules. |
| `_app_factory` | The one way a test obtains the service's ASGI app: ``crawlutron_rest.main`` declares the global as ``FastAPI \| None`` (right for a module that may lack FastAPI), but a caller needs a real app, so the narrowing lives here once instead of… |
| `_app_harnesses` | The one builder every harness app derives from: the app-shape contract. |
| `_asgi_request` | The one ASGI Request builder the body-cap suites share: every test spelled the same scope and receive-closure, and the copies drifted (jscpd clone-pairs). |
| `_assertions` | DNS-resolver assertion helpers for the resolution and pinning tests. |
| `_ast_copy_probe` | Shared assertion that two parsed copies are mutation-isolated. |
| `_async_crawl_harness` | Shared fixtures for the service-level async-crawl runner suites. |
| `_async_harnesses` | Async harnesses: what an API test is handed, and the pooled-client rebind. |
| `_audit_cases` | Shared deployment-audit fixture cases for the core and CLI test modules. |
| `_breaker_park_helpers` | Helper for building crawl tasks in transport tests. |
| `_browser_double_surface` | The browser-double protocol surface census: production members vs fake members. |
| `_browser_doubles` | One browser object replacing the ten once-rebound private methods. |
| `_browser_home_helpers` | Shared source-inspection helpers for the browser-module home suites. |
| `_browser_page_doubles` | Browser-page doubles for the render phases. |
| `_browser_pool_doubles` | The resource lifecycle doubles: renderers that record or gate their closes. |
| `_browser_pool_helpers` | Shared cancellation-race scenario for the browser-pool test suites. |
| `_cache_fixtures` | Shared content-cache fixtures: scoped caches and watch doubles. |
| `_cffi_doubles` | cffi doubles: a recording session and a stream-shaped response. |
| `_chain_policies` | The one strategy-chain policy these crawl-side chain scenarios hand the chain. ``execute_crawl_chain`` takes a whole policy; every scenario needs the same three things -- a ladder, no-robots limits, no profile -- so it is written once. |
| `_ci_contract` | The shared CI-contract surface: paths, constants and config parsing (#476). |
| `_classification_sets` | Classification test data shared by the taxonomy and classification modules. |
| `_clocks` | The suite's one clock home (#843): every clock-like symbol lives here. |
| `_clone_funnel_detectors` | AST detectors behind the clone-funnel sweep. |
| `_clone_funnel_table` | The clone-funnel funnel table (FUNNELS rows) the sweep clones. |
| `_commit_gate_support` | Shared infrastructure for the commit-msg gate test suites. |
| `_concurrency_probe` | Shared in-process concurrency-bound probing for the sync-crawl and search doors. |
| `_cookie_helpers` | Shared cookie-slot cap helpers and legacy cookie-jar writer for tests. |
| `_cookie_retry_chain` | The one cookie-retry chain scenario the cffi-retry tests share. |
| `_coverage_contract` | Independent oracle and readers for every coverage-source consumer. |
| `_coverage_repo` | Shared real-repository helpers for coverage guard tests. |
| `_crawl_runners` | Crawl runners: payloads, pages, chains and strategy entry. |
| `_deadline_budget` | The asyncio.timeout spy shared by the transport deadline suites. |
| `_deferred_close_harnesses` | Reusable deferred-close doubles and loop drivers shared by runtime and transport rows. |
| `_delivery_gate_harness` | Shared rig for the delivery gate tests: scratch repositories, gh shims, and gate runs. |
| `_dependency_audit_reports` | The pip-audit report shape the dependency-audit suites share. |
| `_dependency_overrides` | Shared FastAPI dependency-override installs for the harness apps. |
| `_discovery_parse_counter` | Counts post-fetch discovery HTML parses through the monkeypatched seam. |
| `_dns_lock_scope` | Shared AST lock-scope helpers for the pinned_dns lock discipline tests. |
| `_door_imports` | Shared import-door offender builders for the invariant door rules. |
| `_double_fidelity` | Real-class fidelity for harness doubles: a double may not invent a member. |
| `_double_surface` | The member surface a double and its real class are read on. |
| `_duration_store_guard` | Degrade a corrupt pytest-split duration store to a named verdict, not a crash. pytest-split 0.11.0 reads the store at configure and catches only FileNotFoundError; the root conftest's hook runs first and quarantines anything it could not… |
| `_egress_harness` | Shared arrangement for the loopback egress-proxy tests: origins, dials, tunnels. |
| `_error_door_trees` | Every error door's production tree for the cross-door invariant gates. |
| `_error_requests` | Request scopes for REST handler tests: a real Starlette Request, no stand-ins. |
| `_explain_fixtures` | Stored-crawl fixtures shared by prospective and retrospective explain tests. |
| `_extract_admission_harness` | The shared document-admission harness: a gate a test can saturate, and named waits. |
| `_extract_stubs` | Parse stand-ins shared by the document-extraction bound tests. |
| `_extraction_helpers` | Test helpers for the extraction pipeline (post-cutover). |
| `_fetch_doubles` | The one import door for every fetch double (#314, 3.3): ``FetcherDouble`` is the primitive, ``make_fetch`` builds its result, and ``Route``/``PageData``/``PageMap`` are the input grammar. |
| `_fetch_outcome` | What one fetch produced, typed across the queue; a bare ``None`` reads as a worker that died, so the reason travels as a type and the success arm is the production result verbatim, never a copy. |
| `_fetcher_factories` | Sanctioned fetch fakes; definitions live in the sibling helper modules. |
| `_frontier_job_policy` | Shared frontier-window worker helpers. |
| `_frontier_window_harness` | Shared fixtures for the frontier head-window suites. |
| `_fuzz_corpus` | Deterministic corpora for the trust-boundary fuzz harnesses. |
| `_gate_script_harness` | Shared harness for the shell gate-script tests: hermetic env, script runner. |
| `_gh_cli_calls` | Shared recorder for fake ``gh`` command runners. |
| `_hook_surface` | The declared enforcement surface a config-level ``exclude`` must not hide (#1284). |
| `_host_assert` | Test-only host assertion: exact canonical-host membership, never substring. |
| `_host_policy_entry_table` | The host-policy entry-point table, declared beside the tests that check it. |
| `_host_policy_probes` | Shared refusal probes: denied settings/policy, recorders and the refused-result check. |
| `_hostile_url_matrix` | Shared hostile-URL matrix: every door sweeps the same hostile URL shapes. |
| `_html_form_probe` | Shared probes for the HTML form value tests: one control at a time. |
| `_http_fetch_doubles` | Shared HTTP fetch doubles for the transport edge tests. |
| `_http_recording_backend` | A recording httpcore backend for transport tests. |
| `_http_test_helpers` | Small served-app helpers (tracker/settings wiring) for HTTP-door tests. |
| `_image_contract` | Shared readers for the image build contract: the Dockerfile and the workflows that build it. |
| `_job_drivers` | Job-driver doubles: frontier and typed-state fakes for runner tests. |
| `_job_harnesses` | Job-runner test harness: stores, fake engine seams, and the job-state waits. |
| `_job_store_doubles` | Job-store doubles whose subscription precedes the first read. |
| `_job_store_seeding` | Seeded job-store fixture helpers for tests: rows, frontiers, snapshots. |
| `_jscpd_gate_helpers` | The duplication gate wrapper fails closed on thin scans. |
| `_json_nonfinite_cases` | Shared parametrization for the two JSON doors' non-finite refusal suites. |
| `_labels_fixtures` | Shared fixtures for the issue-label tagger suites: a manifest, a plan, and a `gh` stub. |
| `_lag_scheduling` | Loop-lag probe scripting, re-exported from the one clock home (#843). |
| `_lifespan_doubles` | Lifespan teardown doubles: observe each close and still release the pool. |
| `_lock_doubles` | Delegating lock doubles: observe one operation, inherit the rest. ``DelegatingLock`` is the forwarding tail written once, so a double overrides only the operation it watches instead of copying the surface and risking a gap that hides a… |
| `_lock_scope_walks` | Lock-scope detectors: no slow work lexically inside ``with self._lock:``. |
| `_log_payloads` | A log record's EMITTED payload: message plus the app's extra fields. |
| `_log_sink` | The one service-sink harness: attach the real JSONL sink into a temp path. |
| `_loop_liveness` | A liveness probe shared by the event-loop discipline tests. |
| `_manifest_contract` | Manifest and dependency derivation helpers moved out of _ci_contract.py to hold the file-size gate. |
| `_map_render_helpers` | Shared test-client helper for the map/render quota doors. |
| `_marker_scope_harness` | Shared subprocess collection harness for directory marker scope contracts. |
| `_mcp_wire_helpers` | MCP wire-shape helpers shared by the MCP test suites. |
| `_member_manifest` | Strict typed projection of a workspace member manifest. |
| `_metrics_budget_ledger` | Hermetic budget ledger for the metrics gates (#253). |
| `_metrics_rebind_harness` | Shared doubles and thread helpers for the metrics rebind and counter teardown suites. |
| `_model_validation_support` | Shared assertions for the typed-model validation suites. |
| `_mutation_probe_support` | Shared helpers for mutation probe tests. |
| `_numeric_surface` | Shared mechanics for the numeric request-surface gates (core service and SDK). |
| `_office_container_harnesses` | In-memory Office container builders shared by the extraction behavior tests. |
| `_office_cost` | Counted-work instrument for the office scan bounds. |
| `_office_zip_harnesses` | Synthetic zip preflight payloads and extract assertion helpers for office_zip tests. |
| `_overlap_probe` | Concurrency observation as one capability, not per-test machinery: the hand-rolled racy form is replaced by arrival/departure accounting and a deterministic rendezvous; a sequential regression fails on a bounded wait -- a failure, never a… |
| `_pin_helpers` | Shared helpers for pin freshness and bump tests. |
| `_policy_factories` | Crawl-policy defaults, and the one way a test should admit discovered links. |
| `_policy_file_cases` | Shared policy-file fixture text and writer for the policy-file tests. |
| `_policy_harnesses` | An app over the crawl and policy routers with stores the test owns. |
| `_pool_harnesses` | Adapt a zero-argument fake factory to the ``build(settings)`` builder contract. |
| `_probe_counters` | Timing-free trace work ledger: count safe-url Python line events; test frames untraced. 140*length+2048 bound (~1.2x measured 70-115 events/char) plus the 3*single growth check. |
| `_profile_doubles` | A request-profile double whose value set flips after its first resolution. |
| `_publication_harness` | Shared async-publication harness: envelopes, retirement executes, and runner drive. |
| `_quota_harness` | One keyed-service test client: a per-request register, key admin, and one browser. |
| `_ratchet` | The ratchet funnel: every budget gate supplies its own budgets, collector and prose, and gets back the work-list, not-exceeded/tight/deterministic assertions and a whole-tree proof -- written once, not five copies. ``Offender`` stays… |
| `_read_door_helpers` | Shared assertions and work-drivers for the read-door test modules. |
| `_recursive_harnesses` | Harnesses for driving ``run_recursive_crawl`` from a test: a dispatch test is about at most four of twenty keywords, so ``drive_recursive_crawl`` binds the uncontested defaults against production's own signature rather than restating it. |
| `_redaction_helpers` | Shared assertion helpers for redaction door and component test matrices. |
| `_redirect_walk_harness` | Shared single-hop scripted redirect walk for transport tests. |
| `_redirect_walker_helpers` | Shared doubles and walk runners for the RedirectWalker test modules. |
| `_release_git` | Hermetic git environment for release-script scratch repositories. |
| `_release_tags` | The release tag vocabulary, derived from the roster rather than hand-listed. |
| `_render_producer` | Call the ``/v1/render`` producer the way an endpoint test needs to; it is a plain coroutine, not a route, and every direct call spelled the same two arguments (default settings, a worker) next to the per-test payload. |
| `_resource_caps_harness` | The host pins and observation doors shared by the derived-cap test modules. |
| `_result_builders` | TypedDict/Unpack result builders for engine-result shapes. |
| `_result_equivalence` | Declared result projection for response-equivalence oracles. |
| `_result_store_fixture` | One pytest fixture factory: a store whose sync seeds may run on the event loop. |
| `_retention_sweep_support` | Shared helpers for retention sweep tests: store creation and job tombstoning. |
| `_robots_test_helpers` | Shared helpers for robots.txt rule loading tests. |
| `_rule_test_helpers` | Shared urljoin rule-test helpers on the declared support surface. |
| `_scheduler_doubles` | Scheduler doubles, and the one way a test should build or drive a scheduler. |
| `_sdk_call_matrix` | Declared SDK public-method call matrix: real clients over httpx.MockTransport. |
| `_sdk_coverage_bodies` | Shared request/response bodies, client factories and deadline assertions for the SDK client tests. |
| `_settings_readers_doors` | Exercise every settings-backed door with one held settings object. |
| `_settings_reset` | The test article for the settings seam: a store that re-reads the environment. |
| `_shard_selection` | One canonical order for the shard split, the randomized order for the run. pytest-randomly gives every process a different tie-break order; the node id is the identity every process agrees on. |
| `_sitemap_pipeline_harness` | Request-pipeline state builder shared by sitemap seed tests. |
| `_storage_helpers` | Shared helpers for storage tests that assert against the table's truth. |
| `_store_leak_hooks` | Per-test leak attribution for the store ledger (#1110). |
| `_store_leak_ledger` | The sqlite connection ledger: every connection a test opens, with its owner. |
| `_store_leak_session` | Nested-session harness for the end-to-end store-leak proofs (#1110). |
| `_subprocess_helpers` | Shared subprocess helpers to keep the call-site ratchet honest. |
| `_test_frames` | The one innermost-test-frame walk shared by the leak ledger and the DNS test double. |
| `_thread_fanout` | The N-way thread fan-out a concurrency test needs, written once: it starts and joins all threads and returns whatever raised, so several modules no longer each spell the same launch-and-join loops. |
| `_ticket_arch_review_gate` | The arch-review gate's runner and its verbatim board fixtures. |
| `_ticket_review_helpers` | Shared certification check for the ticket architecture review suites. |
| `_timing_harnesses` | Zero-wall instruments, re-exported from the one clock home (#843). |
| `_transport_doubles` | Transport-level test seams: a scripted httpx transport, and the genuine curl_cffi fetcher in an isolated spawned interpreter (in-process curl_cffi busy-spins the GIL). |
| `_typing_classifier` | The annotation classifier: which annotations carry an undeclared record or an ``Any``. |
| `_validation_error_helpers` | Shared pydantic validation-error assertions for the model bound tests. |
| `_validation_helpers` | Admit-or-None validation helpers for policy and model tests. |
| `_walk_assertions` | Detector assertions: bite once, fire once, stay clean. |
| `_walk_doors` | Shared door-walk primitives for the read and write gates. |
| `_walk_membership` | Membership checks: literals, models and vocabularies. |
| `_walk_primitives` | The test tree's one door onto the walk primitives, whose bodies live in ``scripts``. |
| `_walk_readers` | Call, assignment and function readers over one tree. |
| `_walk_resolution` | Callee and import resolution: names behind calls. |
| `_walk_surface` | The walk-primitives shim's declared surface, grouped by where each name lives. |
| `_walk_trees` | File-tree walks with exemptions and offender sweeps. |
| `_watch_harnesses` | The watches API over a test's own store: the real router with store and settings overridden, lived in its own module because both the endpoint suite and the store-offload guard need the same app. |
| `_webhook_doubles` | The webhook delivery path's HTTP answer, staged as a real httpx exchange: two files each stood a fake second-httpx in front of ``deliver_pinned_webhook``, so this patches the ``AsyncClient`` constructor to build a real client over… |
| `_worker_cap` | Cap xdist workers so a battery never takes the whole machine. |
| `_worker_doubles` | Worker dispatch: the two shapes ``call_worker`` accepts, and the lie it names -- five tests across two modules re-derived this contract with untyped stand-ins, so these are the same claims stated once on the real models. |
| `_workflow_documents` | Reading a workflow document: the one parser every CI enforcement check shares. |

## tests/_support/

| Module | Purpose |
| --- | --- |
| `_doors` | Shared arrange helpers and door symbols for kernel acceptance tests. |
| `_gate_factory` | Arrangement for kernel gate tests: an injectable clock, signal and gauges. |
| `_image_types` | Type definitions for image.py. |
| `_interleaving` | Seeded interleaving harness: pooled clients -> egress proxy -> job lifecycle -> throttle -> webhook/watch. |
| `_jscpd_report_types` | The jscpd report's shape, declared once: jscpd's JSON report is an external boundary whose key set the duplication gate depends on (``firstFile``/``secondFile``/ ``fragment``/``tokens``); a dropped key fails at the consumer instead of as… |

## tests/admission/

| Module | Purpose |
| --- | --- |
| `_task_scope_harness` | Shared doubles and scope helpers for the task-scope admission suites. |

## tests/api/

| Module | Purpose |
| --- | --- |
| `_asgi_base` | The ASGI endpoint base: client + base_url fixtures shared across API tests. |

## tests/ci/

| Module | Purpose |
| --- | --- |
| `_compose_differential` | Typed Docker Compose release oracle for the pre-interpolation volume differential (#2481). |
| `_compose_volume_docs` | Minimal compose-document fixtures shared by the volume parser tests (#2467). |
| `_egress_crawl` | The host-loopback crawl clients the runtime proof drives (#2285 split). |
| `_egress_duration` | Compose duration grammar for the egress health timing derivation (#2285). |
| `_egress_health` | Named states for the egress topology, decided without Docker and without a clock (#2285). |
| `_egress_lock` | One egress stack at a time: the lock path, the wait, and the refusal that names the holder. |
| `_egress_mounts` | Bind-mount directories for the egress test stack: scratch-hosted and container-writable. |
| `_release_doc_claims` | Derived workflow and script facts for the release rehearsal-spec claims. |

## tests/cli/

| Module | Purpose |
| --- | --- |
| `_cli_harness` | Shared hermetic httpx handlers for the CLI behavior suites. |
| `_contract_fixture` | The discovery documents a healthy service serves, plus the transport doors. |
| `_up_harness` | Shared doubles for the ``crawlutron up`` tests: scripted subprocess and spawn. |

## tests/config/

| Module | Purpose |
| --- | --- |
| `_bundle` | Shared rule plumbing for the typed config domain. |
| `_ci_config_rules` | Pre-commit and prepare-action rules over the typed CI config models. |
| `_ci_model` | Strict typed projections of .pre-commit-config.yaml and the prepare action. |
| `_model` | Strict typed projections of codecov.yml and pyproject.toml config tables. |
| `_policy` | Rule identities and findings for the typed config domain. |
| `_repo_config_rules` | Codecov and pyproject rules over the typed config models. |
| `_rules` | Registry assembling every typed config rule and the live config bundle. |
| `_script_model` | AST-derived facts for the scripts whose structure is a CI contract. |
| `_script_rules` | Script-structure rules over the AST-derived typed facts. |
| `_workflow_rules` | CI/release/packaging rules over the shared typed workflow model. |

## tests/delta/

| Module | Purpose |
| --- | --- |
| `_door_harness` | Shared delta door-test harness: stores, baseline seeding, and the removed-verdict assert. |

## tests/fuzz/

| Module | Purpose |
| --- | --- |
| `_edge_table` | The checked-in edge table: inputs a random draw almost never reaches. |

## tests/invariants/

| Module | Purpose |
| --- | --- |
| `_anonymous_walk` | The anonymous-surface walk: the served set, the HEAD fold, and the claim checks. |
| `_armed_detectors` | The hand-rolled detectors the arming audit must also sweep. |
| `_cache_walk_probe` | Probe helpers: a memoized walk's repeat call is served from the cache. |
| `_clock_family` | Clock-family primitives shared by the #843 invariant detectors. |
| `_coverage_floors` | Single measured source of the coverage floors (#1358). |
| `_declared_surface_keys` | Frozen literal keys for the declared-surface ratchet freeze gate. |
| `_declared_surface_ratchet` | Declared-surface surface ratchet table (counts-only rows). |
| `_doc_json_examples` | The fenced request-example gate: a live doc's JSON payload must validate. |
| `_doc_route_tables` | Finite parsers for the two human route tables; no regex, typed verdicts. |
| `_doc_source_scans` | The derived live-source walk the retired-vocabulary scans share. |
| `_doc_symbols` | App-symbol definitions for the doc-contract gates, shared from one support surface. |
| `_encoding_sets` | The encoding-name sets the decodable-header invariant reads. |
| `_env_knobs` | The environment-knob walk the documentation gates share. |
| `_explain_surface_ratchet` | Feature #781 surface ratchet rows for the explain doors and shared verdict seam. |
| `_facade_tables` | The facade knob-parity derivation owner: ONE OpenAPI-derived enumeration and the shared exclusion tables the three clause modules consume. |
| `_hook_roster_gate` | Shared roster-guard oracles for the pre-commit hook chain (#476 support surface). |
| `_layer_skips` | The layer gate's admission tables, split out to hold the 500-line ceiling. |
| `_lifecycle_census` | Detector core for the lifecycle census: the walk, the three detectors, and probe helpers. |
| `_lifecycle_door` | The lifecycle door plane: which paths are doors, and who consumes their cancel/shutdown. |
| `_lifecycle_retire` | The retire plane: raw cancels, status-plane bypasses, wait_for waits and door consumers. |
| `_mask_corpus` | One row per binding derivation the emit guard must follow, as data, never executed. |
| `_mypy_scope_helpers` | Helper for loading JSONC (JSON with comments) documents, plus the untyped-import census over mypy.ini. |
| `_parity_rows` | The parity exclusion tables' single home. ``test_rest_mcp_parity``, ``_facade_tables``, and ``test_facade_knob_parity`` import from here (three importers, one table) -- a test-to-test import of a shared production-adjacent constant is the… |
| `_path_sweep` | The shared sweep over python-bearing roots: one walk, one scope policy. |
| `_private_imports_walk` | The AST walk behind the private-imports gate: a reach resolves to an app name. getattr/setattr/delattr literals fold in; attrgetter and vars(x)["_priv"] stay the stated hole. |
| `_proof_paths` | Shared proof-site paths and tree scopes for the ownership invariant modules. |
| `_public_surface_helpers` | Helper for computing a module's owned public symbols. |
| `_readme_documents` | Tracked README/CONTRIBUTING roster (derived by filename) and the declared-needs table. |
| `_registry_machinery` | The property-registry machinery the registry detector modules share. |
| `_repair_generators` | Run each documented repair generator on copies, never against the live tree. |
| `_reset_helpers` | Helper for finding modules that hand-copy the reset_process_state/has_process_state pair. |
| `_route_layer_helpers` | Shared doors for the route-governance invariants: guards, handler auth, and app mounts. |
| `_schema_shape` | Type-identity helpers: one shape vocabulary shared by both pin clauses. |
| `_schema_shape_tables` | Shared derivation for the OpenAPI schema-shape gate: every component schema the served OpenAPI declares, projected against its SDK mirror. |
| `_seal_walk` | The one module-graph reach walk both layering seals run. ``_reachable`` (DFS over ``scripts.module_graph``'s edge map) and the sealed-vs- forbidden offender sweep live here so sibling seals cannot drift into divergent walks; each seal… |
| `_shared` | The helpers more than one themed invariant module needs. ``assert_trees_clean`` is the one tree-wide sweep every check depends on; ``_enclosing_*`` answer "what def encloses this node?"; function_defs opens scans. |
| `_store_receivers` | Receiver resolution vocabulary for the on-the-loop store detector. |
| `_surface_ratchet` | The public-surface ratchets the public-surface gates read. |
| `_surface_ratchet_extract` | Extract-package rows of the public-surface owner ratchet, split at the 500-line ceiling. |
| `_timing_surface` | The shared surface of the no-time-as-oracle gates (#1608). |
| `_webhook_url_doors` | Where a webhook credential can escape: the AST machinery behind the door rule. |

## tests/makefile/

| Module | Purpose |
| --- | --- |
| `_model` | The single typed projection of the Makefile, parsed once into strict objects. |
| `_policy` | Admitted policy surface for the Makefile contract suite. |
| `_rules` | Total rules over the typed Makefile model and the typed ci.yml model. |

## tests/mcp/

| Module | Purpose |
| --- | --- |
| `_tool_calls` | Shared keyed tools/call helpers for the MCP tool suites. |

## tests/release/

| Module | Purpose |
| --- | --- |
| `_fake_run` | A subprocess double that records release-script command construction. |
| `_image_doubles` | Shared doubles/helpers for image release tests. |
| `_image_health_doubles` | Shared doubles for the release image health-wait tests. |
| `_install_graph_doubles` | Run doubles and report fixtures shared by the install-graph wait suites. |
| `_pin_tree` | Shared release-manifest tree fixtures for the pin and metadata renderer tests. |
| `_recorded_runner` | A recording subprocess double shared by the release script test suites. |
| `_scratch_repo` | Real scratch git repositories for release roster tests, never the live tree. |
| `_script_loader` | Load release entrypoints as modules for behavioral tests. |
| `_script_run_harness` | Shared arrangement for release scripts wired to a FakeRun and a scratch root. |
| `_test_base` | Shared test utilities for release scripts. |
| `_verify_door` | Shared doubles for the published-roster verifier's behavioural tests. |
| `_verify_rows` | Shared reply builders for the published-roster verifier rows: one shape per verdict input. |

## tests/runtime/

| Module | Purpose |
| --- | --- |
| `_seam_sizing` | Shared RAM-sizing arrangement for the seam's kernel-parity tests. |

## tests/site/

| Module | Purpose |
| --- | --- |
| `_stub_generator` | A generator stub whose rendered page the registry tests control, standing in for a real renderer. |

## tests/storage/

| Module | Purpose |
| --- | --- |
| `_numeric_corruption` | Shared arrangements for the persisted-numeric corruption suites. |

## tests/transport/

| Module | Purpose |
| --- | --- |
| `_sitemap_xml_helpers` | Shared sitemap XML builders and routed fetcher for sitemap walk tests. |

## tests/workflows/

| Module | Purpose |
| --- | --- |
| `_admission` | One public construction protocol for every validated workflow model. |
| `_cache_keys` | Every actions/cache key on disk, admitted once and rendered without literal braces. |
| `_census` | Surface census: every workflow is governed, waivers are bounded. |
| `_ci_coverage_rules` | Coverage-job rules: the CI coverage job reports and enforces both floors. |
| `_ci_rules` | Typed rules for the ci.yml history/requirements contract. |
| `_codeql_rules` | Typed rules for the codeql workflow contract. |
| `_decision_catalog` | Decision registrations and their assertions, owned outside pytest collection. |
| `_door` | The run-tests door's effective argv, executed from its own script, and its marker selection. |
| `_facts` | Typed facts parsed once from a step's shell and expressions. |
| `_model` | The single typed projection of every workflow file on disk. |
| `_names` | Typed workflow primitives. |
| `_policy` | Admitted policy: constructing one IS admission against the live workflow tree. |
| `_publish_rules` | Publish doors: trusted-publish authentication and cache-free ancestry. |
| `_registry` | Typed decision registration. |
| `_rules` | Total rules over the typed workflow model; waivers are named and ratcheted. |
| `_scheduled_rules` | Typed rules for the nightly and weekly workflow contracts. |
| `_suite_reach` | Whether a CI step reaches pytest, resolved through the files that declare it. |
| `_triggers` | Trigger readers shared by the workflow rules: one spelling of a cron list (#2285). |
| `_workflow_rules` | Workflow-scoped rules and the registry that groups them. |

## tests/workflows/bites/

| Module | Purpose |
| --- | --- |
| `_assertions` | Shared assertion for the workflow rule bite tables. |
| `_workflow_fixture` | Shared workflow fixtures for the workflow bite suites. |
