"""Discovery advertisement of the loaded policy file's recorded sha256."""

from __future__ import annotations

from typing import Protocol

from crawlutron.config.policy_file import PolicyFile
from crawlutron.config.settings_cache import get_cached_policy_file


class PolicySource(Protocol):
    """What discovery needs from a loaded policy file: its recorded sha256."""

    @property
    def sha256(self) -> str:
        """The recorded sha256 digest of the loaded policy file."""
        ...


def cached_policy_file() -> PolicyFile | None:
    """The policy file this process loaded, or None when none is configured."""
    return get_cached_policy_file()


def policy_file_sha256(policy_file: PolicySource | None) -> str | None:
    """The advertised digest of a loaded policy file, or None when none is loaded."""
    return None if policy_file is None else policy_file.sha256
