"""The one process entry every documented generator shares, so the guard lives in one place."""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from typing import cast


def run_as_program(namespace: Mapping[str, object]) -> None:
    """Exit with the module's own status when it was started as a program; otherwise return.

    A module ends with ``run_as_program(globals())``, which replaces the
    ``if __name__ == "__main__":`` block every entry point used to repeat.
    """
    if namespace.get("__name__") != "__main__":
        return
    main = cast(Callable[[list[str]], int], namespace["main"])
    raise SystemExit(main(sys.argv[1:]))
