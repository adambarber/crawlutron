"""Start every gate child at once, wait per-hook; wall = slowest, not sum."""

from __future__ import annotations

import contextlib
import hashlib
import math
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import yaml

from scripts import battery_lock
from utils.paths import REPO_ROOT, SCAN_ROOTS

SERVICE_ROOT = REPO_ROOT
CONFIG_PATH = SERVICE_ROOT / ".pre-commit-config.yaml"
STATUS_ROOT = SERVICE_ROOT / ".gate_fanout"
ENGINE_MODULE = "scripts.gate_fanout"

#: Hook scan-scope marker: {{SCAN_ROOTS}} expands to the derived surface.
#: A hook never names a path literal -- a move/landing scans by construction.
SCAN_ROOTS_MARKER = "{{SCAN_ROOTS}}"

#: Seconds a gate child may hold the run before its session is killed.
#: Read at CALL time: a test or a retried run may dial a different wall.
WALL_ENV = "GATE_FANOUT_WALL_SECONDS"
DEFAULT_WALL_TEXT = "420"
#: Which gates this run may spawn: every gate (local fan-out) or only the
#: requesting hook (a CI job runs exactly one hook in a fresh status dir).
DISPATCH_ENV = "GATE_FANOUT_DISPATCH"
CI_ENV = "GITHUB_ACTIONS"
MODE_ALL = "all"
MODE_OWN = "own"
DISPATCH_MODES = frozenset({MODE_ALL, MODE_OWN})
#: Any status artifact this old is a dead run's residue: discard it.
STALE_SECONDS = 600.0
#: Distinct failure modes — an agent must tell a crash from a wall kill.
FAIL_WALL = "WALL_TIMEOUT"
FAIL_DIED = "CHILD_DIED"


def _python() -> str:
    return str(SERVICE_ROOT / ".venv" / "bin" / "python")


def _wall_seconds() -> float:
    """The wall in force for this call; the door's 420s when nothing declares one.

    A value that is not a number, not finite, or not positive refuses here, naming
    the variable, so it can never surface inside a cleanup or bound a wait absurdly.
    """
    text = os.environ.get(WALL_ENV, DEFAULT_WALL_TEXT)
    try:
        wall = float(text)
    except ValueError:
        raise ValueError(f"{WALL_ENV}={text!r} is not a number of seconds") from None
    if not (math.isfinite(wall) and wall > 0):
        raise ValueError(f"{WALL_ENV}={text!r} is not a positive number of seconds")
    return wall


def _is_ci() -> bool:
    """GitHub exports the literal ``true``; any other value is not CI.

    Reads the value like every other workflow parser (``lower() == "true"``), so
    a set-but-false ``GITHUB_ACTIONS`` never narrows a local run to one hook.
    """
    return os.environ.get(CI_ENV, "").lower() == "true"


def _dispatch_mode() -> str:
    """Resolve spawn scope: explicit env wins, then CI detection, then every gate.

    A mode this engine cannot honour refuses instead of degrading to a full
    fan-out, so a misspelling never spawns the roster by accident.
    """
    declared = os.environ.get(DISPATCH_ENV, "")
    if declared:
        if declared not in DISPATCH_MODES:
            raise ValueError(
                f"{DISPATCH_ENV}={declared!r} is not a dispatch mode: use one of {sorted(DISPATCH_MODES)}"
            )
        return declared
    return MODE_OWN if _is_ci() else MODE_ALL


def _requesting_hook(argv: list[str], gates: dict[str, list[str]]) -> str:
    """argv[1] as a declared gate, or a refusal naming what is missing.

    Own scope without a determinable hook would wait the whole wall for a child
    that is never spawned, so that state is refused, never waited out.
    """
    if len(argv) < 2:
        raise ValueError(
            "no requesting hook supplied (argv[1]); a run is invoked as "
            "'gate_fanout.py <hook id> -- <command>'"
        )
    hook_id = argv[1]
    if hook_id not in gates:
        raise ValueError(f"{hook_id!r} is not a declared gate (argv[1]); declared={sorted(gates)}")
    return hook_id


def _expand_scan_roots(argv: list[str]) -> list[str]:
    """Replace {{SCAN_ROOTS}} with every non-cached python root, in place order.

    A hook scans the derived surface, never a hand-listed tuple; a package that
    moves or lands under packages/ is picked up without an entry edit."""
    if SCAN_ROOTS_MARKER not in argv:
        return argv
    expanded: list[str] = []
    for token in argv:
        if token != SCAN_ROOTS_MARKER:
            expanded.append(token)
        else:
            expanded.extend(SCAN_ROOTS)
    return expanded


