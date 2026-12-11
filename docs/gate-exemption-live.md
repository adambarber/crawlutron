# Gate-exemption live inventory

Derived from the live :class:`Rule` objects in ``tests/invariants/``. Nothing here is hand-typed; re-render with ``.venv/bin/python -m scripts.gen_gate_exemptions --render``.

## Live exemption inventory

### skip rows (path-keyed)
| Rule | skip path | kind | reason |
| --- | --- | --- | --- |
| `admission-uses-no-concrete-time-or-sleep` | `packages/crawlutron-admit/src/crawlutron_admit/sensing/cgroup_sense.py` | skip (path-keyed) | reason at call site |
| `admission-uses-no-concrete-time-or-sleep` | `packages/crawlutron-admit/src/crawlutron_admit/sensing/pressure_memory.py` | skip (path-keyed) | reason at call site |
| `readiness-slots-go-through-the-gate` | `packages/core/src/crawlutron/service/main_helpers.py` | skip (path-keyed) | reason at call site |
| `discovery-response` | `packages/core/src/crawlutron/transport/fetch_helpers.py` | skip (path-keyed) | reason at call site |
| `browser-doubles-import-only-through-the-door` | `tests/_browser_doubles.py` | skip (path-keyed) | reason at call site |
| `staged-transport-doubles-import-only-through-the-door` | `tests/_fetcher_factories.py` | skip (path-keyed) | reason at call site |
| `fetch-executors-reach-work-only-through-the-gate` | `packages/core/src/crawlutron/service/async_crawl_runner.py` | skip (path-keyed) | reason at call site |
| `fetch-executors-reach-work-only-through-the-gate` | `packages/core/src/crawlutron/service/job_runner.py` | skip (path-keyed) | reason at call site |
| `fetch-executors-reach-work-only-through-the-gate` | `packages/core/src/crawlutron/service/watch_sweep.py` | skip (path-keyed) | reason at call site |
| `handle-minting-is-single-sourced` | `packages/core/src/crawlutron/storage/ids.py` | skip (path-keyed) | reason at call site |
| `models-and-vocabulary-import-nothing-above` | `packages/core/src/crawlutron/models/crawl_policy.py` | skip (path-keyed) | reason at call site |
| `models-and-vocabulary-import-nothing-above` | `packages/core/src/crawlutron/models/crawl_policy_vocabulary.py` | skip (path-keyed) | reason at call site |
| `models-and-vocabulary-import-nothing-above` | `packages/core/src/crawlutron/models/crawl_request.py` | skip (path-keyed) | reason at call site |
| `models-and-vocabulary-import-nothing-above` | `packages/core/src/crawlutron/models/credential.py` | skip (path-keyed) | reason at call site |
| `models-and-vocabulary-import-nothing-above` | `packages/core/src/crawlutron/models/fetch_validators.py` | skip (path-keyed) | reason at call site |
| `egress-only-through-fetchers` | `packages/sdk/src/crawlutron_sdk/client.py` | skip (path-keyed) | reason at call site |
| `egress-only-through-fetchers` | `packages/sdk/src/crawlutron_sdk/wire.py` | skip (path-keyed) | reason at call site |
| `settings-only-at-or-above-service-layer` | `packages/core/src/crawlutron/config/settings_cache.py` | skip (path-keyed) | reason at call site |
| `settings-only-at-or-above-service-layer` | `packages/core/src/crawlutron/search/providers_api.py` | skip (path-keyed) | reason at call site |
| `settings-only-at-or-above-service-layer` | `packages/core/src/crawlutron/transport/browser.py` | skip (path-keyed) | reason at call site |
| `settings-only-at-or-above-service-layer` | `packages/core/src/crawlutron/transport/browser_pool.py` | skip (path-keyed) | reason at call site |
| `settings-only-at-or-above-service-layer` | `packages/core/src/crawlutron/transport/content_pipeline.py` | skip (path-keyed) | reason at call site |
| `settings-only-at-or-above-service-layer` | `packages/core/src/crawlutron/transport/http.py` | skip (path-keyed) | reason at call site |
| `settings-only-at-or-above-service-layer` | `packages/core/src/crawlutron/transport/http_response.py` | skip (path-keyed) | reason at call site |
| `thread-pool-executor-only-in-pool` | `packages/core/src/crawlutron/storage/coordination_store.py` | skip (path-keyed) | reason at call site |
| `thread-pool-executor-only-in-pool` | `packages/core/src/crawlutron/transport/document.py` | skip (path-keyed) | reason at call site |
| `thread-pool-executor-only-in-pool` | `packages/core/src/crawlutron/transport/pinned_dns.py` | skip (path-keyed) | reason at call site |
| `thread-pool-executor-only-in-pool` | `packages/rest/src/crawlutron_rest/main.py` | skip (path-keyed) | reason at call site |
| `module-level-mutable-containers-register-process-state` | `packages/core/src/crawlutron/transport/robots.py` | skip (path-keyed) | reason at call site |
| `module-level-mutable-containers-register-process-state` | `packages/crawlutron-admit/src/crawlutron_admit/sensing/cgroup_sense.py` | skip (path-keyed) | reason at call site |
| `reset-shaped-state-is-registered` | `packages/crawlutron-admit/src/crawlutron_admit/sensing/cgroup_sense.py` | skip (path-keyed) | reason at call site |
| `batch-dedup-keys-on-admitted-identity` | `packages/crawlutron-admit/src/crawlutron_admit/gate_decisions.py` | skip (path-keyed) | reason at call site |
| `job-frontier-growth-only-uses-funnel` | `packages/core/src/crawlutron/admission/admission.py` | skip (path-keyed) | reason at call site |
| `shared-admission-filter-set-has-no-twin-list` | `packages/core/src/crawlutron/admission/admission_links.py` | skip (path-keyed) | reason at call site |

