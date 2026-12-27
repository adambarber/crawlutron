"""The derived pool ceiling must satisfy the pool/admission bound on the reference box.

README + pressure_sizing declare the invariant; the reference box is the 3 GiB
compose mem_limit the README quotes. Written red: 100/20 starved admission.
"""

from __future__ import annotations

import pathlib
from unittest.mock import patch

import crawlutron.config.pool_sizing as sizing_mod
from crawlutron.runtime.pressure_sizing import derive_browser_pool_size, max_http_concurrency_for
from tests.chokepoint_paths import REPO_ROOT
from tests.invariants._env_knobs import documented_env_values

_REFERENCE_LIMIT = 3 * 1024 * 1024 * 1024
_POOL_KNOBS = frozenset({"CRAWLUTRON_HTTP_MAX_CONNECTIONS", "CRAWLUTRON_HTTP_MAX_KEEPALIVE"})


class _FakeStats:
    total_bytes = _REFERENCE_LIMIT


def _documented_pool_knobs(root: pathlib.Path = REPO_ROOT) -> list[str]:
    """Pool knobs active in ``.env.example``, through the one shared parser."""
    documented = documented_env_values((root / ".env.example").read_text(encoding="utf-8"))
    return [name for name in documented if name in _POOL_KNOBS]


def test_the_derived_pool_satisfies_the_admission_bound():
    """The pool ceiling is now derived, so the invariant is checked on the derivation."""
    with patch.object(sizing_mod, "read_memory_stats", lambda: _FakeStats()):
        pool = sizing_mod.default_http_max_connections()
        keepalive = sizing_mod.default_http_keepalive()
        admission = max(
            1,
            max_http_concurrency_for(_REFERENCE_LIMIT, derive_browser_pool_size(_REFERENCE_LIMIT)),
        )
    assert pool >= admission, f"pool ({pool}) starves admission ({admission})"
    assert keepalive == max(20, min(128, pool // 2)), "keepalive does not track half the pool"


def test_the_pool_is_not_a_documented_knob():
    """The two pool keys were removed: a documented key with no consumer is a dead knob."""
    assert _documented_pool_knobs() == []


def test_documented_pool_knobs_ignore_commented_and_spaced_keys(tmp_path: pathlib.Path) -> None:
    """Active exact names only: comments and spaced keys are ignored, exact list returned.

    Kills M-pool-bound-whole-file-regex: a whole-file regex matches commented and spaced knobs.
    """
    (tmp_path / ".env.example").write_text(
        "# CRAWLUTRON_HTTP_MAX_CONNECTIONS=99\n"
        "CRAWLUTRON_HTTP_MAX_CONNECTIONS = 77\n"
        "CRAWLUTRON_HTTP_MAX_KEEPALIVE=5\n"
        "CRAWLUTRON_OTHER_KNOB=3\n",
        encoding="utf-8",
    )
    assert _documented_pool_knobs(tmp_path) == ["CRAWLUTRON_HTTP_MAX_KEEPALIVE"]
