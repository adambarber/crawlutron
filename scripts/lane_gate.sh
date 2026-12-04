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
#: Lifecycle kinds describe a task and must carry the lifecycle column.
TASK_KINDS = frozenset({"active", "retained"})
#: Token kinds are delivery and intent bookkeeping, not tasks, so they carry no lifecycle.
TOKEN_KINDS = frozenset({"delivered", "intent"})
ACTIVE = frozenset({"active", "running"})
HEXDIGITS = frozenset("0123456789abcdef")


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


def _kind(key: str) -> str:
    """The record kind, taken from its own segment rather than the key's whole shape."""
    segments = [segment for segment in key[len(LEDGER) :].split("/") if segment]
    if segments and segments[0][:1] == "v" and segments[0][1:].isdigit():
        segments = segments[1:]
    if segments and len(segments[0]) >= 32 and set(segments[0]) <= HEXDIGITS:
        segments = segments[1:]
    return segments[0] if segments else "?"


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
tasks = 0
for key, value in rows:
    try:
        record = _record(value)
    except ValueError:
        record = None
    if record is None:
        raise SystemExit(fail(f"unreadable ledger record {key.rsplit('/', 1)[-1]}"))
    kind = _kind(key)
    if kind in TOKEN_KINDS:
        continue
    if kind not in TASK_KINDS:
        raise SystemExit(
            fail(
                f"ledger record {key.rsplit('/', 1)[-1]} is not an active task: "
                f"unrecognised record kind {kind!r}; it carries columns {sorted(record)}"
            )
        )
    if FIELD not in record:
        raise SystemExit(
            fail(
                f"ledger record {key.rsplit('/', 1)[-1]} is not an active task: "
                f"kind {kind!r} carries columns {sorted(record)} and no {FIELD!r} column"
            )
        )
    tasks += 1
    state = record[FIELD]
    if isinstance(state, str) and state.strip().lower() in ACTIVE:
        active.append(str(record.get("agentLabel") or record.get("agentName") or "?"))

shape = f"schema verified: {TABLE}[{', '.join(schema)}]"
if not rows:
    shape += " · 0 ledger rows (nothing to check the lifecycle column on)"
elif tasks:
    shape += f" · lifecycle column {FIELD!r} · {tasks} task records"
else:
    shape += f" · {len(rows)} ledger rows, none of them task records"
print(f"lane-gate: {len(active)}/{target} active ({shape})")
if len(active) < target:
    print("lane-gate: FREE SLOTS — " + (", ".join(sorted(active)) or "none active"))
    raise SystemExit(1)
raise SystemExit(0)
PYEOF
