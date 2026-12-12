"""The runtime apt layer's font packages: removal is unproven, so they stay.

An amd64 run with both absent still resolved every sampled family, so no render
probe can red on their removal -- this row is the only place the choice is pinned.
"""

from __future__ import annotations

from tests._image_contract import DOCKERFILE_PATH, read_tracked


def _apt_install_command(text: str) -> str:
    """The one apt install invocation with its line continuations joined.

    A per-line scan reads only the first physical line, so a package named on a
    continuation line would be invisible -- the hollow-guard shape.
    """
    lines = text.splitlines()
    start = next((index for index, line in enumerate(lines) if "apt-get install" in line), None)
    assert start is not None, "the service image runs no apt install"
    joined: list[str] = []
    for line in lines[start:]:
        joined.append(line)
        if not line.rstrip().endswith("\\"):
            break
    return " ".join(line.rstrip().rstrip("\\") for line in joined)


def test_the_runtime_apt_layer_keeps_the_system_fonts() -> None:
    """Kills the drop-the-fonts mutant, which the arc tried and reversed.

    Both packages were removed and an amd64 render still resolved every sampled
    family, so removal is unproven rather than measured; the layer keeps them.
    """
    install = _apt_install_command(read_tracked(DOCKERFILE_PATH))
    assert "fonts-noto-core" in install, f"non-Latin faces are gone: {install!r}"
    assert "fonts-liberation" in install, f"metric-compatible Latin faces are gone: {install!r}"
