"""Bare names in logging extras reach the record raw: require the log door (#2126).

The roster equality fails on a new raw site and on a stale row; a 1-for-1 swap of
two rows in one module nets zero (known limit). Attribute and call values are out of scope.
"""

from __future__ import annotations

import ast
import pathlib
from collections import Counter

from tests._walk_primitives import canonical_tree, scanned_files
from tests.chokepoint_paths import REPO_ROOT
from utils.paths import get_test_roots

#: The one log-text door: escapes every line boundary and masks URL secrets.
DOOR = "redact_urls_in_text"

#: (module path, extra key, bare name, why the value may stay raw)
EXEMPTIONS: tuple[tuple[str, str, str, str], ...] = (
    ("packages/core/src/crawlutron/config/env.py", "env_name", "env_name", "operator environment text"),
    ("packages/core/src/crawlutron/config/env.py", "env_name", "name", "operator environment text"),
    ("packages/core/src/crawlutron/config/env.py", "env_name", "name", "operator environment text"),
    ("packages/core/src/crawlutron/config/env.py", "env_name", "name", "operator environment text"),
    ("packages/core/src/crawlutron/config/env.py", "env_name", "name", "operator environment text"),
    ("packages/core/src/crawlutron/config/env.py", "env_name", "name", "operator environment text"),
    ("packages/core/src/crawlutron/config/env.py", "env_value", "raw", "operator environment text"),
    ("packages/core/src/crawlutron/config/env.py", "env_value", "raw", "operator environment text"),
    ("packages/core/src/crawlutron/config/env.py", "env_value", "raw", "operator environment text"),
    ("packages/core/src/crawlutron/config/env.py", "env_value", "raw", "operator environment text"),
    ("packages/core/src/crawlutron/config/env.py", "env_value", "raw", "operator environment text"),
    ("packages/core/src/crawlutron/config/env.py", "fallback", "default", "declared fallback default"),
    ("packages/core/src/crawlutron/config/env.py", "fallback", "fallback", "declared fallback default"),
    ("packages/core/src/crawlutron/config/env.py", "fallback", "fallback", "declared fallback default"),
    ("packages/core/src/crawlutron/config/env.py", "fallback", "fallback", "declared fallback default"),
    ("packages/core/src/crawlutron/config/env_census.py", "env_name", "name", "operator environment text"),
    ("packages/core/src/crawlutron/config/settings.py", "env_name", "name", "deepest-first chain scope"),
    ("packages/core/src/crawlutron/config/settings.py", "env_name", "key", "fixed setting key literal"),
    ("packages/core/src/crawlutron/config/settings.py", "fallback", "default", "declared fallback default"),
    ("packages/core/src/crawlutron/runtime/resource_lifecycle.py", "pending", "pending", "int count"),
    (
        "packages/core/src/crawlutron/service/async_crawl_runner.py",
        "request_id",
        "request_id",
        "minted handle",
    ),
    (
        "packages/core/src/crawlutron/service/async_crawl_runner.py",
        "request_id",
        "request_id",
        "minted handle",
    ),
    (
        "packages/core/src/crawlutron/service/async_crawl_runner.py",
        "request_id",
        "request_id",
        "minted handle",
    ),
    (
        "packages/core/src/crawlutron/service/async_crawl_runner.py",
        "request_id",
        "request_id",
        "minted handle",
    ),
    (
        "packages/core/src/crawlutron/service/async_crawl_runner.py",
        "request_id",
        "request_id",
        "minted handle",
    ),
    (
        "packages/core/src/crawlutron/service/async_crawl_runner.py",
        "request_id",
        "request_id",
        "minted handle",
    ),
    ("packages/core/src/crawlutron/service/job_recovery.py", "job_id", "job_id", "stored row id (minted)"),
    ("packages/core/src/crawlutron/service/job_recovery.py", "limit", "limit", "int limit"),
    ("packages/core/src/crawlutron/service/job_recovery.py", "rewound", "rewound", "int count"),
    ("packages/core/src/crawlutron/service/job_recovery.py", "scanned", "scanned", "int count"),
    ("packages/core/src/crawlutron/service/webhooks.py", "cap", "DELIVERIES_CAP", "int cap"),
    ("packages/core/src/crawlutron/service/webhooks.py", "cap", "DELIVERIES_CAP", "int cap"),
    ("packages/core/src/crawlutron/service/webhooks.py", "size", "cap", "int cap"),
    ("packages/core/src/crawlutron/focus.py", "index", "index", "int index"),
    ("packages/core/src/crawlutron/storage/caller_key_store.py", "action", "action", "fixed admin verb"),
    ("packages/core/src/crawlutron/storage/caller_key_store.py", "key_id", "key_id", "minted handle"),
    ("packages/core/src/crawlutron/storage/job_store_read.py", "column", "column", "fixed column literal"),
    ("packages/core/src/crawlutron/storage/job_store_state.py", "field", "field_name", "fixed field literal"),
    ("packages/core/src/crawlutron/storage/job_store_state.py", "field", "field_name", "fixed field literal"),
    ("packages/core/src/crawlutron/transport/browser_driver.py", "action", "action_type", "enum name"),
    ("packages/core/src/crawlutron/transport/browser_driver.py", "action", "action_type", "enum name"),
    ("packages/core/src/crawlutron/transport/browser_driver.py", "action_type", "action_type", "enum name"),
    (
        "packages/core/src/crawlutron/transport/browser_driver.py",
        "budget_seconds",
        "budget_seconds",
        "float seconds",
    ),
    ("packages/core/src/crawlutron/transport/browser_pool.py", "available", "available", "int count"),
    ("packages/core/src/crawlutron/transport/browser_pool.py", "index", "i", "int index"),
    (
        "packages/core/src/crawlutron/transport/browser_pool.py",
        "ram_fraction",
        "BROWSER_RAM_FRACTION",
        "float fraction",
    ),
    ("packages/core/src/crawlutron/transport/browser_pool.py", "timeout_seconds", "timeout", "float seconds"),
    (
        "packages/core/src/crawlutron/transport/classification.py",
        "error_code",
        "classification",
        "enum member",
    ),
    ("packages/core/src/crawlutron/transport/classification.py", "strategy", "strategy", "enum member"),
    ("packages/rest/src/crawlutron_rest/api/exceptions.py", "status_code", "status_code", "int status"),
    ("packages/rest/src/crawlutron_rest/main.py", "TRACEBACK", "rendered", "already redact_traceback output"),
    ("packages/safe-url/src/safe_url/host_policy.py", "env_name", "env_name", "operator environment text"),
    ("packages/safe-url/src/safe_url/host_policy.py", "env_name", "env_name", "operator environment text"),
    ("packages/safe-url/src/safe_url/host_policy.py", "env_value", "raw", "operator environment text"),
    ("packages/safe-url/src/safe_url/host_policy.py", "env_value", "raw", "operator environment text"),
    (
        "packages/core/src/crawlutron/service/watch_sweep.py",
        "reason",
        "reason",
        "a refusal-literal class name from a closed set, never a URL or a parameter value",
    ),
)

