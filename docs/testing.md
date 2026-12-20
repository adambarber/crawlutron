# Testing design notes

Notes on the test suite's structural decisions — the "why" behind a harness,
so the code next to a decision can stay short.

## Transport doubles

`tests/_transport_doubles.py` provides the two transport boundaries the
fetchers cross: an HTTP path and a cffi path.

**The HTTP path is replaced, not imitated.** The client is a real
`httpx.AsyncClient` over `httpx.MockTransport`, and responses are real
`httpx.Response` objects carrying a real async body stream — so the fetcher's
own call (`async with client.stream(...) as response: async for chunk in
response.aiter_raw()`) is production code with the production timeout and
redirect chain. The double this replaced had a plain `dict` for headers (no
case-insensitive lookup, no duplicates) and a `stream()` that returned a
response instead of an async context manager; neither could break when the
fetcher changed how it reads a response, which is the only thing a transport
double is for. A scripted response beyond the list raises `IndexError` rather
than repeating an answer, because a fetch that asked for more hops than the
script has is a fact about the test.

**The cffi path runs a real spawned interpreter.** In-process curl_cffi
busy-spins the GIL under fast sleeps and wedges the suite, so the genuine
fetcher runs in a child process with a hard join (`real_cffi` marker /
`conftest.stub_cffi_fetcher`). `real_cffi_fetch_outcome` owns the child, the
queue, the join, the terminate; `join_or_kill` is the hang guard every
spawned test needs (a bare `join(timeout)` returns and the wedged child keeps
running). The child inherits the parent's environment, so loopback targets
set `CRAWLUTRON_ALLOW_PRIVATE_TARGETS=1` in the parent and undo it in
`monkeypatch`.

**"Spawned" is a harness decision, not a platform default.** The default
start method is `fork` on Linux and `spawn` on macOS. A fork child copies the
patched stubs and zeroed `time.sleep`, so isolation silently did not happen
on fork platforms until `isolated_process` named the start method — the one
place that decision lives. It builds a `BaseProcess` (`spawn` returns
`SpawnProcess`, a sibling of `multiprocessing.Process`) and `isolated_queue`
agrees on the multiprocessing context.

## Waiting

The suite replaces wall-clock sleeps with zero-duration events or injected
clocks (see `conftest.fast_sleeps`); tests that genuinely wait poll a
predicate off-loop or off-process rather than sleeping.

## Release smoke seam contract

The release smoke suite drives production through four sanctioned seams only: the
process boundary `image_smoke._run`, the clock `image_smoke._now`/`_pause` scripted by
`tests._clocks.Timeline`, the disk fixture root `tmp_path`, and the owning Dockerfile
path `image.dockerfile_path` (the public `image_health.curl_probe_argv` is the one curl
argv door). Every other reach stays inside the modules under test.

## Known flaky families (open)

A flake that cannot be reproduced is parked here as OPEN, never masked: no
retry, no raised timeout, no skip, no invented test. Window: the `#2017`
census — the 2026-12-06 codecov flake reports plus the latent shapes hunted in
the same families.

- **Egress-proof cross-process poll — NOT REPRODUCED.** The proof has to
  observe another process's sockets: the unraisable-teardown `ResourceWarning`
  surfaces at interpreter exit, and no in-process event exists for a poll to
  wait on. Concurrent writers surface it differently because every xdist worker
  is its own interpreter, so the exit noise lands on a worker other than the one
  that opened the socket. Conditions of the attempt: the `work/issue_flake_fixes`
  lane (2026-12-06) could not build an in-process event that discriminates, so
  the family stays parked.
- **Leaked-connections gc/identity detector — NOT REPRODUCED.** The discriminator
  exists (`tests/invariants/test_no_leaked_store_connections.py`: the
  `_sites_still_alive` identity walk and the app-teardown assertion) but no red
  was produced, so it cannot be trusted until it has killed a real mutant. GC
  finalization is per-process, so concurrent lanes move the moment a leak
  finalizes and a different invariant test reds each run. Conditions of the
  attempt: same lane and window; no mutant red was produced, so the
  discriminator stays untrusted.

## Why this doc exists

The engineering notes behind a test decision live here. Module docstrings
stay short and point at this doc; a decision's *rationale* belongs in one
place a reviewer can read, not re-derived at every use site.