# crawlutron-safe-url — URL admission, and the only way a URL becomes dialable

`safe_url` admits an untrusted URL string as a `NormalizedUrl`, or refuses it with a named
reason. It canonicalizes scheme, host, and path; strips tracking parameters and fragments;
resolves the registrable site; applies host and destination-port policy; classifies the
address as public or private; compiles untrusted regexes with a bound; and redacts
credentials. Every fetch layer in this workspace takes a `NormalizedUrl`, never a `str`
— `resolve_and_pin_host`, the cookie jar, the cache and the document extractor all name
that type — so this package is the single place where a URL turns into a value something
may dial.

It is not a fetcher: it performs no DNS resolution, opens no socket, and holds no opinion
about a response. Admission says *which* URLs and *which* destinations are permitted; a
caller that dials owns address pinning and everything after the first byte.

## The admission door

```python
from safe_url import HostPolicy, NormalizedUrl

policy = HostPolicy.from_strings("example.com,*.trusted.example", "*.ads.example")
url = NormalizedUrl("HTTPS://Example.COM:443/a/b/?utm_source=x#frag", policy=policy)

url.raw  # 'https://example.com/a/b/' — tracking param and fragment gone
url.host  # 'example.com'
url.site  # 'example.com'
```

`NormalizedUrl(raw, *, policy)` takes the policy keyword-only and required: there is no
policy-free construction, so a URL cannot exist without the policy that admitted it.
Inputs that should be reported rather than raised go through
`admit_with_reason(candidate, *, policy)`, which returns `(NormalizedUrl | None, str | None)`
and never raises on a policy refusal:

```python
from safe_url import admit_with_reason

admit_with_reason("ftp://x.test/", policy=policy)  # (None, 'unsupported_scheme')
```

`classify(host)` answers the destination question on its own, as one of the
`AddressClass` members: `PUBLIC`, `PRIVATE`, `LOOPBACK`, `LINK_LOCAL`, `CGNAT`,
`UNIQUE_LOCAL`, `NAT64`, `MULTICAST`, `UNSPECIFIED`, `RESERVED`, `NOT_AN_ADDRESS`.

## Refusals

A refusal is a `ValueError` carrying one of eleven literals, enumerated by
`refusal_literals()`. Any other `ValueError` out of this package is a defect, not a
refusal — match the literal.

| Reason | Raised when |
| --- | --- |
| `unsupported_scheme` | The scheme is not `http`/`https`. |
| `invalid_url` | Not an absolute URL, contains a raw control character, or a query exceeds the 8192-character / 256-field parse bound. |
| `invalid_idn_host` | The host fails IDNA/punycode canonicalization. |
| `ipvfuture_refused` | The bracketed host is IPvFuture (`[v1.…]`), which has no address class. |
| `userinfo_refused` | The URL carries `user:pass@`. Credentials live origin-scoped in policy, never in a URL. |
| `invalid_port` | The destination is not an integer in 1–65535. |
| `port_denied` | The destination is in the deny set (shell, mail, SMB, database, cache, admin defaults) or an operator deny list. |
| `port_not_allowed` | The destination is outside an exclusive port allow list. |
| `host_denied` | The host matches a deny pattern. |
| `host_not_allowed` | The host matches no allow pattern. |
| `private_network_target` | The host is loopback, private, link-local, or otherwise non-public, and the hatch is off. |

The private-target hatch is `SAFE_URL_ALLOW_PRIVATE_TARGETS` (`DEFAULT_PRIVATE_TARGET_ENV`),
read through `EgressContext`; `allow_private_targets(*, context=None)` is the reader and
`is_loopback_bind(host)` decides whether an exposed bind may inherit it. A service must
not turn the hatch on for a bind that anonymous callers can reach.

## The regex guard

Caller-supplied patterns are untrusted input, so they never reach `re` directly.
`compile_bounded(pattern, *, max_len=256)` refuses a pattern longer than
`MAX_PATTERN_LENGTH` with `UnsafePattern`, and `match_bounded(...)` runs a compiled
pattern under `DEFAULT_MATCH_TIMEOUT_SECONDS` (0.5 s), raising `RegexTimeout` instead of
letting a catastrophic backtrack hold the loop. Both refusals are exceptions a caller is
meant to catch by name.

## Redaction is part of the contract

`redact_url()`, `redact_urls_in_text()` and `mask_urls_for_display()` mask query, path,
fragment and authority components through a bounded decode closure (`unquote_plus`,
`unquote`, `html.unescape`, bound 4): an unstable closure or changed pair structure
fails closed with the whole-component mask. Free-text `name=value`/`;name=` tokens,
authority hostport pair syntax (`host;token=...`, encoded `;token%3D...`) and well-formed
protocol-relative URLs use the same chokepoint. Inputs with no usable scheme return
`<unparseable-url>` (never a fabricated scheme), while a malformed protocol-relative URL
runs the same component predicate and stays schemeless. Fragments are dropped by default
(`keep_fragment=False`), including through the unparseable branch; a kept fragment is
masked by its own component predicate. `secret_query_parameter()` shares that predicate
for admission, so quiet names survive byte-identically (`host;page=2`, `page=2`,
`/p/q=hello`) while a refusal can be logged verbatim:

```python
from safe_url import redact_url

redact_url("https://x.test/p?token=abc&a=1")  # 'https://x.test/p?token=[REDACTED]&a=1'
redact_url("https://host;token=abc")  # 'https://host;token=[REDACTED]'
redact_url("https://host;token%3Dabc")  # 'https://[REDACTED]'
redact_url("//[::1?token=abc")  # '//[::1?token=[REDACTED]'
redact_url("not a url at all")  # '<unparseable-url>'
redact_url("https://x.test/p#frag")  # 'https://x.test/p'
redact_url("https://x.test/p#frag", keep_fragment=True)  # 'https://x.test/p#frag'
```

## Where it sits

- Imports nothing from this workspace: it is a leaf whose only dependencies are two
  pinned hard requirements, `regex==2026.11.30` and `publicsuffixlist==1.1.2.20261101`.
  Both are required — there is no extras surface and no degraded path, because a
  heuristic public-suffix guess changes policy site-grouping.
- Imported by `crawlutron-extract` (same-site detection), `crawlutron-core` (admission,
  pinning, robots scoping) and `crawlutron-rest` (bind posture and target refusals).

## Install

`crawlutron-safe-url` is a wheel on the workspace's own index; inside this repository
install the workspace instead of the wheel. Its public surface is `safe_url.__all__` (35 names:
the admission doors, the policy and egress knobs, the bounded-regex guard, the redaction
helpers including `secret_query_parameter`, and `AddressClass`), and the package ships
`py.typed`.

## License

MIT. See the repository's `LICENSE`.
