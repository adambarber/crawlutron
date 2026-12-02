"""The job-lease API has one definition and the store inherits it."""

from __future__ import annotations

from crawlutron.storage.job_store import JobStore
from crawlutron.storage.job_store_lease import JobLease

#: The runner-lease surface every caller reaches through the store.
LEASE_API = (
    "claim_running",
    "renew_job_claim",
    "release_job_claim",
    "clear_job_claim",
    "running_claim",
    "is_job_claim_fresh",
    "retire_orphan_running",
)


def test_the_store_does_not_restate_the_lease_api() -> None:
    """Each lease method is defined once, on JobLease; the store only inherits it.

    A forwarding wrapper is a second home for the contract: its signature can drift
    from the implementation's while both still look right."""
    restated = [name for name in LEASE_API if name in vars(JobStore)]
    assert not restated, f"JobStore re-declares {restated} -- inherit JobLease instead"


def test_the_lease_mixin_owns_every_lease_method() -> None:
    missing = [name for name in LEASE_API if name not in vars(JobLease)]
    assert not missing, f"JobLease does not define {missing}"


def test_the_store_is_a_lease_owner() -> None:
    assert issubclass(JobStore, JobLease)
