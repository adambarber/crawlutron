"""The battery's shard split: order-independent, contiguous, and fed by a fresh durations file."""

from __future__ import annotations

import ast
import configparser
import json
from collections.abc import Callable
from pathlib import Path
from typing import TypeGuard

import pytest

from scripts.executables import BASH, require_executable
from tests._subprocess_helpers import run_cmd
from tests._walk_primitives import discovered_files, read_file_text
from tests.chokepoint_paths import REPO_ROOT
from tests.workflows._model import parse_document

CI_PATH = REPO_ROOT / ".github/workflows/ci.yml"
ACTION_PATH = REPO_ROOT / ".github/actions/run-tests/action.yml"
DURATIONS_PATH = REPO_ROOT / ".test_durations"
PYTEST_INI = REPO_ROOT / "pytest.ini"

# Down-only pin. To move it: refresh with --clean-durations and lower it in the same commit.
DURATIONS_FLOOR = 10960

#: Markers the battery's default selection deselects.
_DESELECTED = frozenset({"browser", "slow", "real_pbkdf2"})

#: Down-only. Files with no entry that the classification below explains.
UNMEASURED_FILE_BUDGET = 3


def _document(path):
    document, _ = parse_document(path)
    assert isinstance(document, dict)
    return document


def test_the_battery_shards_use_the_order_independent_split() -> None:
    """pytest-split's default chunks the RANDOMIZED order: shards overlap and miss.

    Measured: default 12178 slots (dupes+gaps); least_duration 4x2740 disjoint, stable.
    """
    battery = _document(CI_PATH)["jobs"]["battery"]
    strategy = battery["strategy"]
    assert strategy["fail-fast"] is False
    shards = strategy["matrix"]["shard"]
    assert shards == list(range(1, len(shards) + 1)), f"shards must be 1..N with no gap: {shards}"
    door = next(step for step in battery["steps"] if "run-tests" in str(step.get("uses") or ""))
    assert door["with"]["shard"] == "${{ matrix.shard }}"
    assert door["with"]["splits"] == "${{ strategy.job-total }}"


