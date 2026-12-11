# The gate helper entry point (`scripts/gate`)

`scripts/gate` is the one gate entry point every hook in
`.pre-commit-config.yaml` runs through. This file is the reference for the
design decisions that used to live in the helper's banner comment block.

## Why `scripts/gate` exists

All five hooks used to open with a verbatim copy of the same two-line
preamble:

```bash
bash -c 'cd "$(git rev-parse --show-toplevel)/docker/crawlutron" 2>/dev/null
|| cd "$(git rev-parse --show-toplevel)"; exec "$@"' gate
```

Five copies that had to be edited together, and nothing compared them, so the
gate unified one trigger (`*service_trigger`) and left five preambles. The
trigger could become a YAML anchor because its value is a plain string; the
preamble could not, because YAML has no string interpolation. It became a
committed file instead -- whose only decision, which root is the service, now
lives in one place.

## What stays in the entry

The entry still names two candidate paths for this file. That is irreducible:
the helper sits at `scripts/gate` here and at
`docker/crawlutron/scripts/gate` when the tree is vendored into a
monorepo (the legacy nested layout), and pre-commit always runs hooks with
the repository root as the working directory. One file cannot be named by one relative path in both
layouts, so the lookup cannot move into the helper. What moved into the helper
is everything that can move.

The dual-layout resolution is asserted by execution, not by substring-matching
the config: `tests/test_hook_contract.py` builds a synthetic repository in each
layout and requires the real entry string to run and resolve the right service
root.

## The missing-venv guard

The gate commands name the service's own pinned interpreter
(`.venv/bin/python -m ruff ...`) and are handed straight through. The one thing
worth saying out loud is what a missing venv looks like: `exec` on its own
reports "No such file or directory" and blames the gate command, which sends
the reader looking in the wrong file. The helper therefore checks for the
interpreter first and names the real toolchain source (pyproject.toml's dev
extra).

A gate that runs nothing confirms nothing: `exec "$@"` with an empty list is a
bash no-op, so a zero-argument call is a dropped hook command, not a valid run.
The helper fails such a call loudly.

## The fan-out wall

Every hook runs whole-tree through `scripts/gate_fanout.py`, which kills each gate
child at `GATE_FANOUT_WALL_SECONDS`. That default belongs here, at the door every
hook already runs through, and a caller's value still wins: the helper exports
`"${GATE_FANOUT_WALL_SECONDS:-420}"` after the interpreter guard, and the engine
reads the value per call with the same 420s fallback. The default is 420s because
the full battery runs 70-100s warm on a loaded host, so a 60s wall kills the work
it guards. A value that is not a number refuses with exit 2 naming the variable
before any child is spawned; the cleanup path treats it as unreadable, so a broken
wall never replaces a child's verdict with a traceback.

A local run fans out to every gate. A CI job runs exactly one hook in a fresh
status dir, so the engine detects `GITHUB_ACTIONS=true` (the literal GitHub
exports; any other value, including `false`, is not CI) and spawns only the
requesting hook; `GATE_FANOUT_DISPATCH=all|own` overrides that decision, and any
other value refuses with exit 2 rather than degrading to a full fan-out. An
own-scope run that cannot name its hook refuses the same way, instead of waiting
the wall for a child that was never spawned.

The value had been declared a second time in `hardstand.toml` and spread into
action `env` lists (#1956). That declaration made every `hardstand` command
refuse to load, and it made one value have two owners. Hardstand refuses such a
declaration itself, so the repo carries no test for it: the system that owns
the config is the proof, and a second owner fails at load, not in review.
