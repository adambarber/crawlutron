"""Raw ``json.dumps`` is an unmediated emission edge: every production rendering
routes through :func:`crawlutron.safety.json_safe.dump_json`, which refuses
non-finite floats. The walk is the manifest-derived app roots, not test or script trees.
"""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Callable

import pytest

from crawlutron.safety import json_safe
from tests._walk_primitives import parsed_source
from tests.chokepoint_paths import APP_ROOTS, REPO_ROOT, relative_posix
from tests.chokepoint_walks import (
    app_trees,
    call_offenders,
    resolved_call_name,
    resolved_expr_name,
)
from tests.rules import Registry, Rule

_PROBE_PATH = REPO_ROOT / "tests" / "decoys" / "emission_probe.py"
_MESSAGE = "raw JSON emission outside the dump_json door"

#: The exact emission spellings the door owns. ``iterencode`` matches by leaf
#: name: an encoder reached through a local variable has no resolvable receiver.
_BANNED_NAMES = frozenset({"json.dumps", "json.dump", "json.JSONEncoder"})
_ITERENCODE = "iterencode"

#: Frozen history: a shipped migration is never rewritten, so its rendering is
#: admitted by exact relative path. Each row must still name a live call below.
_FROZEN_MIGRATIONS = (
    pathlib.Path("storage/migrations/0003_crawl_jobs_split_accumulators.py"),
    pathlib.Path("storage/migrations/0006_crawl_jobs_split_frontier.py"),
)


def _door_path() -> str:
    """The door module's own relative path, read off the live module, not typed."""
    return relative_posix(pathlib.Path(json_safe.__file__))


def _frozen_paths() -> frozenset[str]:
    """Exact relative paths of the frozen migrations the door admits."""
    return frozenset(
        relative_posix(root / suffix)
        for root in APP_ROOTS
        for suffix in _FROZEN_MIGRATIONS
        if (root / suffix).is_file()
    )


def _exempt_paths() -> frozenset[str]:
    return frozenset({_door_path()}) | _frozen_paths()


def _is_emission_name(name: str) -> bool:
    """Whether a resolved name is a raw emission entry point.

    ``json.encoder.X`` is the same object as ``json.X``, so one spelling decides;
    ``iterencode`` matches by leaf because a local encoder has no resolvable base.
    """
    canonical = "json." + name.removeprefix("json.encoder.") if name.startswith("json.encoder.") else name
    if canonical in _BANNED_NAMES or canonical.rsplit(".", 1)[-1] == _ITERENCODE:
        return True
    return canonical.startswith("json.JSONEncoder.") and canonical.endswith(".encode")


def _names_emission(tree: ast.Module, node: ast.AST) -> bool:
    """Whether ``node`` renders rawly or names a raw renderer."""
    if isinstance(node, ast.Call):
        return _is_emission_name(resolved_call_name(tree, node))
    if isinstance(node, (ast.Name, ast.Attribute)):
        return _is_emission_name(resolved_expr_name(tree, node))
    return False


def _call_emits(tree: ast.Module) -> Callable[[ast.Call], bool]:
    """Predicate: the call emits rawly, or passes a raw renderer as a value
    (``map(json.dumps, xs)``, ``partial(...)``, a ``key=`` argument).
    """

    def predicate(call: ast.Call) -> bool:
        if _names_emission(tree, call):
            return True
        values = (*call.args, *(keyword.value for keyword in call.keywords))
        return any(_names_emission(tree, value) for value in values)

    return predicate


def _unexempted_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    return call_offenders(tree, path, _call_emits(tree), _MESSAGE)


def _emission_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    if relative_posix(path) in _exempt_paths():
        return []
    return _unexempted_offenders(tree, path)


def test_the_gate_walks_the_whole_app_surface() -> None:
    paths = [path for path, _ in app_trees()]
    assert len(paths) > 100
    assert _door_path() in {relative_posix(path) for path in paths}


#: RED inputs: every spelling that reaches a raw renderer, by call or by value.
_BYPASS_SOURCES = [
    "import json\njson.dumps({})\n",
    "from json import dumps\ndumps({})\n",
    "import json as j\nj.dumps({})\n",
    "import json\ngetattr(json, 'dumps')({})\n",
    "import json\njson.dump({}, None)\n",
    "import json\njson.JSONEncoder()\n",
    "from json import JSONEncoder\nJSONEncoder().iterencode({})\n",
    "import json\nrender = json.dumps\nrender({})\n",
    "import json\nxs = []\nmap(json.dumps, xs)\n",
    "import json\nfrom functools import partial\npartial(json.dumps, ensure_ascii=False)\n",
    "import json\ndef run(f, x):\n    return f(x)\nrun(json.dumps, {})\n",
    "import json\nsorted([], key=json.dumps)\n",
    "import json\njson.encoder.JSONEncoder().encode({})\n",
    "import json\nmap(json.JSONEncoder.encode, instances)\n",
    "import asyncio\nimport json\nasync def f(envelope):\n"
    "    await asyncio.to_thread(json.dumps, envelope)\n",
]