### excludes rows (basename-keyed)
| Rule | exclude basename | kind | reason |
| --- | --- | --- | --- |
| `extraction-text-normalization` | `discovery.py` | excludes (basename-keyed) | reason at call site |
| `local-html-input-cap` | `bounded_io.py` | excludes (basename-keyed) | reason at call site |
| `decompress-bypass` | `decompression.py` | excludes (basename-keyed) | reason at call site |
| `decompress-bypass` | `pdf_pass.py` | excludes (basename-keyed) | reason at call site |
| `fetch-fakes-come-from-the-sanctioned-builder` | `_fetch_doubles.py` | excludes (basename-keyed) | reason at call site |
| `js-endpoints-filter-is-not-reinlined` | `validation.py` | excludes (basename-keyed) | reason at call site |
| `url-returning-helpers-require-host-policy` | `dispatch.py` | excludes (basename-keyed) | reason at call site |
| `no-hand-rolled-error-envelopes` | `error_rendering.py` | excludes (basename-keyed) | reason at call site |
| `no-hand-rolled-error-envelopes` | `exceptions.py` | excludes (basename-keyed) | reason at call site |
| `cache-envelope-is-built-by-one-owner` | `content_cache.py` | excludes (basename-keyed) | reason at call site |
| `pool-exhaustion-catch-sites-are-sanctioned` | `render_endpoint.py` | excludes (basename-keyed) | reason at call site |

