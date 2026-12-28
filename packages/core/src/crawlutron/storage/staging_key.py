"""The staged result-key grammar: one owner for its spelling, parse and SQL prefix."""

from __future__ import annotations

from dataclasses import dataclass

STAGING_SQL_LIKE = "stage:%"

_PREFIX = "stage:"

__all__ = ["STAGING_SQL_LIKE", "StagingKey"]


@dataclass(frozen=True, slots=True)
class StagingKey:
    """One claim-fenced staging row identity, parsed without token ambiguity."""

    claim_token: str
    request_id: str

    def render(self) -> str:
        """The persisted request_id key holding this staged payload."""
        token = self.claim_token
        return f"{_PREFIX}{len(token)}:{token}{self.request_id}"

    @classmethod
    def parse(cls, key: str) -> StagingKey | None:
        """Parse a staged key, or None when the row is not a well-formed stage."""
        if not key.startswith(_PREFIX):
            return None
        rest = key[len(_PREFIX) :]
        length_text, sep, tail = rest.partition(":")
        if not sep or not length_text.isdigit():
            return None
        length = int(length_text)
        if length <= 0 or len(tail) <= length:
            return None
        token = tail[:length]
        request_id = tail[length:]
        return cls(claim_token=token, request_id=request_id)
