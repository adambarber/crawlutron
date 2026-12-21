from __future__ import annotations

from typing import TYPE_CHECKING

from crawlutron_extract.url_carrier import project_reference
from safe_url.address_class import AddressClass, classify

if TYPE_CHECKING:
    # Annotation-only under the deferred-annotation law: the runtime namespace
    # carries no undeclared re-export (#604).
    from safe_url.host_policy import HostPolicy
    from safe_url.normalized_url import NormalizedUrl

__all__ = ["filter_js_endpoints", "is_public_ip_value"]


def is_public_ip_value(value: str) -> bool:
    """Whether a host string is safe for public egress. Unlike the host policy's
    check this is asked of a *resolved* address, so a string that is not an
    address at all is not public here.
    """
    return classify(value) is AddressClass.PUBLIC


def filter_js_endpoints(
    endpoints: list[dict[str, str]],
    *,
    resolve_against: NormalizedUrl | None = None,
    policy: HostPolicy,
) -> list[dict[str, str]]:
    """The single egress filter for the JS-endpoint door: raw-first, then policy admission."""
    return [
        {**endpoint, "url": clean.text}
        for endpoint in endpoints
        if (
            clean := project_reference(
                str(endpoint.get("url", "")),
                base=resolve_against,
                policy=policy,
                keep_fragment=True,
            )
        ).refusal
        is None
        and clean.resolved is not None
    ]
