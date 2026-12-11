# Delivery speed: PR open to merge in five minutes

Owner priority (2026-12-07): the measure is the PR timeline, `createdAt` to
`mergedAt`, not how fast an agent feels. This page records the measured
baseline, the levers applied, and what is left.

## How it is measured

```bash
gh pr list --state merged --limit 20 --json number,createdAt,mergedAt
gh run view <run-id> --json jobs   # per-job startedAt/completedAt
gh api repos/O/R/actions/jobs/<job-id> --jq '.steps[] | "\(.name) \(.started_at) \(.completed_at)"'
```

The job table is the critical path; the PR timeline adds the human/agent
latency around it (merge step, rebases, waits).

## Baseline (2026-12-08)

Last 20 merged PRs, open to merge: median **12m01s** (snapshot
2026-12-08T04:36Z), fast tail 7-9 min, several outliers over an hour
(waiting, not CI). The number moves as PRs land; re-derive it with
`gh pr list --state merged --limit 20 --search "sort:merged-desc" --json number,createdAt,mergedAt`
- without the sort, `gh` returns the 20 most recently *created*, not merged.

Per-job breakdown of four representative runs:

| segment | #2109 | #2112 | #2113 | #2120 |
|---|---|---|---|---|
| PR open -> first job | 7s | 4s | 8s | 5s |
| battery (pytest) | 4m49s | 4m20s | 3m57s | 4m16s |
| coverage (starts after battery) | 1m12s | 1m09s | 1m21s | 1m19s |
| required aggregate | 3s | 4s | 3s | 2s |
| packaging / container image | 40s | 4m36s | 6m58s | 14m05s |
| last required check -> merged | 34s | 5m13s | 9m51s | 42s |

The three constants across every run: the battery is the longest gate, the
container build is a required check serialized *behind* the aggregate, and the
merge happens only after an agent notices green.

## Levers applied

1. **Packaging beside the gates.** The ruleset requires both packaging checks
   already, so `needs: [required]` on the packaging call only serialized the
   build. The aggregate now waits for packaging instead (required-check set
   unchanged).
2. **Image path filter.** The image build step runs only when a changed path
   reaches the build context, derived from the Dockerfile COPY sources plus
   `.dockerignore` and pinned by a test. The job still reports success either
   way, so the required check is never a skipped run.
3. **Cache writes from main pushes only.** GitHub's Actions cache is scoped per
   ref: a PR's entries are readable only by that PR and count against the 10 GB
   repository quota, so every PR export evicted main's cache. Measured spread
   of the same build on the same runner: 35s to 14m05s - cache hits versus
   evictions. PRs now restore and never write.
4. **Battery sharded four ways.** Duration-balanced from the duration store the
   battery itself measures: the shards restore ONE canonical store read-only and
   a single `durations` job unions their measurements and saves it on main pushes
   only, and nothing about it is committed. It uses pytest-split's `least_duration`
   algorithm, and the algorithm is load-bearing: the default chunks the
   collection order, and this suite randomizes order per run. Measured
   2026-12-10 over 11711 collected tests with a store from a full battery run:
   `least_duration` gave 2928/2928/2927/2928, with identical shard membership
   when the collection was reversed; `duration_based_chunks` gave
   [2187, 3721, 2486, 3317] and different membership reversed. The matrix size
   feeds `--splits` through `strategy.job-total`, so the count has one home.

### The duration store

The store is runtime truth: the battery run measures it, CI caches it, and
nothing in the tree mirrors it. Every shard restores the SAME canonical entry,
read-only, so the split sees one weighting; one `durations` job is the only
writer, and it unions the four shards' stores over the restored base and saves
`canonical-durations-<run>-<attempt>` on main pushes only. The coverage job
asserts the same property from the other side: the shards' JUnit union must be
exactly the collected suite, so an overlap or a gap in selection fails the run
instead of silently running some tests twice and others never. A run with a
cold cache splits tests evenly (pytest-split's average-duration fallback) and
self-heals as later runs restore the cached timings. No branch, local run, or
rebase needs to refresh anything.

## After (PR #2124's own run 47982381264, head 24e03d13)

Opened 03:54:00, all required checks green 03:59:04:

| segment | before (typical) | after |
|---|---|---|
| PR open -> first job | 5-8s | 5s |
| battery | 4m16-4m49 | 2m21-2m32 per shard, 4 shards |
| test-browser | 1m41-3m12 | 3m16 |
| container image | 40s-14m05, after the aggregate | 1m57, overlapped |
| coverage | 1m09-1m21 | 1m16 |
| required aggregate | 2-4s | 3s |
| **open -> required green** | **5m28-6m09** | **5m04** |

The battery is no longer the critical path; test-browser is (3m16), then the
coverage job (1m16). Two caveats on that run: every job paid a cold uv install
because the PR changes `uv.lock` (one-time), and the browser job hit its slow
tail.

## Merge latency, not just CI

Auto-merge (`gh pr merge <n> --squash --auto`) removes the "notice the green"
round trip, but in this repository it cannot finish the merge by itself: the
ruleset requires one approving review and a PR author cannot self-approve.
Verified: arming succeeds (`autoMergeRequest.mergeMethod: SQUASH` reads back)
while `mergeStateStatus` stays `BLOCKED` on the review requirement.

The delivery lane should therefore:

1. Arm auto-merge when the PR opens. It merges the instant every required
   check is green **and** a review exists.
2. Stay on the PR instead of ending the turn: `gh pr checks <n> --watch` (or a
   bounded poll), then admin-squash on green when the review requirement is
   bypassed, exactly as today.
3. Never re-poll a PR that has not moved a head SHA.

A second review identity (a machine user or GitHub App allowed to approve)
would let auto-merge complete unattended; that is an owner setup decision, not
a code change.

## Remaining gap to five minutes

After the levers, the measured path is browser (3m16) -> coverage (1m16) ->
aggregate (3s) -> merge. What would close the rest:

- Shrink the browser job (8 tests, each launching a real browser; the wall is
  the slowest test, so extra shards would not help) or let coverage start
  without it.
- Moving the coverage job's report-only uploads out of the required job
  (~20-40s).
- Per-manifest Docker mounts so a source edit reuses the dependency layer (the
  bind-mount variant was measured to still invalidate the cache).
- A larger runner class (paid) for the battery or the image build.
- A review identity that lets auto-merge complete without an admin bypass.

Nothing here weakens a gate: every required check still runs, every test still
runs exactly once, and no timeout was raised.