### scope declarations
| Rule | scope status | kind | reason |
| --- | --- | --- | --- |
| `admission-imports-no-crawlutron` | scope=declares surface | scope declaration | — |
| `admission-uses-no-concrete-time-or-sleep` | scope=declares surface | scope declaration | — |
| `allow-on-loop-read-called-in-its-sanctioned-test-only` | scope=declares surface | scope declaration | — |
| `browser-doubles-import-only-through-the-door` | scope=declares surface | scope declaration | — |
| `fetch-fakes-come-from-the-sanctioned-builder` | scope=declares surface | scope declaration | — |
| `tests-use-the-sanctioned-poller` | scope=declares surface | scope declaration | — |
| `direct-dial-ratchet` | scope=declares surface | scope declaration | — |
| `fetch-doubles-import-only-through-the-door` | scope=declares surface | scope declaration | — |
| `fetch-doubles-door-surface-is-exactly-the-two-constructions` | scope=declares surface | scope declaration | — |
| `staged-transport-doubles-import-only-through-the-door` | scope=declares surface | scope declaration | — |
| `gauge-state-is-retired` | scope=declares surface | scope declaration | — |
| `models-and-vocabulary-import-nothing-above` | scope=declares surface | scope declaration | — |
| `fastapi-importable-only-in-rest` | scope=declares surface | scope declaration | — |
| `egress-only-through-fetchers` | scope=declares surface | scope declaration | — |
| `settings-only-at-or-above-service-layer` | scope=declares surface | scope declaration | — |
| `uuid4-only-in-storage-ids` | scope=declares surface | scope declaration | — |
| `write-mode-open-only-via-atomic-write` | scope=declares surface | scope declaration | — |
| `thread-pool-executor-only-in-pool` | scope=declares surface | scope declaration | — |
| `subprocess-only-at-sanctioned-sites` | scope=declares surface | scope declaration | — |
| `module-level-mutable-containers-register-process-state` | scope=declares surface | scope declaration | — |
| `mechanism-sleeps-carry-the-marker` | scope=declares surface | scope declaration | — |
| `tests-wait-out-no-fixed-sleep` | scope=declares surface | scope declaration | — |
| `real-sleeps-markers-stay-live` | scope=declares surface | scope declaration | — |
| `tests-assert-no-elapsed-time` | scope=declares surface | scope declaration | — |
| `tests-decide-nothing-on-a-timeout` | scope=declares surface | scope declaration | — |
| `no-sync-body-decode-on-the-loop` | scope=declares surface | scope declaration | — |
| `poisoned-flag-single-homed` | scope=declares surface | scope declaration | — |
| `the-suite-imports-only-public-app-names` | scope=declares surface | scope declaration | — |
| `scripts-reach-app-through-public-names` | scope=declares surface | scope declaration | — |
| `the-harness-resets-module-state-through-a-public-door` | scope=declares surface | scope declaration | — |
| `storage-reads-funnel-through-the-read-door` | scope=declares surface | scope declaration | — |
| `no-quadratic-regex-shape-admits-backtracking` | scope=declares surface | scope declaration | — |
| `every-literal-cap-is-derived-configured-or-a-safety-bound` | scope=declares surface | scope declaration | — |
| `result-builders-import-only-through-the-door` | scope=declares surface | scope declaration | — |
| `result-builders-door-surface-is-exactly-the-one-builder` | scope=declares surface | scope declaration | — |
| `no-hand-rolled-error-envelopes` | scope=declares surface | scope declaration | — |
| `no-generic-classification-string-in-broad-except` | scope=declares surface | scope declaration | — |
| `no-unbound-io-wait-loop` | scope=declares surface | scope declaration | — |
| `no-raw-exception-text-in-result-error-field` | scope=declares surface | scope declaration | — |
| `no-raw-exception-text-in-tool-result` | scope=declares surface | scope declaration | — |
| `scripts-do-not-import-the-test-tree` | scope=declares surface | scope declaration | — |
| `orchestration-leaves-admission-decisions-to-the-kernel` | scope=declares surface | scope declaration | — |
| `store-doubles-import-only-through-the-door` | scope=declares surface | scope declaration | — |
| `suite-waits-are-bounded` | scope=declares surface | scope declaration | — |
| `the-suite-imports-shared-test-helpers-from-the-support-surface` | scope=declares surface | scope declaration | — |
| `ddl-is-confined-to-the-migrations-package` | scope=declares surface | scope declaration | — |
| `tests-define-no-local-clocks` | scope=declares surface | scope declaration | — |
| `every-test-function-is-one-pytest-can-collect` | scope=declares surface | scope declaration | — |
| `every-pytest-marker-is-registered` | scope=declares surface | scope declaration | — |
| `test-doubles-route-the-failed-result` | scope=declares surface | scope declaration | — |
| `scheduler-doubles-bind-failed-result` | scope=declares surface | scope declaration | — |
| `tests-do-not-mutate-app` | scope=declares surface | scope declaration | — |
| `review-support-is-test-only` | scope=declares surface | scope declaration | — |
| `test-helpers-imported-by-package-path` | scope=declares surface | scope declaration | — |
| `vocabulary-primitives-are-referenced` | scope=declares surface | scope declaration | — |
| `vocabulary-imports-name-a-topic` | scope=declares surface | scope declaration | — |
| `normalize-or-none-is-not-reinlined` | scope=declares surface | scope declaration | — |
| `storage-writes-funnel-through-the-write-door` | scope=declares surface | scope declaration | — |

### ADMITTED_NARROWING entries
| Rule | walked / claimed | kind | reason |
| --- | --- | --- | --- |
| `fetch-fakes-come-from-the-sanctioned-builder` | 1103 walked of 1104 claimed | admitted narrowing | the sanctioned fetch-double implementations are excluded from the walk; the rule governs the tests home minus those sanctioned files |
| `no-hand-rolled-error-envelopes` | 467 walked of 469 claimed | admitted narrowing | sanctioned envelope modules are excluded from the error-door walk; the rule governs the error-door surface minus those sanctioned files |
| `storage-reads-funnel-through-the-read-door` | 428 walked of 460 claimed | admitted narrowing | migrations and sanctioned wrappers are excluded from the read-door walk; the rule governs the app surface minus those sanctioned files |
| `storage-writes-funnel-through-the-write-door` | 428 walked of 460 claimed | admitted narrowing | migrations and sanctioned wrappers are excluded from the write-door walk; the rule governs the app surface minus those sanctioned files |

Detector-internal filename gates are not declarative on :class:`Rule` (they live inside detector call bodies), so they are not enumerated here.
