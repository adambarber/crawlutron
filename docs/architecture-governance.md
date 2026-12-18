# Governance architecture

crawlutron's safety rules are not conventions enforced by review; they are
live, executable invariants that arm, bite, and are audited for staleness.
This page documents the rule framework, the bite-proof discipline, the
pre-commit hook chain, and the invariant suite — each grounded in the live
tree.

## Rule framework (tests/invariants/, tests/rules)

Every rule is declared as a `Rule` whose detector body keys on names the app
tree defines, plus a proof thunk that must fire. The suite derives every
declared rule from the tree itself (not a hand-maintained module list), so a
left-out module is a rule nothing audits
`declared_rules` (`tests/invariants/test_rule_arming.py:62-78`). Hand-rolled
detectors registered outside any `Rule(...)` are audited too
`hand_rolled_armings` (`test_rule_arming.py:112-126`).

## Bite-proof discipline

A rule that matches nothing reports green forever, so every rule must prove
it bites: `test_every_rule_bites` (`test_rule_arming.py:247`) executes
every rule's `check_bites()` proof thunk and requires it to fire, naming its
marker; the sweep found at least 80 rules (`test_rule_arming.py:254`). The
arm audit (`test_rule_arming.py:262-269`,
`test_every_rule_is_still_armed_on_a_name_the_app_tree_has`) fails on any
rule keyed on a private name the app tree no longer defines — a renamed-away
detector is the disarmed state, and planting one is how the bite is
demonstrated (`test_rule_arming.py:152-168`, `:171-187`).

Factored spellings are audited by value, not variable name: a rule holding a
module constant is armed on the constant's value
(`test_rule_arming.py:190-199`). Private (underscore) spellings the detector
compares against are collected and checked against `app_names()`
`_private_keys` (`test_rule_arming.py:85-96`); `missing_armings` (`test_rule_arming.py:128-145`).

## Pre-commit hook chain (.pre-commit-config.yaml)

All gates run whole-tree through `scripts/gate_fanout.py`, which starts a gate
child for every gate and lets each hook wait only on its own child, so wall
time is the slowest gate, not the sum; each child is hard-killed at the door's
wall (`GATE_FANOUT_WALL_SECONDS`, 420 s by default, read per call). A local run
fans out to every gate; a CI job (`GITHUB_ACTIONS` set) spawns only the hook it
asked for, because it runs one hook in a fresh status dir. The declared hooks
(hooks: `ruff`, `ruff-format`, `basedpyright`, `jscpd`, `mypy`, `vulture`,
`commit-citation`, `battery`):

- `ruff check crawlutron tests scripts` — whole-tree style/safety lint; inline `noqa` is banned by project rule (hook: `ruff`).
- `ruff format --check crawlutron tests scripts` — formatter as a gate; `check` reports drift instead of rewriting (hook: `ruff-format`).
- `basedpyright` whole tree — zero annotation lies; fails close (hook: `basedpyright`).
- `jscpd` at 2 lines / 30 tokens, threshold 0 — zero copy/clone tolerance, no exemption path (hook: `jscpd`).
- `mypy` — `mypy.ini`'s `files` is the scope (hook: `mypy`).
- `vulture` dead code, min-confidence 90, zero tolerance, no ignore-names/excludes/whitelist (hook: `vulture`).
- `commit-citation` (commit-msg) — every commit message cites an issue, carries no `Co-authored-by:` trailer, and is not authored by a probe identity (`example.invalid`/`example.test`) (hook: `commit-citation`).
- `battery` — the full randomized test suite as commit admission control; exactly ONE pytest child runs at pre-commit and it covers the whole collected suite (hook: `battery`).

## Coverage: enforced in CI

The codecov badge is informational. The CI `coverage` job consumes the data the
battery, real-pbkdf2 and test-browser jobs upload, censuses it against the
promised downloads (`scripts.coverage_census` refuses a missing shard, an
unpromised file, or a guard it does not know), combines it, and runs both
`scripts.coverage_gate` (96.2% overall floor) and `scripts.coverage_floor_gate`
(per-package floors) from `coverage-floors.json`, which ratchet up only. A breach
fails the job and therefore the Required quality gate. The pre-push stage checks
no coverage, so a rebase invalidates no clearance. Coverage is a gate, not the
safety boundary; the boundary stays the invariant suite and the fail-closed
SSRF/auth guards.

## Migration coverage is measured (#1785)

Yoyo names each migration module after its absolute path, so a package-name source
never matched one and migrations measured 0% while reading like unexecuted code.
`[tool.coverage.run].source` now carries the migration dir, derived from the uv
members by `scripts/coverage_source_pkgs.py` and pinned by a config rule. The same
helper's `--cov-args` mode prints the derived argv (every `source_pkgs` entry plus
every live migration directory) for the run-tests door, `make coverage-report`
and the documented manual command, so a new migration directory reaches every
consumer without a hand-copied flag list.
`tests/invariants/test_migration_coverage_measured.py` holds the line: an applied
migration reports its real lines, a partly-applied one reports a value strictly
between 0 and 100, and a migration the run never applied still reports 0%.
