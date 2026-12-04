#!/usr/bin/env bash
# Lane occupancy gate: fails when fewer than LANE_TARGET agents are active.
# Reads the plugin's task ledger in opencode.db, so it cannot disagree with task_list.
set -uo pipefail
TARGET="${LANE_TARGET:-8}"
STATE="${OPENCODE_STATE_DIR:-${HOME:-}/.local/share/opencode}"
DB="${OPENCODE_DB:-$STATE/opencode.db}"
PY="$(cd "$(dirname "$0")/.." && pwd)/.venv/bin/python"

"$PY" - "$DB" "$TARGET" <<'PYEOF'
import json
import sqlite3
import sys

db, target = sys.argv[1], int(sys.argv[2])
#: The ledger namespace is the dynamic-task plugin, hex-encoded as the host spells it.
LEDGER = "plugin:" + "dynamic-task".encode("utf-16-be").hex() + ":ledger/"
#: The store shape this gate understands: the kv door and the record field it counts on.
TABLE, COLUMNS, FIELD = "kv", ("key", "value"), "state"
ACTIVE = frozenset({"active", "running"})


def fail(reason: str) -> int:
    """An unreadable or unrecognised store is FAILED: a zero report would be a lie."""
    print(f"lane-gate: FAILED — {reason}")
    return 1


def _record(value: str) -> dict[str, object] | None:
    """The ledger record, tolerating the double JSON-encoded text some writes leave."""
    parsed = json.loads(value)
    if isinstance(parsed, str):
        parsed = json.loads(parsed)
    return parsed if isinstance(parsed, dict) else None


def _schema(conn: sqlite3.Connection) -> tuple[str, ...] | str:
    """The verified column names, or the schema complaint when the store drifted."""
    tables = {row[0] for row in conn.execute("select name from sqlite_master where type='table'")}
    if TABLE not in tables:
        return f"the task ledger table {TABLE!r} is missing from {db}"
    columns = tuple(row[1] for row in conn.execute(f'PRAGMA table_info("{TABLE}")'))
    missing = sorted(set(COLUMNS) - set(columns))
    if missing:
        return f"the {TABLE!r} table is missing columns {missing}; found columns {list(columns)}"
    return columns


try:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5.0)
    schema = _schema(conn)
    if isinstance(schema, str):
        raise SystemExit(fail(schema))
    rows = conn.execute(
        f"select key, value from {TABLE} where key >= ? and key < ?",
        (LEDGER, LEDGER + "\uffff"),
    ).fetchall()
except (sqlite3.Error, OSError) as exc:
    raise SystemExit(fail(f"cannot read the task ledger in {db}: {exc}")) from exc

active: list[str] = []
fields: set[str] = set()
for key, value in rows:
    try:
        record = _record(value)
    except ValueError:
        record = None
    if record is None:
        raise SystemExit(fail(f"unreadable ledger record {key.rsplit('/', 1)[-1]}"))
    fields.update(record)
    if "/active/" not in key:
        continue
    if FIELD not in record:
        raise SystemExit(
            fail(
                f"expected the {FIELD!r} column in ledger record "
                f"{key.rsplit('/', 1)[-1]}; found columns {sorted(record)}"
            )
        )
    if record[FIELD] in ACTIVE:
        active.append(str(record.get("agentLabel") or record.get("agentName") or "?"))

if rows and FIELD not in fields:
    raise SystemExit(
        fail(f"expected the {FIELD!r} column in the ledger records; found columns {sorted(fields)}")
    )

shape = f"schema verified: {TABLE}[{', '.join(schema)}]"
if rows:
    shape += f" · lifecycle column {FIELD!r} · {len(rows)} ledger rows"
else:
    shape += " · 0 ledger rows (nothing to check the lifecycle column on)"
print(f"lane-gate: {len(active)}/{target} active ({shape})")
if len(active) < target:
    print("lane-gate: FREE SLOTS — " + (", ".join(sorted(active)) or "none active"))
    raise SystemExit(1)
raise SystemExit(0)
PYEOF
