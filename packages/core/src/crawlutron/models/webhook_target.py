"""WebhookTarget: the admitted, secret-carrying webhook destination (#599).

The raw URL is admitted through the ONE SSRF chokepoint; every projection is
redacted, and the raw URL escapes only via ``delivery_url()`` at the POST site.
"""

from __future__ import annotations

from dataclasses import dataclass

from safe_url import HostPolicy, NormalizedUrl
from safe_url.secret_name_opinion import NameSink
from safe_url.url_admission import (
    FindingRefusal,
    LiteralRefusal,
    admission_refusal_message,
    admit_checked_url,
)
from safe_url.url_redaction import redact_url

_WEBHOOK_DETAIL = "webhook auth is policy credentials, never URL params"


@dataclass(frozen=True, slots=True)
class WebhookTarget:
    """One webhook destination: admitted at construction, redacted by default.

    Build one at the door (where a host policy exists); the constructor's
    ``NormalizedUrl`` admission IS the SSRF validation -- no second dialect.
    """

    target: NormalizedUrl

    @classmethod
    def admit(cls, raw: str, *, host_policy: HostPolicy) -> WebhookTarget:
        """Admit a raw webhook URL through the shared SSRF chokepoint.

        Userinfo is refused by NormalizedUrl's ``userinfo_refused`` law; a secret-
        named query parameter is refused too (it would persist plaintext at rest).
        """
        outcome = admit_checked_url(raw, policy=host_policy, sink=NameSink.LOG)
        if isinstance(outcome, LiteralRefusal):
            raise ValueError(outcome.reason)
        if isinstance(outcome, FindingRefusal):
            raise ValueError(
                admission_refusal_message("webhook URL", outcome.finding, detail=_WEBHOOK_DETAIL)
            )
        return cls(target=outcome.url)

    def delivery_url(self) -> str:
        """The raw admitted URL, ONLY for the code that actually delivers."""
        return self.target.raw

    def redacted(self) -> str:
        """The log/metric/wire form: the whole path masked, plus query and userinfo.

        A delivery URL's path IS its credential, and the word before the secret is
        the vendor's -- so no vocabulary is consulted and no path ever survives.
        """
        return redact_url(self.target.raw, mask_path=True)

    def __str__(self) -> str:
        return self.redacted()

    def __repr__(self) -> str:
        return f"WebhookTarget({self.redacted()!r})"


__all__ = ["WebhookTarget"]
