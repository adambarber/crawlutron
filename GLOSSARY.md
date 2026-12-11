# Glossary

The words this repository uses in its own documents, defined once so a reader
does not have to infer them from context. Terms are grouped by where they live;
each entry names the thing it describes, not a metaphor for it.

## Service and crawling

- **caller** — whoever a request is made for: an anonymous visitor, an API-key
  holder, or the operator. Every route resolves one before doing work.
- **frontier** — the queue of URLs still to visit during a crawl. The service
  is stateless: callers own frontier queueing, dedupe and persistence.
- **job** — one crawl or render request with its own lifecycle (pending,
  running, paused, completed, failed, cancelled) and its own stored result.
  Completed, failed and cancelled are terminal; paused is not.
- **watch** — a registered URL that is revalidated on a schedule instead of
  being crawled once.
- **policy** (site policy) — the per-host rules a crawl obeys: robots rules,
  rate limits, block/allow decisions, and credentials scoped to an origin.
- **admission** (URL admission) — the chokepoint that decides whether a URL is
  allowed at all: normalization, SSRF/egress checks, and host policy. Lives in
  `packages/safe-url/`.
- **terminal classification** — the outcome a fetch reports when nothing more
  will be tried (a block, a refusal, a denial). It is reported, never worked
  around.

## Admission library (the scheduler)

- **gate** (`AdmissionGate`) — the fair, bounded resource gate a caller enters
  to be granted capacity. Its decision core is pure; time and events arrive
  through injected seams.
- **lease** (`Lease`) — the reservation a grant commits, reached through
  `granted.lease`. It records which gate issued it and is released exactly once
  (release is idempotent).
- **kernel** (`crawlutron_admit`) — the pure decision core: values, policy,
  gate decisions, and protocols for the seams it is handed.
- **seam** (`seams.py`) — an injected boundary (`Clock`, `Signal`) the kernel
  declares as a Protocol and the host supplies a concrete implementation for.
- **sensing** (`sensing/**`) — host adapters that read the machine (cgroup
  memory, pressure) or own cache TTLs. They are exempt from the no-concrete-
  time rule because they are not decision surfaces.

## Development and gates

- **gate** (quality gate) — a check that must pass before a commit lands:
  `ruff`, `ruff-format`, `basedpyright`, `jscpd`, `mypy`, `vulture`, the
  citation check and the test battery. They are declared once in
  `.pre-commit-config.yaml`.
- **fan-out** (`scripts/gate_fanout.py`) — starts every gate child at once and
  lets each hook wait only on its own child, so wall time is the slowest gate,
  not the sum. Each child is killed at the door's wall.
- **battery** — the whole randomized pytest suite, run as one pre-commit gate.
- **hermetic** — a test run that touches no real network. `tests/network_guard.py`
  refuses a dial to a real host.
- **marker** — the pytest label on a test (`browser`, `slow`, `real_pbkdf2`,
  `structural`). The default run deselects `browser`, `slow` and `real_pbkdf2`.
- **ratchet** — a measured count that may only move down. Budgets and floors are
  ratchets; a raise lands only with the work that earns it.
- **invariant suite** (`tests/invariants/`) — structural checks on the source
  tree (file size, private imports, surface contracts) rather than runtime
  behavior.
- **workspace member** — one package or app under `packages/*` or `apps/*`,
  installed from `uv.lock`. Scope lists derive from the members, never from a
  hand-typed path list.

## Delivery

- **hardstand** — the workspace tool that gives a lane its own git worktree on
  a `work/*` branch. Every implementation lane runs inside one.
- **lane** — one dispatched agent's arc: implementation, adversarial review,
  fix round, re-review.
- **green** / **red** — a gate or test that passes / fails. A red is a design
  signal, never noise to retry away.
