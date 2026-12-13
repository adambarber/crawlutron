"""The derived pool ceiling must satisfy the pool/admission bound on the reference box.

README + pressure_sizing declare the invariant; the reference box is the 3 GiB
compose mem_limit the README quotes. Written red: 100/20 starved admission.
"""

from __future__ import annotations

import re
from unittest.mock import patch

import crawlutron.config.pool_sizing as sizing_mod
from crawlutron.runtime.pressure_sizing import derive_browser_pool_size, max_http_concurrency_for
from tests.chokepoint_paths import REPO_ROOT

_REFERENCE_LIMIT = 3 * 1024 * 1024 * 1024
_KNOB = re.compile(r"\bCRAWLUTRON_(HTTP_MAX_CONNECTIONS|HTTP_MAX_KEEPALIVE)\b")


class _FakeStats:
    total_bytes = _REFERENCE_LIMIT


def _documented_pool_knobs() -> list[str]:
    text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    return _KNOB.findall(text)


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
