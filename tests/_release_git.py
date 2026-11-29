"""Hermetic git environment for release-script scratch repositories."""

from __future__ import annotations

import os


def git_env(**overrides: str) -> dict[str, str]:
    """Strip ambient git state, global config, and inherited hooks."""
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    environment.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
    environment.update(overrides)
    return environment
