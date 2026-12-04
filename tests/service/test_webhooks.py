"""The webhook admission chokepoint: validate URL shape, then admit.

Every leg lives in ``admit_webhook_target``; target DNS is the proxy's job, and
the host policy is the caller's, so a refusal must name that policy's arm.
"""

import pytest

from crawlutron.service import webhooks
from crawlutron.service.webhooks import admit_webhook_target
from safe_url.host_policy import HostPolicy
from tests._assertions import host_resolves_to
from tests._policy_factories import host_policy_for

TARGET = "https://receiver.example/hook"


async def test_admit_refuses_non_https_scheme():
    """Leg 1: a non-https callback is refused before any DNS or admission work."""
    with pytest.raises(ValueError, match="https://"):
        await admit_webhook_target("http://receiver.example/hook", host_policy=HostPolicy.unrestricted())


async def test_admit_does_not_resolve_the_target(monkeypatch):
    """Leg 2: shape admission never calls the resolver; the proxy owns DNS."""

    def refuse(*args, **kwargs):
        raise AssertionError("webhook admission must not resolve its target")

    monkeypatch.setattr("socket.getaddrinfo", refuse)
    target = await admit_webhook_target(
        "https://evil.example.com/callback", host_policy=HostPolicy.unrestricted()
    )
    assert target.delivery_url() == "https://evil.example.com/callback"


async def test_admit_refuses_userinfo(monkeypatch):
    """Leg 3: admission refuses userinfo in the URL (NormalizedUrl's law)."""
    with host_resolves_to(monkeypatch, "8.8.8.8"), pytest.raises(ValueError, match="userinfo"):
        await admit_webhook_target(
            "https://user:pass@example.com/hook", host_policy=HostPolicy.unrestricted()
        )


async def test_admit_admits_https_public_target(monkeypatch):
    """A https public target passes all three legs and returns the admitted target."""
    with host_resolves_to(monkeypatch, "8.8.8.8"):
        target = await admit_webhook_target(
            "https://webhook.example.com/cb", host_policy=HostPolicy.unrestricted()
        )
    assert target.delivery_url() == "https://webhook.example.com/cb"


@pytest.mark.parametrize(
    ("allowed", "denied", "reason"),
    [("", "receiver.example", "host_denied"), ("allowed.example", "", "host_not_allowed")],
    ids=["denied-host", "not-allowed-host"],
)
async def test_admit_refuses_a_target_the_host_policy_excludes(allowed, denied, reason):
    """Leg 4: an explicit policy refuses the target, and the verdict names its arm."""
    with pytest.raises(ValueError, match=f"^{reason}$"):
        await admit_webhook_target(TARGET, host_policy=host_policy_for(allowed, denied))


async def test_admit_admits_the_same_target_under_an_unrestricted_policy():
    """The positive control: the refusal above is the policy, not the URL's shape."""
    target = await admit_webhook_target(TARGET, host_policy=HostPolicy.unrestricted())
    assert target.delivery_url() == TARGET


async def test_admit_consults_the_policy_leg_with_the_callers_policy(monkeypatch):
    """The door hands the caller's policy to the validating leg, before admitting."""
    seen: list[HostPolicy] = []
    original = webhooks.validate_webhook_url_async

    async def recording(url: str, *, host_policy: HostPolicy) -> None:
        seen.append(host_policy)
        await original(url, host_policy=host_policy)

    monkeypatch.setattr(webhooks, "validate_webhook_url_async", recording)
    policy = host_policy_for("", "receiver.example")
    with pytest.raises(ValueError, match="^host_denied$"):
        await admit_webhook_target(TARGET, host_policy=policy)
    assert seen == [policy]
