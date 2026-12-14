"""The pytest hook surface every invocation under this rootdir shares.

pytest loads the rootdir conftest even for a package-only run
(``pytest packages/core/tests``), where ``tests/conftest.py`` never loads.
"""

from __future__ import annotations

import pytest

from tests._worker_cap import apply_worker_cap


def pytest_configure(config: pytest.Config) -> None:
    """Cap xdist workers when CRAWLUTRON_PYTEST_WORKERS asks; a no-op otherwise."""
    apply_worker_cap(config)
