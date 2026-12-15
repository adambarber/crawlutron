"""The failure an upstream fetch raises, carrying its own kind.

``gh`` answers a missing repository and an exhausted quota with the same shape of
message, so the kind travels with the error instead of being re-derived later.
"""

NOT_FOUND = "not-found"
RATE_LIMITED = "rate-limited"
UNAVAILABLE = "unavailable"

KINDS = frozenset({NOT_FOUND, RATE_LIMITED, UNAVAILABLE})


class UpstreamError(RuntimeError):
    """A fetch that did not answer: a 404, an exhausted quota, or a bad response."""

    def __init__(self, kind: str, detail: str) -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail
