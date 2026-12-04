#!/usr/bin/env bash
# Lane occupancy gate: fails when fewer than LANE_TARGET agents are active.
# Reads the plugin's own task store, so it cannot disagree with task_list.
set -uo pipefail
TARGET="${LANE_TARGET:-8}"
STORE="${OPENCODE_STATE_DIR:-$HOME/.local/share/opencode}/storage"
PY="$(cd "$(dirname "$0")/.." && pwd)/.venv/bin/python"

"$PY" - "$STORE" "$TARGET" <<'PYEOF'
import json
import pathlib
import sys

store = pathlib.Path(sys.argv[1])
target = int(sys.argv[2])

if not store.is_dir():
    print(f"lane-gate: SKIP — no task store at {store}")
    raise SystemExit(0)

active = []
for path in store.rglob("*.json"):
    try:
        blob = json.loads(path.read_text())
    except (OSError, ValueError):
        continue
    if not isinstance(blob, dict):
        continue
    state = blob.get("state") or blob.get("status")
    kind = blob.get("agent") or blob.get("subagent_type")
    if state in {"active", "running"} and kind:
        active.append(kind)

count = len(active)
print(f"lane-gate: {count}/{target} active")
if count < target:
    print("lane-gate: FREE SLOTS — " + ", ".join(sorted(set(active))) or "none active")
    raise SystemExit(1)
raise SystemExit(0)
PYEOF