@pytest.mark.parametrize("source", _BYPASS_SOURCES)
def test_every_bypass_spelling_bites_by_file_and_line(source: str) -> None:
    tree = parsed_source(source, filename=str(_PROBE_PATH))
    offenders = _emission_offenders(tree, _PROBE_PATH)
    assert offenders
    assert all(offender.startswith("tests/decoys/emission_probe.py:") for offender in offenders)
    assert all(offender.endswith(_MESSAGE) for offender in offenders)


#: QUIET inputs: the import that enables a bypass, the parse door, and the door itself.
_CLEAN_SOURCES = [
    "import json\n",
    "import json\njson.loads('{}')\n",
    "from crawlutron.safety.json_safe import dump_json\ndump_json({})\n",
    "import json\nfrom crawlutron.safety.json_safe import dump_json\ndump_json(json.loads('{}'))\n",
    "import asyncio\nfrom crawlutron.safety.json_safe import encode_json_bounded\n"
    "async def f(envelope):\n    await asyncio.to_thread(encode_json_bounded, envelope)\n",
    "from crawlutron.safety.json_safe import dump_json\nsorted([], key=dump_json)\n",
]


@pytest.mark.parametrize("source", _CLEAN_SOURCES)
def test_the_import_and_the_door_stay_quiet(source: str) -> None:
    tree = parsed_source(source, filename=str(_PROBE_PATH))
    assert _emission_offenders(tree, _PROBE_PATH) == []


def test_the_planted_call_reds_where_the_bare_import_does_not() -> None:
    """DISTINGUISH: the hit is the emission, not the import that enables it."""
    call = parsed_source("import json\njson.dumps({})\n", filename=str(_PROBE_PATH))
    bare = parsed_source("import json\n", filename=str(_PROBE_PATH))
    assert _emission_offenders(call, _PROBE_PATH) == [f"tests/decoys/emission_probe.py:2 {_MESSAGE}"]
    assert _emission_offenders(bare, _PROBE_PATH) == []


def test_the_door_exemption_is_by_relative_path_not_basename() -> None:
    source = "import json\njson.dumps({})\n"
    decoy = REPO_ROOT / "tests" / "decoys" / "json_safe.py"
    assert _emission_offenders(parsed_source(source, filename=str(decoy)), decoy) == [
        f"tests/decoys/json_safe.py:2 {_MESSAGE}"
    ]
    door = REPO_ROOT / _door_path()
    assert _emission_offenders(parsed_source(source, filename=str(door)), door) == []


def test_every_exemption_row_names_a_live_call() -> None:
    """An exemption row that no longer suppresses anything is stale: it must go."""
    frozen = _frozen_paths()
    assert len(frozen) == len(_FROZEN_MIGRATIONS)
    walked = {relative_posix(path): (path, tree) for path, tree in app_trees()}
    for relative in sorted(_exempt_paths()):
        path, tree = walked[relative]
        assert _unexempted_offenders(tree, path), f"{relative}: the exemption row no longer names a live call"
        assert _emission_offenders(tree, path) == []


EMISSION_OFFENDERS = Rule(
    name="json-emission-goes-through-the-door",
    find=_emission_offenders,
    summary=(
        "renders JSON outside crawlutron.safety.json_safe.dump_json; the door refuses non-finite "
        "floats and installs the redaction fallback, a raw encoder does neither"
    ),
    bite=lambda: (
        "import json\njson.dumps({})\n",
        "import json\nxs = []\nmap(json.dumps, xs)\n",
        "import json\njson.encoder.JSONEncoder().encode({})\n",
    ),
    clean=lambda: (
        "import json\n",
        "from crawlutron.safety.json_safe import dump_json\ndump_json({})\n",
    ),
)

EMISSION_RULES = Registry((EMISSION_OFFENDERS,))


def test_every_production_json_emission_goes_through_the_door() -> None:
    EMISSION_RULES.check_all_clean()


def test_every_declared_emission_proof_fires() -> None:
    EMISSION_RULES.check_all_bite()
