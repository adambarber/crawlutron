# Generated documents and lane doctrine: two problems that cost repeated cycles

Owner directive 2026-12-04: *"Fix the doc issue, so it stops blocking merges. How many
times has that happened now? Too many. I don't want to keep wasting time, doing the same
work, over and over."*

## Problem 1 — generated documents conflicted on every delivery cycle

`docs/gate-exemption-live.md` and `docs/module-graph.md` are rendered from live objects
(`Rule` declarations; the import graph). Every landing shifts their contents, so every
rebase rewrote them and every rebase conflicted. Six delivery cycles in one night each
spent a hand done on the same mechanical regeneration, at the wrong moment — after the
rebase, when the counts had already moved.

### The fix: regenerate before the gates, not during a merge

`scripts/fix_generated_docs_hook.py` renders both documents **in-process** and reports
which had drifted. A `generated-docs` pre-commit hook runs it before every other gate, so
a stale render is repaired before it can red the battery.

Two rejected approaches, and why:

| approach | why rejected |
|---|---|
| a git merge driver (`.gitattributes merge=`) | the driver runs, exits 0, and git keeps the *ours* side; `%A` is a temp path and the workspace file is not what git reads. Proven by probe: staged content still held the branch edit after a successful driver run. |
| a shell wrapper calling the generators as subprocesses | two `subprocess` call sites added to a **down-only** ratchet pinned at 49. The in-process render is the same computation with zero sites. |

### Measurement

| check | result |
|---|---|
| plant a stale row, run the hook | exit 1, `generated documents regenerated: docs/gate-exemption-live.md` |
| is the doc restored? | yes — byte-identical to before the plant |
| whole gate chain | 13/13 Passed |

## Problem 2 — no subagent had ever loaded the project doctrine

The repository-root agents file is gitignored: it holds internal process and must not enter
the repository. `hardstand up` builds a worktree from the branch, so a gitignored file is
never copied.

**Measured: 0 of 70 `.hardstand/` worktrees contained the doctrine file.**

Every subagent therefore ran with zero project doctrine. Every owner ruling, gate law and
defect provenance written into that file reached the parent session and nothing else. The
instructions a lane received came only from its dispatch prompt — which is exactly why the
same laws had to be retyped into briefs and were still missed.

### The fix: a relative symlink, created by the workspace setup

```toml
[[setup]]
name = "link-agents-doctrine"
run = "ln -sfn ../../AGENTS.md AGENTS.md"
```

A **relative** symlink, so an edit to the doctrine reaches every worktree at once and no
copy can drift. It is invisible to `git status` because the target is gitignored. All 69
existing worktrees were linked retroactively and verified by resolving one through the
link to the parent file.

### Why not commit it

The owner ruling stands: the doctrine carries internal operating detail and stays out of
the repository. `AGENTS.md.example` remains the public template.

## Discovery rules this relies on (OpenCode 2)

From the OpenCode 2 instructions documentation:

- The repository-root agents file is discovered **from the workspace directory upward** to
  home or the project root — a worktree elsewhere never sees the parent's copy. That is the
  bug.
- `.gitignore` has no bearing on discovery; only location does.
- An edit to a loaded doctrine file applies at the next model request.
- `instructions = [...]` resolves relative entries from the workspace up to the project
  root, so a path outside that range never matches — a symlink at the workspace root is
  the only reliable form.
