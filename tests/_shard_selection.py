"""One canonical order for the shard split, the randomized order for the run.

pytest-randomly gives every process a different tie-break order; the node id is
the identity every process agrees on.
"""

from __future__ import annotations

from collections.abc import Generator

import pytest
from _pytest.config import Config
from _pytest.nodes import Item


@pytest.hookimpl(wrapper=True, trylast=True)
def pytest_collection_modifyitems(config: Config, items: list[Item]) -> Generator[None, None, None]:
    """Sort items for the split; restore the randomized order afterwards."""
    if getattr(config.option, "splits", None) is None:
        yield
        return
    randomized = {item.nodeid: position for position, item in enumerate(items)}
    items.sort(key=lambda item: item.nodeid)
    yield
    items.sort(key=lambda item: randomized[item.nodeid])