Offender = tuple[str, str, str]

#: Every declared test home (flat ``tests`` plus each member's ``tests``), resolved.
_TEST_HOMES = tuple((REPO_ROOT / root).resolve() for root in get_test_roots())


def _in_a_test_home(path: pathlib.Path) -> bool:
    """True for any declared test home, not only the flat ``tests/`` tree."""
    resolved = path.resolve()
    return any(home == resolved or home in resolved.parents for home in _TEST_HOMES)


def _key_text(key: ast.AST | None) -> str:
    """One extra key as text: a string literal's value, else its source form."""
    if isinstance(key, ast.Constant) and isinstance(key.value, str):
        return key.value
    return ast.unparse(key) if key is not None else "<unpacked>"


def _bare_names(value: ast.AST) -> list[tuple[str, str]]:
    """Every ``key: bare_name`` pair inside one extra literal, nested containers included."""
    found: list[tuple[str, str]] = []
    if isinstance(value, ast.Dict):
        for key, item in zip(value.keys, value.values, strict=True):
            if isinstance(item, ast.Name):
                found.append((_key_text(key), item.id))
            else:
                found.extend(_bare_names(item))
    elif isinstance(value, (ast.List, ast.Tuple, ast.Set)):
        for item in value.elts:
            found.extend(_bare_names(item))
    return found


