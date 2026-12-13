# crawlutron-admit — resource-adaptive paced admission

One typed gate owns ramp, per-lane capacity, floors, leases, and liveness. A dispatch
loop asks the gate for work, gets a live grant with an allocation and a lease, does the
work, and releases the lease; when the machine is loaded the gate makes it wait instead of
oversubscribing. Weights, lanes, and the memory/CPU coupling are policy, so a caller never
hand-tunes a semaphore.

It is not a queue and it does not schedule work: there is no task store, no ordering, and
no work item anywhere in the package. Callers own what runs, in what order, and for how
long; the gate owns only *how much* may run at once.

## The door

```text
AdmissionGate(*, pacing, lanes, sensing, clock, signal,
              loop_lag=None, memory_budget=None, reserved=None)
AdmissionGate.admit(want) -> AsyncGenerator[Granted]     # async context manager

async with gate.admit(want) as granted:   # a live Granted, or AdmissionRefused
    granted.allocation.for_lane(LaneId.GENERAL)
    granted.lease          # committed; released when the body exits
```

Every seam is injected: `Clock` and `Signal` for time and wakeups, `Sensing` for resources,
`PacingPolicy` for ramp, and one `LaneSpec` per lane. `pacing`, `lanes`, `sensing`, `clock`
and `signal` are required keyword arguments; nothing is read from the environment or a
module global, which is what makes the gate deterministic under test.

Requests are all-lane and explicit, and an empty request is unrepresentable:

```python
from crawlutron_admit import Bytes, Cost, Count, LaneId, LaneSpec, MinAll, Want

want = Want.of(general=Count(2), heavy=Count(0))
want.total.value  # 2
want.lanes[LaneId.HEAVY].value  # 0

LaneSpec(ceiling=Count(8), cost=Cost(memory_bytes=Bytes(64_000_000)), scale_source=MinAll())
```

## Sensing is included

`crawlutron_admit.sensing` reads cgroup v2 then v1 for memory and CPU limits (falling back
to host RAM when no quota applies), probes event-loop lag as a saturation signal, and
exposes `MemoryGate`, `CpuGate`, `LoopLagProbe` and `ResourceGate`. Reads are
short-window cached because they happen on every tick; `reset_cache()`/`has_cache()`
exist so an adapter can see and clear that window.

The loop-lag probe is opt-in on the concrete gate: `ResourceGate(lag_probe_enabled=True)`
composes it, `start_lag_probe()` schedules it on the running loop, and `lag_ratio()`
(1.0 healthy, 0.0 at the hard lag threshold) is the multiplier `batch_scale_factor()`
and `http_scale_factor()` fold into every scale. A default gate never samples.

## Refusals

Two classes, and they are told apart by type:

- **Construction refusals are `ValueError`** and happen before any work. `Want` must be
  complete over `{GENERAL, HEAVY}` with a positive total (`ValueError: Want must request a
  positive total; there is no empty Want`), `Limits` requires `target <= hard`, `Sensing`
  must cover `{MEMORY, CPU}`, and a `Granted` with a zero allocation or no lease is
  unconstructible.
- **Door refusals are typed exceptions.** `AdmissionRefused` carries `.reason`, an
  `IdleReason`; the live set is `OVERSIZE` (the request can never fit the ceiling) and
  `STALE` (the gate has no live state to grant from). Parking under resource pressure
  happens inside the door and does not surface as a refusal — `errors.py` states that
  contract at the top of the module. `WrongGateError` is a lease released to a gate that
  did not grant it, `NestedAdmitError` is a second `admit` for the same gate inside a live
  lease body, and `ScopeRefused` is a task-scope violation.

## Two meanings of "admission"

- **URL admission** decides whether one URL may be fetched at all: scheme, host
  policy, SSRF address ranges, robots rules and credentials. It lives in
  `crawlutron.admission` inside `crawlutron-core` and answers the public
  `/v1/admit` wire door.
- **Resource admission (capacity)** decides whether one unit of work may run
  now: memory- and CPU-derived lane ceilings, leases and pacing. That is this
  package, `crawlutron-admit`; it never judges a URL.

The two planes share a word, not a job: a URL can be admitted and still wait for
capacity, and capacity can be free while a URL is refused.

## Where it sits

- Zero runtime dependencies and no imports from this workspace: a leaf that only reads
  cgroup files when a sensing probe asks it to.
- Imported by `crawlutron-core` (the resource gate the engine dispatches through) and
  `crawlutron-rest` (sweep task scope and grace).

## Install

`crawlutron-admit` is a workspace member; inside this repository install the workspace
rather than the wheel. Its public surface is `crawlutron_admit.__all__` (42 names) and the
package ships `py.typed`.

## License

MIT. See the repository's `LICENSE`.