def _door_argv(tmp_path: Path, *, shard: str, splits: str, browser: bool) -> list[str]:
    """The effective pytest argv the door's Run pytest step executes, via stub binaries."""
    step = next(step for step in _document(ACTION_PATH)["runs"]["steps"] if step.get("name") == "Run pytest")
    python = tmp_path / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n", encoding="utf-8")
    python.chmod(0o755)
    xvfb = tmp_path / "bin" / "xvfb-run"
    xvfb.parent.mkdir()
    xvfb.write_text('#!/bin/bash\nshift\nexec "$@"\n', encoding="utf-8")
    xvfb.chmod(0o755)
    output = tmp_path / "github-output"
    output.write_text("", encoding="utf-8")
    env = {
        "PATH": f"{tmp_path / 'bin'}:/bin:/usr/bin",
        "GITHUB_OUTPUT": str(output),
        "MARKER": "not (browser or slow or real_pbkdf2)",
        "BROWSER": "true" if browser else "false",
        "SHARD": shard,
        "SPLITS": splits,
    }
    script = str(step["run"]).replace("${{ github.job }}", "battery")
    completed = run_cmd(
        [require_executable(BASH), "-e", "-c", script],
        cwd=tmp_path,
        env=env,
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout.split()


@pytest.mark.parametrize("browser", [False, True])
def test_the_door_passes_the_shard_to_the_effective_invocation(tmp_path: Path, browser: bool) -> None:
    """Shard 3 is the decoy: a hardcoded --group 1 would red it."""
    argv = _door_argv(tmp_path, shard="3", splits="4", browser=browser)
    assert argv[argv.index("--splits") + 1] == "4"
    assert argv[argv.index("--group") + 1] == "3"
    assert argv[argv.index("--splitting-algorithm") + 1] == "least_duration"


def test_the_door_runs_the_whole_selection_when_unsharded(tmp_path: Path) -> None:
    """The single-suite jobs (real PBKDF2, browser on main) pass no shard inputs."""
    argv = _door_argv(tmp_path, shard="", splits="", browser=False)
    assert "--splits" not in argv and "--group" not in argv


def _durations() -> dict[str, float]:
    data = json.loads(read_file_text(DURATIONS_PATH))
    assert isinstance(data, dict) and data, "the durations file must be a non-empty mapping"
    return {str(key): float(value) for key, value in data.items()}


def _testpaths() -> list[Path]:
    parser = configparser.ConfigParser()
    parser.read(PYTEST_INI)
    return [REPO_ROOT / entry for entry in parser["pytest"]["testpaths"].split()]


def _marker_names(text: str) -> set[str]:
    """Deselected markers one expression or decorator text names."""
    return {marker for marker in _DESELECTED if f"mark.{marker}" in text}


def _is_test_function(node: ast.AST) -> TypeGuard[ast.FunctionDef | ast.AsyncFunctionDef]:
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or not node.name.startswith("test_"):
        return False
    return not any("fixture" in ast.unparse(decorator) for decorator in node.decorator_list)


def _unmeasured_cause(name: str, text: str) -> str | None:
    """The reason a test file has no durations entry, or None when it is a real gap."""
    tree = ast.parse(text)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if any(getattr(target, "id", "") == "pytestmark" for target in targets) and node.value is not None:
            marked = _marker_names(ast.unparse(node.value))
            if marked:
                return f"{name}: module marked {sorted(marked)}"
    tests = [node for node in ast.walk(tree) if _is_test_function(node)]
    if not tests:
        return f"{name}: collects no tests (fixtures only)"
    if all(_marker_names(" ".join(ast.unparse(item) for item in node.decorator_list)) for node in tests):
        return f"{name}: every test is marker-deselected"
    return None


def _skip_during_durations_refresh(request: pytest.FixtureRequest) -> None:
    """A --store-durations session rewrites the file mid-run; a reading would race it."""
    if request.config.getoption("store_durations", default=False):
        pytest.skip("durations are being regenerated in this session")


def test_every_selected_test_file_has_a_duration_entry(request: pytest.FixtureRequest) -> None:
    """A file with no entry runs at the average duration, silently unbalancing shards."""
    _skip_during_durations_refresh(request)
    measured = {nodeid.split("::", 1)[0] for nodeid in _durations()}
    test_files = {
        path.relative_to(REPO_ROOT).as_posix()
        for root in _testpaths()
        for path in discovered_files(root, "test_*.py")
    }
    unmeasured = sorted(test_files - measured)
    causes = {name: _unmeasured_cause(name, read_file_text(REPO_ROOT / name)) for name in unmeasured}
    unexplained = sorted(name for name, cause in causes.items() if cause is None)
    assert not unexplained, (
        "refresh at the branch tip with "
        f"`.venv/bin/python -m pytest --store-durations --clean-durations`: {unexplained}"
    )
    assert len(unmeasured) <= UNMEASURED_FILE_BUDGET, f"unmeasured files: {causes}"


def test_the_unmeasured_classifier_names_each_cause() -> None:
    """A classifier that cannot tell the causes apart would excuse a real gap."""
    marked = "import pytest\npytestmark = pytest.mark.browser\n\ndef test_a():\n    assert True\n"
    assert "module marked" in (_unmeasured_cause("probe", marked) or "")
    plain = "def test_a():\n    assert True\n"
    assert _unmeasured_cause("probe", plain) is None
    partial = "import pytest\n@pytest.mark.slow\ndef test_a():\n    assert True\n"
    assert "every test" in (_unmeasured_cause("probe", partial) or "")
    fixture = "import pytest\n@pytest.fixture\ndef test_server():\n    yield 1\n"
    assert "collects no tests" in (_unmeasured_cause("probe", fixture) or "")


def test_no_duration_entry_names_a_deleted_test_file(request: pytest.FixtureRequest) -> None:
    """Dead entries can only come from tests that no longer exist."""
    _skip_during_durations_refresh(request)
    files = {nodeid.split("::", 1)[0] for nodeid in _durations()}
    dead = sorted(name for name in files if not (REPO_ROOT / name).is_file())
    assert not dead, f"prune with --clean-durations: {dead}"


def test_the_durations_file_never_shrinks_below_its_pin(request: pytest.FixtureRequest) -> None:
    """The pin is lowered deliberately when a refresh legitimately drops entries."""
    _skip_during_durations_refresh(request)
    assert len(_durations()) >= DURATIONS_FLOOR


def _assert_gate_fails(
    gate: Callable[[pytest.FixtureRequest], None],
    request: pytest.FixtureRequest,
    match: str,
) -> str:
    """The gate's failure text; a skip here is a failed pin, not a skipped one."""
    try:
        with pytest.raises(AssertionError, match=match) as caught:
            gate(request)
    except pytest.skip.Exception as skipped:
        pytest.fail(f"the gate skipped outside a refresh: {skipped}")
    return str(caught.value)


def test_a_skipping_gate_is_a_failed_pin_not_a_skipped_one(request: pytest.FixtureRequest) -> None:
    """An over-broad skip must red an ordinary pin, never quietly skip it."""

    def gate(_request: pytest.FixtureRequest) -> None:
        pytest.skip("an over-broad skip")

    with pytest.raises(pytest.fail.Exception, match="skipped outside a refresh"):
        _assert_gate_fails(gate, request, "never")


def test_the_gate_still_fails_for_a_missing_entry_in_an_ordinary_run(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refresh skip must not turn a real gap green."""
    monkeypatch.setattr(request.config.option, "store_durations", False)
    victim = "tests/workflows/test_battery_shards.py"
    entries = {nodeid: value for nodeid, value in _durations().items() if nodeid.split("::", 1)[0] != victim}
    module = request.module
    assert module is not None
    monkeypatch.setattr(module, "_durations", lambda: entries)
    assert victim in _assert_gate_fails(
        test_every_selected_test_file_has_a_duration_entry, request, "--store-durations"
    )


def test_the_dead_entry_gate_still_fails_in_an_ordinary_run(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dead entry is still named outside a refresh."""
    monkeypatch.setattr(request.config.option, "store_durations", False)
    entries = _durations() | {"tests/__deleted_probe__.py::test_gone": 1.0}
    module = request.module
    assert module is not None
    monkeypatch.setattr(module, "_durations", lambda: entries)
    assert "tests/__deleted_probe__.py" in _assert_gate_fails(
        test_no_duration_entry_names_a_deleted_test_file, request, "prune with --clean-durations"
    )


def test_the_floor_pin_still_fails_in_an_ordinary_run(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shrunk file is still refused outside a refresh."""
    monkeypatch.setattr(request.config.option, "store_durations", False)
    entries = dict(list(_durations().items())[:1])
    module = request.module
    assert module is not None
    monkeypatch.setattr(module, "_durations", lambda: entries)
    _assert_gate_fails(test_the_durations_file_never_shrinks_below_its_pin, request, str(DURATIONS_FLOOR))


_DURATIONS_READERS = (
    test_every_selected_test_file_has_a_duration_entry,
    test_no_duration_entry_names_a_deleted_test_file,
    test_the_durations_file_never_shrinks_below_its_pin,
)


@pytest.mark.parametrize("gate", _DURATIONS_READERS, ids=lambda gate: gate.__name__)
def test_each_durations_reader_skips_while_the_refresh_rewrites_the_file(
    gate: Callable[[pytest.FixtureRequest], None],
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A named skip, not a pass: a plain green cannot satisfy this."""
    monkeypatch.setattr(request.config.option, "store_durations", True)
    with pytest.raises(pytest.skip.Exception, match="durations are being regenerated in this session"):
        gate(request)
