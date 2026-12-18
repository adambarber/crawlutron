"""The canonical form of a URL that has crossed admission: constructing one IS
admission -- scheme/host validated against policy and the egress guard, with no
other way to build it. Host and site ride the value; ``raw`` is the text form.
"""

from __future__ import annotations

import ipaddress
from urllib.parse import quote_plus, urlencode, urljoin, urlparse, urlunparse

from safe_url._query_decoding import decode_query_component, has_malformed_percent
from safe_url.host_canonical import idna_host
from safe_url.host_policy import HostPolicy, host_egress_reason, host_policy_reason
from safe_url.port_policy import PORT_SPACE
from safe_url.registrable_domain import registrable_domain
from safe_url.url_redaction import redact_url, redacted_marker, secret_query_parameter

#: Tracking/ad/social-feed infrastructure: recorded as links, never enqueued; apex
#: or any subdomain. Dotted-suffix tuple so ``endswith`` is one C-level call.
ANALYTICS_HOST_SUFFIXES = frozenset(
    {
        "google-analytics.com",
        "googletagmanager.com",
        "doubleclick.net",
        "googlesyndication.com",
        "googletagservices.com",
        "adservice.google.com",
        "facebook.net",
        "connect.facebook.net",
        "analytics.twitter.com",
        "x.com",
        "pinterest.com",
        "hotjar.com",
        "scorecardresearch.com",
        "mixpanel.com",
        "amplitude.com",
        "segment.io",
        "segment.com",
        "criteo.com",
        "pubmatic.com",
        "rubiconproject.com",
        "adroll.com",
    }
)
_ANALYTICS_DOTTED = tuple("." + s for s in ANALYTICS_HOST_SUFFIXES)

#: Non-HTML resource extensions: no further HTML links; discovery records them.
DOCUMENT_URL_EXTENSIONS = frozenset(
    {".pdf", ".csv", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".zip", ".rtf"}
)
_DOCUMENT_URL_EXTENSIONS = tuple(sorted(DOCUMENT_URL_EXTENSIONS))

#: Tracking/attribution parameters that carry no content identity; dropping them
#: canonicalizes UTM variants to one key. Bare ``ref`` stays: ambiguous, often content.
_TRACKING_PARAM_EXACT = frozenset(
    {
        "gclid",
        "gclsrc",
        "fbclid",
        "gbraid",
        "wbraid",
        "mc_cid",
        "mc_eid",
        "mkt_tok",
        "igshid",
        "_hsenc",
        "_hsmi",
        "hsctat",
    }
)


# Parse work is bounded where it happens: every caller of the constructor
# inherits the cap, and an oversized query is refused rather than truncated.
_MAX_QUERY_CHARS = 8192
_MAX_QUERY_FIELDS = 256


def _is_tracking_param(key: str) -> bool:
    k = key.lower()
    return k.startswith("utm_") or k in _TRACKING_PARAM_EXACT


#: The refusal-shaped literals ``_canonical_parts`` legitimately raises: a
#: ValueError carrying one of these IS an admission refusal; anything else is foreign.
_REFUSAL_LITERALS = frozenset(
    {
        "unsupported_scheme",
        "invalid_url",
        "userinfo_refused",
        "ipvfuture_refused",
        "invalid_port",
        "invalid_idn_host",
        # Variable-held verdicts the policy/egress/port arms raise through the
        # constructor (``raise ValueError(reason)`` at _canonical_parts:101).
        "host_denied",
        "host_not_allowed",
        "private_network_target",
        "port_denied",
        "port_not_allowed",
    }
)


def _bracketed_netloc(host: str, port: int | None) -> str:
    """Netloc with IPv6 literals re-bracketed; bare colons parse as host:port pairs."""
    host_part = f"[{host}]" if ":" in host else host
    return host_part if port is None else f"{host_part}:{port}"


#: Raw C0 controls and DEL, deleted in one linear pass to reject a wire segment.
_CONTROL_CHAR_TABLE = dict.fromkeys((*range(0x20), 0x7F))


def _reject_control_chars(text: str) -> None:
    """Refuse raw C0 controls and DEL in a wire segment (deterministic linear pass)."""
    if len(text.translate(_CONTROL_CHAR_TABLE)) != len(text):
        raise ValueError("invalid_url")


