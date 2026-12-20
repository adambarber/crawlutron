"""The one innermost-test-frame walk shared by the leak ledger and the DNS test double."""

from __future__ import annotations

import sys
from types import FrameType

FrameOwner = tuple[str, str]


def innermost_test_frame(excluded_module: str) -> FrameOwner | None:
    """The innermost ``tests`` frame outside ``excluded_module``, walking frame identity."""
    frame: FrameType | None = sys._getframe(1)
    while frame is not None:
        module = str(frame.f_globals.get("__name__", ""))
        if module != excluded_module and module.split(".")[0] == "tests":
            return module, frame.f_code.co_name
        frame = frame.f_back
    return None