def _gate_argv() -> dict[str, list[str]]:
    """Every pre-commit-stage gate as {hook id: command}, from the live config."""
    document = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    gates: dict[str, list[str]] = {}
    for repo in document["repos"]:
        for hook in repo.get("hooks", ()):
            entry = hook.get("entry", "")
            # No hook stages means the top-level default_stages; unset default is every stage.
            stages = hook.get("stages") or document.get("default_stages")
            if (stages is None or "pre-commit" in stages) and ENGINE_MODULE in entry:
                # shlex, not split: the entry after `--` carries shell quoting
                # (addopts=""), which pre-commit itself would consume.
                argv = shlex.split(entry.split(" -- ", 1)[1])
                gates[hook["id"]] = _expand_scan_roots(argv)
    if not gates:
        raise ValueError(f"{CONFIG_PATH.name} declares no {ENGINE_MODULE} gates")
    return gates


def _config_digest() -> str:
    """Digest of the gate config so a config change can't reuse an old verdict."""
    return hashlib.sha256(CONFIG_PATH.read_bytes()).hexdigest()[:16]


def _git_capture(args: list[str], env: dict[str, str] | None = None) -> str:
    """Run a read-only git query and return its stdout."""
    git_bin = shutil.which("git")
    if git_bin is None:
        raise RuntimeError("git not found on PATH: cannot read the gate input tree")
    result = subprocess.run(
        [git_bin, *args],
        env=env,
        cwd=SERVICE_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def _staged_tree_digest(index_file: str) -> str:
    """Digest of the staged tree: blob SHAs, modes, paths."""
    out = _git_capture(["ls-files", "--stage"], env={**os.environ, "GIT_INDEX_FILE": index_file})
    return hashlib.sha256(out.encode()).hexdigest()


def _untracked_digest() -> str:
    """Hash untracked bodies so a content edit cannot reuse a cached verdict."""
    listing = _git_capture(["ls-files", "--others", "--exclude-standard", "-z"])
    digest = hashlib.sha256()
    for name in listing.split("\0"):
        if not name:
            continue
        try:
            body = (SERVICE_ROOT / name).read_bytes()[:1_048_576]
        except OSError:
            continue
        digest.update(name.encode() + b"\0" + body)
    return digest.hexdigest()


def _worktree_digest() -> str:
    """Digest of the worktree in the pure no-staged-index path."""
    parts = (
        _git_capture(["ls-files", "--stage"]),
        _git_capture(["diff", "--no-ext-diff", "--binary", "HEAD"]),
        _git_capture(["status", "--porcelain"]),
        _untracked_digest(),
    )
    return hashlib.sha256("".join(parts).encode()).hexdigest()


def _run_key(index_file: str | None = None) -> str:
    """Bind verdict identity to gated content, not ref env vars."""
    config_digest = _config_digest()
    index_file = index_file or os.environ.get("PRE_COMMIT_INDEX_FILE")
    if index_file and Path(index_file).is_file():
        staged = _staged_tree_digest(index_file)
        return hashlib.sha256(f"{staged}:{config_digest}".encode()).hexdigest()[:16]
    return hashlib.sha256(f"adhoc:{_worktree_digest()}:{config_digest}".encode()).hexdigest()[:16]


def _status_dir() -> Path:
    path = STATUS_ROOT / _run_key()
    path.mkdir(parents=True, exist_ok=True)
    return path


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _recorded_pid(path: Path) -> int | None:
    """The pid a child recorded, or None while absent, empty or unusable.

    One contract for every reader: anything that is not a positive decimal is
    "no child of ours", so a stale or foreign pidfile can never name a live group."""
    if not path.is_file():
        return None
    text = path.read_text().strip()
    # Length-bounded ASCII digits also keeps int() clear of Python's digit guard.
    if not (text.isascii() and text.isdigit() and len(text) <= 10):
        return None
    pid = int(text)
    return pid if pid > 0 else None


def _purge(status_dir: Path, entry_start: float) -> int:
    """Delete status files older than the stale ceiling; return how many vanished mid-sweep.

    A sibling child removes its own status files as it settles, so a file listed here can
    be gone by the time it is stat'ed or unlinked: that is a skip. Any other error raises.
    """
    ceiling = min(entry_start - 2.0, time.time() - STALE_SECONDS)
    vanished = 0
    for path in status_dir.iterdir():
        try:
            if path.stat().st_mtime < ceiling:
                path.unlink()
        except FileNotFoundError:
            vanished += 1
    return vanished


def _publish(path: Path, text: str) -> None:
    """Write a status artifact atomically: sibling temp, then one os.replace.

    Readers poll on a tight loop, so the destination is never seen truncated.
    """
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _spawn(hook_id: str, argv: list[str], status_dir: Path, pass_fds: tuple[int, ...] = ()) -> None:
    pidfile = status_dir / f"{hook_id}.pid"
    with (status_dir / f"{hook_id}.log").open("w") as out:
        child = subprocess.Popen(
            [_python(), "-m", ENGINE_MODULE, "__child__", str(status_dir / f"{hook_id}.rc"), *argv],
            cwd=SERVICE_ROOT,
            stdout=out,
            stderr=out,
            start_new_session=True,
            pass_fds=pass_fds,
        )
    _publish(pidfile, str(child.pid))


def _kill_group(pid: int) -> None:
    """Kill a child's process group, tolerating one already gone or not ours."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, 9)


def _child_is_running(pidfile: Path) -> bool:
    """True when a live child of ours still owns this pidfile.

    Past the wall it is a hung child (killed, then respawned by the caller); a dead or
    foreign group is dropped, never signalled, because a reused pid is someone else's.
    """
    pid = _recorded_pid(pidfile)
    if pid is None or not _alive(pid):
        return False
    if time.time() - pidfile.stat().st_mtime <= _wall_seconds():
        return True
    _kill_group(pid)
    return False


def _dispatch(status_dir: Path, only: str | None = None, lock_fd: int | None = None) -> None:
    """Spawn every gate without a verdict yet, or only ``only`` when scoped.

    Only the battery child inherits ``lock_fd``: the machine-wide hold is its lifetime.
    """
    for hook_id, argv in _gate_argv().items():
        if only is not None and hook_id != only:
            continue
        if (status_dir / f"{hook_id}.rc").is_file():
            continue
        pidfile = status_dir / f"{hook_id}.pid"
        if pidfile.is_file() and _child_is_running(pidfile):
            continue
        pidfile.unlink(missing_ok=True)
        if hook_id == battery_lock.BATTERY_HOOK_ID and lock_fd is not None:
            _spawn(hook_id, argv, status_dir, pass_fds=(lock_fd,))
        else:
            _spawn(hook_id, argv, status_dir)


def _sibling_states(status_dir: Path, own: str) -> str:
    """Every other gate's last-known state, for contention diagnosis."""
    states: list[str] = []
    for path in sorted(status_dir.glob("*.rc")):
        gate = path.name[:-3]
        if gate != own:
            states.append(f"{gate}=verdict:{path.read_text().strip()}")
    for path in sorted(status_dir.glob("*.pid")):
        gate = path.name[:-4]
        if gate != own and gate not in {s.split("=", 1)[0] for s in states}:
            pid = _recorded_pid(path)
            state = "running" if pid is not None and _alive(pid) else "exited-no-verdict"
            states.append(f"{gate}={state}")
    return ", ".join(states) or "none"


def _diagnose(hook_id: str, status_dir: Path, reason: str, child_pid: str, elapsed: float) -> str:
    """A self-contained failure line: gate, mode, timing, pid, siblings."""
    return (
        f"gate fanout: {hook_id} {reason} "
        f"elapsed={elapsed:.1f}s wall={_wall_seconds():.0f}s "
        f"child_pid={child_pid or 'none'} "
        f"siblings=[{_sibling_states(status_dir, hook_id)}]"
    )


def _present_verdict(rc: Path) -> int | None:
    """The child's recorded verdict, or None while absent or empty.

    Publish makes the write atomic, so an empty file is residue from an
    interrupted run, not a torn read; it is still not a verdict.
    """
    if not rc.is_file():
        return None
    text = rc.read_text()
    return int(text) if text.strip() else None


def _wait_own(hook_id: str, status_dir: Path) -> int:
    """Wait for one hook's verdict, then diagnose or kill its group.

    Progress follows the live pidfile; the kill arm touches only the first pid
    observed, and only while the file still names it, so a respawn survives.
    """
    rc = status_dir / f"{hook_id}.rc"
    pidfile = status_dir / f"{hook_id}.pid"
    start = time.monotonic()
    child_pid = ""
    observed: int | None = None
    died = False
    deadline = time.monotonic() + _wall_seconds()
    while time.monotonic() < deadline:
        verdict = _present_verdict(rc)
        if verdict is not None:
            return verdict
        pid = _recorded_pid(pidfile)
        if pid is None:
            # Absent both files is not an unknown state: the child was never
            # published or is gone, so no verdict can ever arrive.
            if not pidfile.is_file() and not rc.is_file():
                died = True
                break
        else:
            if observed is None:
                observed = pid
            child_pid = str(observed)
            if not _alive(pid):
                died = True
                break
        time.sleep(0.05)
    # A child can file its verdict and exit between the probe above and this
    # liveness read; a filed verdict outranks a death or wall inference.
    verdict = _present_verdict(rc)
    if verdict is not None:
        return verdict
    pid = observed if observed is not None else _recorded_pid(pidfile)
    if pid is not None:
        child_pid = str(pid)
        # The file may have changed since the last probe; only the pid it still
        # names is ours, so a respawned sibling keeps its group and its file.
        if _recorded_pid(pidfile) == pid:
            if _alive(pid):
                _kill_group(pid)
            pidfile.unlink(missing_ok=True)
    reason = FAIL_DIED if died else FAIL_WALL
    elapsed = time.monotonic() - start
    print(_diagnose(hook_id, status_dir, reason, child_pid, elapsed), file=sys.stderr)
    return 1


def _cleanup(status_dir: Path) -> None:
    """Best-effort discard of a finished run's status artifacts; never raises.

    The child has already written its verdict, so an unreadable pidfile, wall,
    or status directory must leave that verdict standing rather than replace it.
    """
    for pidfile in status_dir.glob("*.pid"):
        try:
            pid = _recorded_pid(pidfile)
            # None is residue, not evidence its child exited: never wipe while a
            # sibling's state is unknown.
            if pid is None or _child_is_running(pidfile):
                return
        except (OSError, ValueError):
            return
    with contextlib.suppress(OSError):
        for path in status_dir.iterdir():
            if path.is_file():
                path.unlink(missing_ok=True)


def _run_gate(argv: list[str]) -> subprocess.CompletedProcess[str]:
    """Run one gate command; the only subprocess door in the child path."""
    return subprocess.run(argv, cwd=SERVICE_ROOT, capture_output=True, text=True, check=False)


def _child(rc_path: str, argv: list[str]) -> int:
    completed = _run_gate(argv)
    attempts = [completed]
    if completed.returncode in (-6, 134) and "failed" not in completed.stdout:
        # A gate child can SIGABRT on teardown after a passing report under
        # saturation; retry once after the burst drains, fail-loud on repeat.
        time.sleep(3)
        attempts.append(_run_gate(argv))
    final = attempts[-1]
    _publish(Path(rc_path), str(final.returncode))
    print(*[attempt.stdout for attempt in attempts], sep="")
    print(*[attempt.stderr for attempt in attempts], sep="", file=sys.stderr)
    return final.returncode


def main() -> int:
    if "__child__" in sys.argv:
        rest = sys.argv[sys.argv.index("__child__") + 1 :]
        return _child(rest[0], rest[1:])
    try:
        mode = _dispatch_mode()
    except ValueError as refusal:
        print(f"gate fanout: {refusal}", file=sys.stderr)
        return 2
    try:
        budget = battery_lock.battery_wait_seconds(_wall_seconds())
    except ValueError as refusal:
        print(f"gate fanout: {refusal}", file=sys.stderr)
        return 2
    try:
        hook_id = _requesting_hook(sys.argv, _gate_argv())
    except ValueError as refusal:
        print(f"gate fanout: mode={mode} refused: {refusal}", file=sys.stderr)
        return 2
    own = mode == MODE_OWN
    if own:
        print(f"gate fanout: mode={mode} scope={hook_id}", file=sys.stderr)
    status_dir = _status_dir()
    entry_start = time.time()
    _purge(status_dir, entry_start)
    scope = hook_id if own else None
    lock_fd: int | None = None
    try:
        if battery_lock.battery_spawn_planned(status_dir, scope, _child_is_running):
            started = time.monotonic()
            lock_path = battery_lock.battery_lock_path(_git_capture)
            lock_fd = battery_lock.acquire_battery_lock(lock_path, budget)
            if lock_fd is None:
                holder = _recorded_pid(lock_path)
                print(battery_lock.held_line(time.monotonic() - started, budget, holder), file=sys.stderr)
                return battery_lock.EXIT_HELD
        _dispatch(status_dir, only=scope, lock_fd=lock_fd)
        code = _wait_own(hook_id, status_dir)
        if code != 0:
            log = status_dir / f"{hook_id}.log"
            if log.is_file():
                sys.stderr.write("".join(log.read_text().splitlines(keepends=True)[-80:]))
        return code
    finally:
        if lock_fd is not None:
            os.close(lock_fd)
        _cleanup(status_dir)


if __name__ == "__main__":
    raise SystemExit(main())