def _reject_raw_wire_controls(url: str, *, scheme: str) -> None:
    """Refuse raw whitespace/control bytes in the authority and path/query tail.

    Whitespace in the authority is not a host and urlparse drops control chars
    from path/params/query, so both checks ride the raw text before parsing.
    """
    start = url.lower().find(f"{scheme}://")
    if start < 0:
        return
    rest = url[start + len(scheme) + 3 :]
    cuts = [i for i in (rest.find(c) for c in "/?#") if i >= 0]
    boundary = min(cuts) if cuts else len(rest)
    authority = rest[:boundary]
    if any(ch.isspace() for ch in authority):
        raise ValueError("invalid_url")
    _reject_control_chars(rest)


def _parse_query_pairs(query: str) -> list[tuple[str, str, str]]:
    """Raw query fields as (decoded name, decoded value, canonical rendered field)."""
    fields = [field for field in query.split("&") if field]
    if len(fields) > _MAX_QUERY_FIELDS:
        raise ValueError("invalid_url")
    marker = redacted_marker()
    encoded_marker = quote_plus(marker, safe="")
    pairs: list[tuple[str, str, str]] = []
    for field in fields:
        raw_name, equals, raw_value = field.partition("=")
        name = decode_query_component(raw_name)
        value = decode_query_component(raw_value)
        if _is_tracking_param(name):
            continue
        if has_malformed_percent(raw_name) or has_malformed_percent(raw_value):
            rendered = field
        elif not equals and value == "":
            rendered = quote_plus(name, safe="")
            if secret_query_parameter(name) is not None:
                rendered += "="
        else:
            rendered = urlencode([(name, value)], doseq=True)
        pairs.append((name, value, rendered.replace(encoded_marker, marker)))
    pairs.sort(key=lambda pair: (pair[0], pair[1]))
    return pairs


def _canonical_query(query: str) -> str:
    """Bound parse work, drop tracking params, and sort pairs for a stable identity."""
    if len(query) > _MAX_QUERY_CHARS:
        raise ValueError("invalid_url")
    pairs = _parse_query_pairs(query)
    return "&".join(rendered for _name, _value, rendered in pairs)


def _decode_dot_pct(path: str) -> str:
    """Decode only percent-encoded dots (%2e/%2E) so dot segments are caught;
    %2F and every other percent-triad stay encoded."""
    return path.replace("%2e", ".").replace("%2E", ".")


def _remove_dot_segments(path: str) -> str:
    """RFC 3986 section 5.2.4 remove_dot_segments: strip '.' and '..' path
    segments. Keeps the path shape, preserves a trailing slash, leaves an
    empty path empty, and clamps '..' at the root instead of raising."""
    inp = path
    out = ""
    while inp:
        if inp.startswith("../"):
            inp = inp[3:]
        elif inp.startswith("./"):
            inp = inp[2:]
        elif inp.startswith("/./"):
            inp = "/" + inp[3:]
        elif inp == "/.":
            inp = "/"
        elif inp.startswith("/../"):
            inp = "/" + inp[4:]
            out = out.rsplit("/", 1)[0]
        elif inp == "/..":
            inp = "/"
            out = out.rsplit("/", 1)[0]
        elif inp in (".", ".."):
            inp = ""
        else:
            slash = inp.find("/", 1)
            if slash < 0:
                out += inp
                inp = ""
            else:
                out += inp[:slash]
                inp = inp[slash:]
    return out


def _canonical_parts(url: str, *, policy: HostPolicy) -> tuple[str, str, str, str, int | None, str, str]:
    """(canonical, scheme, host, site, port, path, query), or raise with the refusal reason."""
    # A scheme-anchored search can miss controls that urlparse later strips; scan
    # the whole raw URL first so no admitted identity differs from its wire form.
    _reject_control_chars(url)
    try:
        parsed = urlparse(url)
    except ValueError as error:
        # Malformed brackets raise urllib's non-literal "Invalid IPv6 URL"
        # before any structural check runs; map it explicitly, never leak it.
        raise ValueError("invalid_url") from error
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("unsupported_scheme")
    if not parsed.hostname:
        raise ValueError("invalid_url")
    _reject_raw_wire_controls(url, scheme=parsed.scheme)
    if parsed.username or parsed.password:
        # Userinfo is not a crawlable identity: credentials belong in
        # policy.credentials (origin-scoped), never in the URL itself.
        raise ValueError("userinfo_refused")

    scheme = parsed.scheme
    host = idna_host(parsed.hostname)
    if not host:
        # The host that reaches the policy and egress verdicts must name a target.
        raise ValueError("invalid_url")
    # A bracketed host that is not an IPv6 literal is IPvFuture (RFC 3986);
    # nothing here dials one, so refuse rather than de-bracket it into a hostname.
    if parsed.netloc.startswith("[") and ":" not in host:
        raise ValueError("ipvfuture_refused")
    reason = host_policy_reason(host, policy=policy) or host_egress_reason(host, context=policy.context)
    if reason:
        raise ValueError(reason)

    default_port = 80 if scheme == "http" else 443
    try:
        port = parsed.port
    except ValueError as error:
        # urllib's message is attacker-influenced text; the wire carries the
        # classification, never str(error).
        raise ValueError("invalid_port") from error
    if port is not None and port not in PORT_SPACE:
        # Port 0 is not a dialable identity; refusing it beats canonically admitting it.
        raise ValueError("invalid_port")
    # The destination service is part of the admitted identity: a public host on
    # 6379 is still an open relay, so the port policy runs at this one chokepoint.
    port_reason = policy.ports.reason(default_port if port is None else port)
    if port_reason:
        raise ValueError(port_reason)
    if port == default_port:
        port = None
    netloc = _bracketed_netloc(host, port)
    # Path and query are identity: a trailing colon or slash in them can name a
    # distinct resource, so only the authority segment is normalized here.
    path = _remove_dot_segments(_decode_dot_pct(parsed.path or ""))
    query = _canonical_query(parsed.query) if parsed.query else ""
    canonical = urlunparse((scheme, netloc, path, parsed.params, query, ""))
    return canonical, scheme, host, registrable_domain(host), port, path, query


