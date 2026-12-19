"""SSRF-safe URL admission: NormalizedUrl, HostPolicy, credential-safe redaction."""

from __future__ import annotations

from safe_url.address_class import AddressClass, classify, is_loopback_bind
from safe_url.egress_context import (
    DEFAULT_PRIVATE_TARGET_ENV,
    EgressContext,
    configure_egress_context,
    default_egress_context,
)
from safe_url.host_canonical import idna_host, punycode_host
from safe_url.host_policy import (
    HostPolicy,
    allow_private_targets,
    host_egress_reason,
    host_policy_reason,
    reset_private_target_memo,
)
from safe_url.normalized_url import NormalizedUrl, admit_or_none, admit_with_reason, refusal_literals
from safe_url.registrable_domain import is_public_suffix, registrable_domain
from safe_url.safe_regex import (
    DEFAULT_MATCH_TIMEOUT_SECONDS,
    MAX_PATTERN_LENGTH,
    BoundedPattern,
    RegexTimeout,
    UnsafePattern,
    compile_bounded,
    compile_untrusted,
    match_bounded,
)
from safe_url.scope_match import scope_allows
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import (
    is_secret_name,
    redact_url,
    redact_urls_in_text,
    redacted_marker,
    secret_query_parameter,
)

__all__ = [
    "AddressClass",
    "BoundedPattern",
    "DEFAULT_MATCH_TIMEOUT_SECONDS",
    "DEFAULT_PRIVATE_TARGET_ENV",
    "EgressContext",
    "HostPolicy",
    "MAX_PATTERN_LENGTH",
    "NameSink",
    "NormalizedUrl",
    "RegexTimeout",
    "UnsafePattern",
    "admit_or_none",
    "admit_with_reason",
    "allow_private_targets",
    "classify",
    "compile_bounded",
    "compile_untrusted",
    "configure_egress_context",
    "default_egress_context",
    "host_egress_reason",
    "host_policy_reason",
    "idna_host",
    "is_loopback_bind",
    "is_public_suffix",
    "is_secret_name",
    "match_bounded",
    "punycode_host",
    "redact_url",
    "redact_urls_in_text",
    "redacted_marker",
    "refusal_literals",
    "registrable_domain",
    "reset_private_target_memo",
    "scope_allows",
    "secret_query_parameter",
]
