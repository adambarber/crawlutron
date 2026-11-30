FIRST ACT: load `agent-onboarding`. Read this whole brief and issue #1590 (owner architectural review is in the body).

Workspace `/Users/adambarber/Projects/crawlutron/.hardstand/issue_task_scope`, branch `work/issue_task_scope`, base `origin/main` = `75314a17681b4d81854d099bc7ab7a3e510bb1e4` (verify live). Pinned ticket: #1590.

## Defect
`packages/crawlutron-admit/src/crawlutron_admit/task_scope.py:181-197`: `stop()` cancels, waits `grace`, raises `ScopeRefused` on timeout — but `finally` releases the registry slot while the task is still pending. `stop_now` (:171-179) has the same accounting shape. `__aexit__` releases the lease while a predecessor still runs, and `packages/core/src/crawlutron/service/job_runner.py:413-433` `resume_job` suppresses the refusal and starts a replacement, producing two live runners at limit 1.

## Required design (owner ruling)
Admission counts live work, not initiated cancellations.
1. A slot is released ONLY when the task is actually done. On the timeout path, keep the handle registered and keep the slot; do NOT `finally: release`.
2. `stop_now`: cancel; if the task is already done, claim+release; otherwise release through a done callback (exactly once, exception-safe) — never release synchronously over a pending task.
3. `__aexit__` must stop/join every still-registered handle before releasing the lease, so no predecessor outlives the scope.
4. `resume_job` must not start a runner while a predecessor handle for that job lives; propagate the typed refusal (retryable) instead of suppressing it into a duplicate.
5. Idempotency: a second `stop` on an already-stopped handle stays a no-op; a foreign handle still raises `ScopeRefused(TARGET_NOT_REGISTERED)`; registry release never underflows.

## Red-first tests
- Limit-1 cancellation-resistant probe: stop times out -> `registry.active` still 1, handle still tracked, second spawn refused; after the task completes, the slot frees.
- `stop_now` over a pending task: active count stays 1 until the task actually finishes.
- `__aexit__` with a timed-out predecessor: the lease is not released while the predecessor lives, and the successor is not admitted concurrently.
- `resume_job` under a live predecessor does not spawn a duplicate; after the predecessor completes it may resume.
- Underflow/idempotency matrix: double stop, double stop_now, foreign handle.
Record exact REDs in the commit body, re-derived from STAGED content (`git show :<path>`). Tests must be hang-safe (`asyncio.wait_for` bounds) and deterministic (no sleeps as synchronization).

## Walk-past mutants (scratch copies, `SCRATCH_IMPORT_OK` asserted, trees discarded)
(a) restore `finally: self._registry.release()` in `stop` -> the limit-1 accounting test REDs naming `task_scope.py`;
(b) make `stop_now` release synchronously again -> the pending-task test REDs;
(c) restore the `resume_job` suppression -> the duplicate-runner test REDs naming `job_runner.py`.
Each: diff printed, exact assertion line quoted, revert to green rc 0.

## Gates
Full randomized battery + BOTH coverage halves (global `--cov-fail-under=90` and `scripts.coverage_floor_gate`), ruff/format/basedpyright/mypy/jscpd/vulture/actionlint/lock/zizmor/pin-verify/workflow-input, module-graph byte-identical. Commit via `hardstand run issue_task_scope commit` fresh two-phase plan -> `--apply`. Quote the summary lines actually read. No `--no-verify`, skips, deselects, timeout raises.

STANDING LAWS: no magic comments; docstrings <=3 lines, comment runs <=2; files <=500 (split, never trim); no issue numbers in file/function names; down-only ratchets; one writer per workspace; never push; never write issues; the parent lands. Use WORKTREE-ABSOLUTE paths for every edit/write. One commit citing `#1590`. Final report under 250 words with a self-improvement review.