class NormalizedUrl:
    """An admitted URL: canonical, and carrying its host and its site.
    Immutable and compared by canonical string, so it keys maps and caches the way
    the bare string did; ``raw`` is the one explicit place it turns back into text.
    """

    __slots__ = ("_host", "_path", "_policy", "_port", "_query", "_raw", "_scheme", "_site", "_frozen")

    def __init__(self, raw: str, *, policy: HostPolicy) -> None:
        try:
            canonical, scheme, host, site, port, path, query = _canonical_parts(raw, policy=policy)
        except ValueError as error:
            # The constructor boundary: only a refusal-shaped literal leaves as
            # itself; a foreign ValueError maps EXPLICITLY to "invalid_url".
            reason = _refusal_literal(str(error))
            raise ValueError(reason) from error
        self._raw = canonical
        self._scheme = scheme
        self._host = host
        self._site = site
        self._port = port
        self._path = path
        self._query = query
        # The policy that admitted this value travels with it, so the object can
        # re-justify itself; per-job containers run one policy, so it is the right one.
        self._policy = policy
        # Freeze last: every real slot is assigned, then post-init writes are refused.
        object.__setattr__(self, "_frozen", True)

    def __setattr__(self, name: str, value: object) -> None:
        """Refuse any attribute write after construction; construction itself
        runs unfrozen so __init__ can assign every slot."""
        if getattr(self, "_frozen", False):
            raise AttributeError(f"{type(self).__name__} is frozen after construction: cannot set {name!r}")
        object.__setattr__(self, name, value)

    @property
    def raw(self) -> str:
        """The canonical string: the wire form, the cache key, the spill field.
        Also the value's durable identity -- equality, hashing and persistence key
        on it, so two NormalizedUrls with the same canonical string are the same value.
        """
        return self._raw

    @property
    def scheme(self) -> str:
        return self._scheme

    @property
    def origin(self) -> str:
        """``scheme://host[:port]`` -- the fetch origin for robots/sitemaps."""
        default_port = 80 if self._scheme == "http" else 443
        host_part = f"[{self._host}]" if ":" in self._host else self._host
        if self._port is None or self._port == default_port:
            return f"{self._scheme}://{host_part}"
        return f"{self._scheme}://{host_part}:{self._port}"

    @property
    def host(self) -> str:
        """The canonical host, which is what the scheduler's per-host gates key on."""
        return self._host

    @property
    def site(self) -> str:
        """The registrable domain, which is what the scheduler's per-site gates key on."""
        return self._site

    @property
    def tls_hostname(self) -> str | None:
        """The hostname TLS must attest on this origin: the canonical host on
        https, else None. An IP literal attests to itself -- no SNI, no alias."""
        if self._scheme != "https":
            return None
        try:
            ipaddress.ip_address(self._host)
        except ValueError:
            return self._host
        return None

    @property
    def is_analytics_host(self) -> bool:
        """True when this URL points at tracking/ad infrastructure (apex or any subdomain)."""
        return self._host in ANALYTICS_HOST_SUFFIXES or self._host.endswith(_ANALYTICS_DOTTED)

    @property
    def is_document_url(self) -> bool:
        """True when this URL's path names a known document resource (pdf, docx, ...)."""
        return self._path.lower().endswith(_DOCUMENT_URL_EXTENSIONS)

    def crosses_origin(self, current: NormalizedUrl) -> bool:
        """Whether a hop from ``current`` to self leaves the origin (the scheme/host/port
        law). Fails toward True: a kept credential header is unrecoverable, a stripped
        one only costs a re-login.
        """
        return self.origin != current.origin

    @property
    def port(self) -> int | None:
        return self._port

    @property
    def path(self) -> str:
        return self._path

    @property
    def query(self) -> str:
        return self._query

    @property
    def policy(self) -> HostPolicy:
        """The egress posture this value was admitted under."""
        return self._policy

    def resolve_with_reason(
        self, reference: str | None, *, policy: HostPolicy | None = None
    ) -> tuple[NormalizedUrl | None, str | None]:
        """Join ``reference`` against this URL and admit it, returning the refusal reason as data."""
        if not reference:
            return None, "invalid_url"
        if policy is None:
            policy = self._policy
        try:
            return NormalizedUrl(urljoin(self._raw, reference), policy=policy), None
        except ValueError as error:
            return None, _refusal_literal(str(error))

    def resolve(self, reference: str | None, *, policy: HostPolicy | None = None) -> NormalizedUrl | None:
        """Join ``reference`` against this URL and admit it under ``policy``.
        Defaults to this URL's own policy; a caller's door passes its own policy so
        a stricter anchor never drops a link the caller admits. None on refusal.
        """
        return self.resolve_with_reason(reference, policy=policy)[0]

    def __str__(self) -> str:
        return self._raw

    def __repr__(self) -> str:
        return f"NormalizedUrl({redact_url(self._raw)!r})"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, NormalizedUrl) and other._raw == self._raw

    def __hash__(self) -> int:
        return hash(self._raw)

    @classmethod
    def __get_pydantic_core_schema__(cls, _source_type, handler):
        """Accept exactly one thing -- an already-admitted ``NormalizedUrl`` -- and render
        as the canonical string on the wire. A raw string has no policy to admit it,
        so refusing keeps admission at the constructor, the one place a policy exists.
        """
        from pydantic_core import core_schema

        def _validate(value: object) -> NormalizedUrl:
            if isinstance(value, cls):
                return value
            raise TypeError(f"{cls.__name__} is admitted by construction, not validated: pass the object")

        return core_schema.no_info_plain_validator_function(
            _validate,
            serialization=core_schema.plain_serializer_function_ser_schema(
                lambda url: url.raw, when_used="always"
            ),
        )

    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema, handler):
        """The wire form of an admitted URL is its canonical text.
        A plain-validator core schema carries no inferable JSON Schema, and the
        serializer is the truth to match; declaring it by hand keeps OpenAPI servable.
        """
        return {"type": "string"}


