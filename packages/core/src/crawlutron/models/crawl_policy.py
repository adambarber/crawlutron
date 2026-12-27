from __future__ import annotations

from typing import Annotated, cast
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator
from pydantic.json_schema import JsonDict

from crawlutron.models.browser_profile_record import BrowserProfileRecord
from crawlutron.models.crawl_chunking_config import CrawlChunkingConfig
from crawlutron.models.crawl_extraction_method import CrawlExtractionMethod
from crawlutron.models.crawl_policy_limits import CrawlPolicyLimits
from crawlutron.models.crawl_policy_vocabulary import (
    MAX_HEADERS_PER_REQUEST,
    REQUEST_PROFILE_KEYS_JSON,
    close_browser_profile_vocabulary,
    close_request_profile_vocabulary,
    narrows_credential_scope,
)
from crawlutron.models.crawl_strategy import CrawlStrategy
from crawlutron.models.credential import Credential
from crawlutron.models.discovery_config import DiscoveryConfig
from crawlutron.models.extraction_contract import ExtractionContract
from crawlutron.models.request_profile_record import RequestProfileRecord
from crawlutron.safety.header_authority import refusal_reason
from crawlutron.safety.header_values import reject_injectable_header_name, reject_injectable_header_values
from crawlutron.vocabulary.limits import MAX_CRAWL_STRATEGIES, MAX_HEADER_VALUE_BYTES

POLICY_SCHEMA_VERSION = "2026-06-23"

#: The only schemes a crawl scope may carry: a scope is parsed into a
#: ``NormalizedUrl`` at the admission door, which admits http(s) alone.
_SCOPE_SCHEMES = frozenset({"http", "https"})


__all__ = ["CrawlPolicy", "POLICY_SCHEMA_VERSION"]


class CrawlPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Annotated[
        str,
        Field(
            description="Caller-resolved policy schema version. Use the current policy_schema_version from "
            "/v1/capabilities or /v1/agent-hints when constructing durable policy templates.",
        ),
    ] = POLICY_SCHEMA_VERSION
    strategies: list[CrawlStrategy] = Field(
        default_factory=lambda: [
            CrawlStrategy.HTTP_DECLARED_CRAWLER,
            CrawlStrategy.HTTP_CFFI_IMPERSONATE,
            CrawlStrategy.BROWSER_HEADLESS,
            CrawlStrategy.BROWSER_HEADED_WARMED,
        ],
        min_length=1,
        max_length=MAX_CRAWL_STRATEGIES,
        description="Ordered fetch execution chain. Default: HTTP_DECLARED_CRAWLER, then "
        "HTTP_CFFI_IMPERSONATE, then BROWSER_HEADLESS, then BROWSER_HEADED_WARMED. Strategies run in order, "
        "the service records every attempted strategy, and fallback stops at the first successful content "
        "result. Available fetch strategies: HTTP_DECLARED_CRAWLER (transparent direct HTTP with the "
        "service's declared crawler identity), HTTP_CFFI_IMPERSONATE (TLS-fingerprint-impersonated HTTP via "
        "curl_cffi with browser-shaped headers, for sites that reject non-browser clients), BROWSER_HEADLESS "
        "(headless Firefox rendering via Camoucat), BROWSER_HEADED_WARMED (headed Firefox with warmup URLs).",
    )
    extraction: Annotated[
        CrawlExtractionMethod,
        Field(
            description="Output/parsing pipeline applied to the content the selected fetch strategy "
            "retrieves. Orthogonal to the fetch strategy. FULL (default) runs the unified in-house "
            "pipeline for HTML main text, documents, and plain text. DOCUMENT selects the document "
            "path for PDFs and other non-HTML "
            "bodies. These are not strategies; pair any of them with any fetch strategy.",
        ),
    ] = CrawlExtractionMethod.FULL
    limits: CrawlPolicyLimits = Field(
        default_factory=CrawlPolicyLimits,
        description="Runtime limits applied to the execution plan. Omit to use service defaults from "
        "/v1/capabilities; set per request when a host needs a tighter timeout, retry budget, passive "
        "challenge wait, or discovered-link cap.",
    )
    headers: dict[str, str] = Field(
        default_factory=dict,
        max_length=MAX_HEADERS_PER_REQUEST,
        description="Optional caller-approved headers for direct HTTP strategies. Use for explicit, "
        "reviewable host policies; do not use to smuggle credentials or bypass access controls. "
        "Authorization belongs in policy.credentials, which scopes it to one origin.",
    )
    credentials: dict[str, Credential] = Field(
        default_factory=dict,
        max_length=32,
        description="Optional per-origin credentials for credentialed crawling of the caller's own sites, "
        "keyed by canonical origin (scheme://host[:port], no path). Applied as the Authorization header only "
        "for requests to that exact origin, and stripped by the redirect chokepoint on any cross-host hop.",
    )
    request_profile: RequestProfileRecord = Field(
        default_factory=lambda: cast(RequestProfileRecord, {}),
        description="Optional direct HTTP compatibility profile for HTTP_CFFI_IMPERSONATE. Supported keys: "
        "user_agent_family (for example desktop_chrome), user_agents, accept_languages, "
        "fingerprint_seed, fingerprint_rotation, cookie_jar, cookie_namespace, and cookies. "
        "cookie_jar is one of per_host, session, or none; only per_host/session apply the static "
        "cookies map (which stays inert without cookie_jar). cookie_namespace partitions the "
        "persistent jar; it is not a caller-facing knob -- keyed crawls are pinned to their key "
        "id and an anonymous crawl that declares one is refused with 422. "
        "Applied only to direct HTTP strategies and echoed in diagnostics.",
        json_schema_extra=cast(JsonDict, REQUEST_PROFILE_KEYS_JSON),
    )
    browser_profile: BrowserProfileRecord = Field(
        default_factory=lambda: cast(BrowserProfileRecord, {}),
        description="Browser interaction profile for browser strategies. Supported keys: viewport "
        "(desktop or mobile), resource_mode (full or reduced), storage_state, actions, include_html, "
        "include_markdown, include_text, include_screenshot, screenshot_selectors, "
        "auto_accept_cookie_consent (default false; when true the browser may click consent "
        "banners), lazy_scroll_steps, lazy_scroll_delay_seconds, and cookie_harvest_timeout_seconds. "
        "Viewport changes Firefox window size; reduced resource mode disables images.",
    )
    discovery: Annotated[
        DiscoveryConfig | None,
        Field(
            description="Optional discovery toggles. Set robots, sitemaps, or feeds true to enable that "
            "source; omitted or null leaves the stored discovery map empty.",
        ),
    ] = None
    chunking: Annotated[
        CrawlChunkingConfig | None,
        Field(
            description="Optional RAG chunking request. Omit or null for no chunks; set "
            "{strategy: heading_path} to return per-result chunks with stable chunk_id values, "
            "heading_path, char_offsets into markdown, and an approximate token_count.",
        ),
    ] = None
    scope: Annotated[
        str | None,
        Field(
            description="Optional crawl scope: the registrable domain (and path "
            "prefix) the crawl may follow. Accepted as a JSON string and parsed "
            "into a ``NormalizedUrl`` at the admission door, the same way every "
            "fetch target is admitted. Out-of-scope links are still reported in "
            "``discovered_links`` but are not followed by /v1/crawl or /v1/jobs. "
            "Omit or null for an unrestricted crawl; an empty or non-http(s) "
            "scope is refused as invalid_policy.",
        ),
    ] = None
    css_selector: Annotated[
        str | None,
        Field(
            description="Optional CSS selector. When provided and the body is markup, "
            "extraction targets only the matched DOM subtree and returns its text and "
            "markdown instead of the full-page main text; a body with no markup (a PDF, "
            "a JSON payload) is extracted whole. A selection is never widened back to "
            "the page: one that matches nothing yields an empty ``text``. Sending this "
            "and ``xpath`` together is a conflict, and neither is honoured.",
        ),
    ] = None
    xpath: Annotated[
        str | None,
        Field(
            description="Optional XPath expression. When provided and the body is markup, "
            "extraction targets only the matched DOM nodes and returns their text and "
            "markdown instead of the full-page main text; a body with no markup (a PDF, "
            "a JSON payload) is extracted whole. A selection is never widened back to "
            "the page: one that matches nothing yields an empty ``text``. Sending this "
            "and ``css_selector`` together is a conflict, and neither is honoured.",
        ),
    ] = None
    extraction_contracts: Annotated[
        list[ExtractionContract],
        Field(
            default_factory=list,
            max_length=16,
            description="Schema-first extraction contracts. Each contract declares a bounded "
            "JSON-Schema subset plus CSS selectors run through the existing bounded "
            "extraction pool; a schema miss is the loud per-result "
            "``contract_unsatisfied`` classification, never a silent null. "
            "Additive: omitting it leaves every wire field and byte unchanged apart "
            "from the empty ``contracts`` block per result.",
        ),
    ] = Field(default_factory=list)

    @field_validator("scope")
    @classmethod
    def _admit_only_a_parseable_scope(cls, value: str | None) -> str | None:
        """Refuse a scope nothing downstream can parse. An empty scope reads as
        unrestricted at every consumer, so an unparsed scope is a policy the door
        would accept and the crawl would silently ignore.
        """
        if value is None:
            return None
        scope = value.strip()
        if not scope:
            raise ValueError("scope must not be empty: omit it (or send null) for an unrestricted crawl")
        if any(character.isspace() or not character.isprintable() for character in scope):
            raise ValueError(
                "scope must be one absolute http(s) URL, with no whitespace or control characters"
            )
        parts = urlsplit(scope)
        if parts.scheme.lower() not in _SCOPE_SCHEMES:
            raise ValueError("scope must be an absolute http(s) URL")
        if parts.username is not None or parts.password is not None:
            raise ValueError("scope must not carry credentials; policy.credentials holds those")
        try:
            _ = parts.port
        except ValueError as exc:
            # The property is the only port check urlsplit offers, so reading it is the check.
            raise ValueError(f"scope carries an invalid port: {exc}") from exc
        if not parts.hostname:
            raise ValueError("scope must name a host")
        return scope

    @field_validator("css_selector", "xpath")
    @classmethod
    def _validate_selector_syntax(cls, value: str | None, info: ValidationInfo) -> str | None:
        # A malformed selector is a caller error surfaced here (invalid_policy at
        # the wire edge), not parked until extraction as a flaky network_error.
        from crawlutron_extract import SelectorError, validate_css, validate_xpath

        if value is None:
            return None
        try:
            if info.field_name == "css_selector":
                validate_css(value)
            else:
                validate_xpath(value)
        except SelectorError as exc:
            raise ValueError(f"{info.field_name} rejected: {exc}") from exc
        return value

    @field_validator("browser_profile")
    @classmethod
    def _close_the_browser_profile_vocabulary(cls, profile: BrowserProfileRecord) -> BrowserProfileRecord:
        return cast(BrowserProfileRecord, close_browser_profile_vocabulary(profile))

    @field_validator("request_profile")
    @classmethod
    def _close_the_request_profile_vocabulary(cls, profile: RequestProfileRecord) -> RequestProfileRecord:
        return cast(RequestProfileRecord, close_request_profile_vocabulary(profile))

    @field_validator("credentials", mode="before")
    @classmethod
    def _canonicalize_credential_origins(cls, value: object) -> object:
        """Key every credential by its canonical origin, at the read edge; the rule lives
        in ``crawlutron.admission.credentials.origin_of`` (the same function every lookup uses), so one
        rule at one site. A path-scoped or duplicate-canonical key is rejected, never narrowed.
        """
        if not isinstance(value, dict):
            return value
        from crawlutron.admission.credentials import origin_of

        canonical: dict[str, Credential] = {}
        spelling: dict[str, str] = {}
        for key, credential in value.items():
            if not isinstance(key, str) or narrows_credential_scope(key):
                raise ValueError("credentials key must be a bare origin: scheme://host[:port]")
            origin = origin_of(key)
            if origin in canonical:
                raise ValueError(
                    f"credentials keys {spelling[origin]!r} and {key!r} are both origin "
                    f"{origin!r}; one would silently replace the other"
                )
            canonical[origin] = credential
            spelling[origin] = key
        return canonical

    @field_validator("headers")
    @classmethod
    def _reject_banned_headers(cls, value: dict[str, str]) -> dict[str, str]:
        """Reject chokepoint-bypassing and credential header names, decided by
        ``crawlutron.safety.header_authority`` from one site."""
        for key in value:
            reason = refusal_reason(key)
            if reason is not None:
                raise ValueError(f"header '{key}' is not permitted in policy.headers: {reason}")
        return value

    @field_validator("headers")
    @classmethod
    def _reject_injectable_header_values(cls, value: dict[str, str]) -> dict[str, str]:
        """Refuse header NAMES and VALUES that could smuggle bytes onto the wire, and
        bound value length: the name ban keeps a caller from setting a banned
        header; this keeps a name or value from INVENTING one.
        """
        for name in value:
            reject_injectable_header_name(name)
        reject_injectable_header_values(value)
        for name, header_value in value.items():
            if len(header_value) > MAX_HEADER_VALUE_BYTES:
                raise ValueError(
                    f"header '{name}' value is not permitted: values may carry at most "
                    f"{MAX_HEADER_VALUE_BYTES} bytes"
                )
        return value
