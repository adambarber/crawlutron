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

`redact_url()` masks a URL component whole with `redacted_marker()` whenever a field piece
carries a secret-named candidate before any top-level `=` or `:` run, a pair-shaped valueless
name, authority userinfo, or ambiguous encoding. An incomplete delimiter scan (unmatched,
mismatched, unclosed, quote-plus-stack, or split-name wrapper) fails closed as an unresolved
candidate on the shared scanner boundary, so the whole affected URL component or text token
masks; a wrapped core whose projection is masked or unparseable always masks. Split names such
as `pa(ssword=S3CR3TXYZ` and `to)ken:S3CR3TXYZ` mask whole. Matched wrappers and lone closing
delimiters stay quiet; unmatched benign wrappers are documented accepted overmask residuals,
not quiet rows. A path is scanned when it is pair-shaped (`&`, `;`, `=`, `:`) or
`mask_path=True`. One typed URL identity (`url_identity.py`), one credential predicate
(`credential.py`), one shared pair candidate grammar (`secret_pairs.py`), one typed delimiter
completeness scanner (`text_delimiters.py`), one typed token decision owner (`TokenDecision`,
`TokenAction`, `MaskSuffix`, `_decide_token` in `text_span_model.py`), and one linear text
pass (`text_redaction.py`, with lexical spans in `text_spans`) feed both projections and
admission. `redact_urls_in_text()` and `mask_urls_for_display()` mask any whole
ASCII-whitespace token carrying one. Quiet input is returned byte-identically: no secret name
means no decode, split or re-encode (#1989), so `?q=hello%26world`, `?q=100%25` and `?q=%zz`
survive verbatim. A candidate name that still carries a percent after bounded name decoding
is ambiguous and fails closed (#2386, #2435); encoded ambiguous fragments such as
`%23page%3D2` are accepted overmask residuals.

A typed open pair is either a secret `AssignmentKind.OPEN` token or a URL projection whose
last non-empty component leaves an empty separator value (`?q=token:`, `?q=token=`, path and
fragment forms); both text doors consume the adjacent value span while `?q=hello:` stays
byte-identical and `?q=token:;`, `?q=token:.` keep their existing exact rows. A masked URL,
path or quoted token whose trailing `:` has no typed open pair preserves the sentence colon as
`[REDACTED]:` and keeps following prose and the next line intact; a wrapped masked token with
trailing `.` keeps `[REDACTED].`. Closed values (`?token=s3cret:`) are never open pairs.
Authority hostports use a typed structural decision: a valid `HostPort(host, numeric_port)`
colon stays a quiet residual (`https://token:123/x`, `password:443`, `token.example:8080`),
while malformed, non-numeric, multiple-colon, userinfo, delimiter, percent and `=;&` forms
route through the shared authority pair scan (`token:bad`, `token:123:456`, `token=1`,
`token;1`, `token%3A1` mask). An absolute decoded-space path stays byte-identical and is admitted `Accepted`
(`https://e.test/img/a%20b.png`); an absolute path with a query tail masks the query to
`https://e.test/a%20b.png?[REDACTED]` and admission refuses `FindingRefusal`
(`https://e.test/a%20b.png?page=2`). Relative forms `img/a%20b.png` and
`a%20b.png?page=2` project as `<unparseable-url>`, admission refuses
`unsupported_scheme`, and both text doors mask them to `[REDACTED]`.

```python
from safe_url import redact_url

redact_url("https://x.test/p?token=abc&a=1")  # 'https://x.test/p?[REDACTED]'
redact_url("https://x.test/p?q=hello%26world")  # 'https://x.test/p?q=hello%26world'
redact_urls_in_text("see https://x.test/p?token=abc now")  # 'see [REDACTED] now'
```

### Named residual boundaries (base contract, kept verbatim)

These boundaries are named rather than claimed closed: a path-only secret word without a
pair shape stays byte-identical unless `mask_path=True` (`https://e.test/sk_live_abc/report`);
an empty userinfo `https://@host/x` is base-quiet and stays quiet (non-empty userinfo masks);
text doors scan one ASCII-whitespace token at a time, so an open pair consumes the adjacent
value token while later whitespace-separated fragments stay, and a credential split across
whitespace is not rejoined; wire serializers intentionally echo the admitted raw URL in
`original_url`, `normalized_url`, `final_url`, `next_page_url`, extraction metadata `url`,
and metadata `source_url`. The exact rows live in
`tests/test_wire_url_raw_residual.py`, `test_url_redaction_chokepoint.py`
(path-only residual), and `test_secret_pairs_closure.py` (quiet and grammar matrix); every
other projection routes through this package under these boundaries.

Closure claims map to proof rows: shared pair grammar, encodings, wrappers and quiet
components to `test_secret_pairs_closure.py`; fail-closed unmatched, mismatched, unclosed,
quote-plus-stack, encoded wrappers and trailing-separator parity to
`test_failclosed_wrapper_matrix.py`; all 19 wrapper × malformed-core rows, split-name roster,
sentence colon/open-pair and quiet rows to `test_redaction_closure_matrix.py`; CLI, webhook
admission, watch dump, MCP, extraction carriers and trees to `tests/test_secret_pairs_doors.py`
and `tests/test_redaction_closure_doors.py`; linear nested wrappers, quote-plus-stack, unmatched
depth (20→40, 40→80, 80→160), mixed rosters, wrapped values, deep URL components, authority
trouble and separator runs to `test_text_work_shape.py` (bound `140*length+2048` from measured
nested 70-72, unmatched up to 107 and quote+stack 110-115 events/char); delimiter, assignment
and span semantics to `test_text_delimiter_matrix.py`, `test_text_assignment_matrix.py` and
`test_text_span_matrix.py`; authority structural rows to `test_url_syntax.py`; public surface
budgets to `tests/invariants/test_public_surface.py`.

## Where it sits

- Imports nothing from this workspace: it is a leaf whose only dependencies are two
  pinned hard requirements, `regex==2026.12.10` and `publicsuffixlist==1.1.2.20261101`.
  Both are required — there is no extras surface and no degraded path, because a
  heuristic public-suffix guess changes policy site-grouping.
- Imported by `crawlutron-extract` (same-site detection), `crawlutron-core` (admission,
  pinning, robots scoping) and `crawlutron-rest` (bind posture and target refusals).

## Install

`crawlutron-safe-url` is a wheel on the workspace's own index; inside this repository
install the workspace instead of the wheel. Its public surface is `safe_url.__all__` (35
names: the admission doors, the policy and egress knobs, the bounded-regex guard, the
redaction helpers including `credential_finding` and `redact_url`, and `AddressClass`), and
the package ships `py.typed`. `project_url` is defined in `safe_url.projection` and imported as a module-level helper
by `safe_url.url_redaction`; it is not a package export.

## License

MIT. See the repository's `LICENSE`.
