"""Every async store call under storage/ runs on the dedicated store executor,
never the default executor. ``atwin`` is the single storage chokepoint.
"""

import ast
import pathlib

from tests.chokepoint_paths import APP_ROOT, REPO_ROOT
from tests.chokepoint_walks import attribute_call_on, call_offenders, trees_under

_STORAGE_ROOT = APP_ROOT / "storage"


# effects.py db_write is out of scope: it acquires the DB_WRITE permit around
# run_in_executor, so it is the bounded path -- not an escaped store call.
def test_async_store_calls_run_on_a_dedicated_executor() -> None:
    offenders: list[str] = []
    for path, tree in trees_under(_STORAGE_ROOT):
        if "migrations" in path.parts:
            continue
        offenders.extend(_store_offenders(tree, path))
    label = _STORAGE_ROOT.relative_to(REPO_ROOT)
    assert not offenders, f"{label}: {offenders}"


def _is_asyncio_to_thread(call: ast.Call) -> bool:
    return attribute_call_on(call, "asyncio", "to_thread")


def _is_run_in_executor_without_store(call: ast.Call) -> bool:
    if not (isinstance(call.func, ast.Attribute) and call.func.attr == "run_in_executor"):
        return False
    return not any(isinstance(a, ast.Name) and a.id == "_STORE_EXECUTOR" for a in call.args)


def _asyncio_to_thread_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    return call_offenders(
        tree,
        path,
        _is_asyncio_to_thread,
        "asyncio.to_thread funnels store work to the default executor",
    )


def _atwin_executor_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    return call_offenders(
        tree,
        path,
        _is_run_in_executor_without_store,
        "run_in_executor must use _STORE_EXECUTOR, not the default",
    )


def _store_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    return _asyncio_to_thread_offenders(tree, path) + _atwin_executor_offenders(tree, path)
