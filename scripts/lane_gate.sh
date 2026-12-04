#!/usr/bin/env bash
# Lane occupancy gate: fails when fewer than LANE_TARGET agents are active.
# Reads the plugin's task ledger in opencode.db, so it cannot disagree with task_list.
set -uo pipefail
TARGET="${LANE_TARGET:-8}"
STATE="${OPENCODE_STATE_DIR:-$HOME/.local/share/opencode}"
DB="${OPENCODE_DB:-$STATE/opencode.db}"
PY="$(cd "$(dirname "$0")/.." && pwd)/.venv/bin/python"

"$PY" - "$DB" "$TARGET" <<'PYEOF'
import json
import sqlite3
import sys

db, target = sys.argv[1], int(sys.argv[2])
#: The ledger namespace is the dynamic-task plugin, hex-encoded as the host spells it.
LEDGER = "plugin:" + "dynamic-task".encode("utf-16-be").hex() + ":ledger/"


def fail(reason: str) -> int:
    """An unreadable store is a FAILED state: a zero report would be a lie."""
    print(f"lane-gate: FAILED — {reason}")
    return 1


def _record(value: str) -> dict[str, object] | None:
    """The ledger record, tolerating the double JSON-encoded text some writes leave."""
    parsed = json.loads(value)
    if isinstance(parsed, str):
        parsed = json.loads(parsed)
    return parsed if isinstance(parsed, dict) else None


try:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5.0)
    rows = conn.execute(
        "select key, value from kv where key >= ? and key < ?", (LEDGER, LEDGER + "\uffff")
    ).fetchall()
except (sqlite3.Error, OSError) as exc:
    raise SystemExit(fail(f"cannot read the task ledger in {db}: {exc}")) from exc

if not rows:
    raise SystemExit(fail(f"no task ledger rows under {LEDGER!r} in {db}"))

active: list[str] = []
for key, value in rows:
    if "/active/" not in key:
        continue
    try:
        record = _record(value)
    except ValueError:
        record = None
    if record is None:
        raise SystemExit(fail(f"unreadable ledger record {key.rsplit('/', 1)[-1]}"))
    if record.get("state") in {"active", "running"}:
        active.append(str(record.get("agentLabel") or record.get("agentName") or "?"))

print(f"lane-gate: {len(active)}/{target} active")
if len(active) < target:
    print("lane-gate: FREE SLOTS — " + (", ".join(sorted(active)) or "none active"))
    raise SystemExit(1)
raise SystemExit(0)
PYEOF