def _module_offenders(path: pathlib.Path, base: pathlib.Path = REPO_ROOT) -> list[Offender]:
    """Bare names in every ``extra=`` literal of one module, test homes excluded."""
    if _in_a_test_home(path):
        return []
    module = path.resolve().relative_to(base.resolve()).as_posix()
    found: list[Offender] = []
    for node in ast.walk(canonical_tree(path)):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg == "extra":
                found.extend((module, key, name) for key, name in _bare_names(keyword.value))
    return found


def _offenders() -> Counter[Offender]:
    """The live census: one count per (module, key, name)."""
    counted: Counter[Offender] = Counter()
    for path in scanned_files():
        counted.update(_module_offenders(path))
    return counted


def _rostered() -> Counter[Offender]:
    """The exemption table as a census, keeping duplicate rows as multiplicity."""
    return Counter(row[:3] for row in EXEMPTIONS)


def _roster_drift(live: Counter[Offender], roster: Counter[Offender]) -> str | None:
    """None when the roster is exact; else the unrostered extras and the stale rows."""
    if live == roster:
        return None
    return (
        f"unrostered raw extras: {sorted((live - roster).elements())}; "
        f"stale rows: {sorted((roster - live).elements())}"
    )


def test_every_bare_name_extra_goes_through_the_log_door() -> None:
    """The roster is exact in both directions: a new raw site reds, a stale row reds."""
    drift = _roster_drift(_offenders(), _rostered())
    assert drift is None, f"wrap the value in {DOOR} or fix the table: {drift}"


def test_every_roster_row_carries_a_reason() -> None:
    """An exemption without a reason is an unread decision, not a named surface."""
    assert all(reason.strip() for _module, _key, _name, reason in EXEMPTIONS)


def test_the_detector_bites_on_a_raw_name_and_quiets_on_the_door(tmp_path: pathlib.Path) -> None:
    """RED row and QUIET rows: a narrowing either way fails here."""
    probe = tmp_path / "packages" / "core" / "src" / "probe.py"
    probe.parent.mkdir(parents=True)
    probe.write_text(
        "import logging\n\nlogger = logging.getLogger(__name__)\n\n\n"
        "def f(job_id, restore):\n"
        '    logger.warning("x", extra={"job_id": job_id, "restore": restore.value})\n',
        encoding="utf-8",
    )
    assert _module_offenders(probe, base=tmp_path) == [("packages/core/src/probe.py", "job_id", "job_id")]
    probe.write_text(
        "import logging\n\nlogger = logging.getLogger(__name__)\n\n\n"
        'def f(job_id):\n    logger.warning("x", extra={"job_id": redact_urls_in_text(job_id)})\n',
        encoding="utf-8",
    )
    assert _module_offenders(probe, base=tmp_path) == []


def test_the_roster_check_reds_in_both_directions() -> None:
    """A new raw site, a missing row and a multiplicity increase all fail the equality."""
    row: Offender = ("m.py", "job_id", "job_id")
    assert _roster_drift(Counter({row: 1}), Counter({row: 1})) is None
    assert _roster_drift(Counter({row: 1, ("m.py", "x", "y"): 1}), Counter({row: 1})) is not None
    assert _roster_drift(Counter(), Counter({row: 1})) is not None
    assert _roster_drift(Counter({row: 2}), Counter({row: 1})) is not None
