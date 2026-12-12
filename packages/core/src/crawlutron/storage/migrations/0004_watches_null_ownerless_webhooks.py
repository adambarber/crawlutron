"""Null the webhook target of ownerless watch rows: the anonymous relay is closed.

Registration refuses an ownerless webhook now (#1151); this purges the rows
registered before the refusal, leaving them as ordinary poll-only watches.
"""

from crawlutron.storage.migrations.runner import migration_step as step

__depends__ = {"0003_watches_add_claimed_at"}


def apply_step(conn) -> None:
    """The target is a credential-shaped destination with no identity behind it:
    clearing it is the point, and there is nothing to restore on rollback."""
    conn.execute("UPDATE watches SET webhook_url = NULL WHERE owner = '' AND webhook_url IS NOT NULL")


steps = [step(apply_step)]
