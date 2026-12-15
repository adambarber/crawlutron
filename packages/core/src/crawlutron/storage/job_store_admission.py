"""The one admit decision that sees both representations of a live request.

An async request is its durable row, a sync request its slot; both are counted inside the
insert's ``BEGIN IMMEDIATE``, so neither is ever counted twice or zero times (#2258).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from crawlutron.models.quota_count import validated_quota
from crawlutron.storage import quota_terms

if TYPE_CHECKING:
    import sqlite3

__all__ = ["RowAdmission", "admit_row"]


@dataclass(frozen=True, slots=True)
class RowAdmission:
    """The policy bound a row-backed admit must honour, or 0 for no policy limit."""

    max_concurrency: int = 0


def admit_row(conn: sqlite3.Connection, admission: RowAdmission, owner: str, *, job_id: str = "") -> None:
    """Refuse the admit when the caller's live rows and slots fill the bound.

    ``job_id`` is the row this insert owns: a replay of an existing request rewrites that row
    and must not be refused by counting it as a second live request.
    """
    bound = validated_quota(admission.max_concurrency)
    if bound == 0:
        return
    quota_terms.require_capacity(conn, owner, bound, time.time(), exclude_job_id=job_id)