__all__ = [
    "ANALYTICS_HOST_SUFFIXES",
    "DOCUMENT_URL_EXTENSIONS",
    "NormalizedUrl",
    "admit_or_none",
    "admit_with_reason",
    "refusal_literals",
]


def refusal_literals() -> frozenset[str]:
    """The refusal-shaped constructor vocabulary -- the boundary's public door."""
    return frozenset(_REFUSAL_LITERALS)


def _refusal_literal(reason: str) -> str:
    """Pass a refusal-shaped literal through; map a foreign one to ``invalid_url``
    explicitly (the constructor boundary's mapping, tested by the fuzz sweep)."""
    return reason if reason in _REFUSAL_LITERALS else "invalid_url"


def admit_or_none(candidate: str | NormalizedUrl | None, *, policy: HostPolicy) -> NormalizedUrl | None:
    """Admit ``candidate`` as a public page URL, or drop it.
    A crossing value is re-admitted under the receiving policy; none escapes
    with a different policy than the door.
    """
    if isinstance(candidate, NormalizedUrl):
        if candidate.policy == policy:
            return candidate
        try:
            return NormalizedUrl(str(candidate), policy=policy)
        except ValueError:
            return None
    if not candidate or not candidate.strip():
        return None
    try:
        return NormalizedUrl(candidate.strip(), policy=policy)
    except ValueError:
        return None


def admit_with_reason(candidate: str, *, policy: HostPolicy) -> tuple[NormalizedUrl | None, str | None]:
    """Admit ``candidate`` and surface the constructor's refusal reason as data.

    One wrapper over the one constructor, so a pre-flight door cannot drift from
    the checks admission itself performs; the reason is the ValueError text.
    """
    if not candidate or not candidate.strip():
        return None, "invalid_url"
    try:
        return NormalizedUrl(candidate.strip(), policy=policy), None
    except ValueError as error:
        return None, str(error)
