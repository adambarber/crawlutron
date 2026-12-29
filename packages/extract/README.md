# crawlutron-extract — bounded, deterministic content extraction

One call turns a byte stream plus a content type into a single `Extraction`: capped
text/markdown, links, frames, forms, tables, schema records, a quality grade, and
degradation flags. HTML, office containers (DOCX/XLSX/PPTX/EPUB), text formats
(CSV/JSON/XML), and a PDF text sweep all go through the same door, and every cap is a
declared `ExtractLimits` field rather than an implicit one.

It is not a crawler, a fetcher, or a browser. There is no network I/O, no DNS, no JS
execution, and no OCR; nothing is kept between calls. It never raises on hostile input —
malformed bytes yield `quality="failed"` (or a lower grade) with a flag naming why.

## The door

```python
from crawlutron_extract import extract

html = b"<html><body><main><h1>Hi</h1><p>" + b"paragraph text " * 30 + b"</p></main></body></html>"
result = extract(html, "text/html")

result.quality.value  # 'high' — main content, above RICH_TEXT_FLOOR
len(result.links)  # 0 — this document has no links
result == extract(html, "text/html")  # True — same bytes, same result
```

The door is
`extract(content: bytes, content_type: str, *, url: str | None = None, limits: ExtractLimits = DEFAULT_LIMITS, selectors: Selectors | None = None) -> Extraction`:
the two inputs are positional, the page URL, the limits and the selection are
keyword-only, and `url` is used only to resolve relative links. `extract` is the single
entry point for every format. It:

* never raises — hostile or malformed input yields a graded result plus a flag,
* refuses input above `limits.max_input_bytes` (`input_refused`),
* dispatches by content type to the HTML, office, PDF, or text-format path,
* returns a fresh, deterministic `Extraction` on every call (two calls on the same bytes
  are byte-identical),
* narrows to what `selectors` matched when one is supplied, and names every way a
  selection cannot be honoured instead of returning the page unselected,
* admits every link through `crawlutron-safe-url` (`NormalizedUrl`) and counts refusals in
  `links_refused`; DNS pinning stays the caller's job.

Install the workspace rather than the wheel; `crawlutron-extract` declares no extras, and
its version is owned by release-please.

## Selection

A caller narrows the extraction to the markup it names with one vocabulary per request:

```python
from crawlutron_extract import Selectors, extract

result = extract(html, "text/html", selectors=Selectors(css_selector="main article"))
```

`selectors` carries `css_selector` or `xpath`, never both (a request with both is refused
as `selector_conflict` rather than silently preferring one). The expression is validated
before any DOM work, resolved against the bounded tree (`max_dom_nodes`,
`max_dom_depth`), and the matched subtrees are the whole input: text, markdown, links,
frames, tables and schema records come from the match, and the shared chrome predicate
and secret-control withholding run exactly as they do for the whole page. A narrowed
result names its vocabulary in `metadata["selection"]` (`"css"` or `"xpath"`).

Every way a selection can fail to apply is a named flag, never the page returned as if it
had been narrowed: `selector_no_match`, `selector_invalid` and `selector_conflict` are
`FAILED` extractions with empty text, `dom_cap` is the truncated-extraction report,
`selection_suppressed` marks a match that was all page chrome, and
`selector_ignored` marks a body with no markup to scope (PDF, office container, CSV,
JSON, plain text), where the dispatched extraction comes back unchanged. The flag table
below is the complete roster, so a zero-text success is never mistaken for a narrowed
one: the package says which refusal it made.

`extract_selected(html, selectors, *, limits=None, metadata=None) -> Extraction` is the
same path as a door, for a caller that already holds decoded HTML.

## Where it sits

- Imports `crawlutron-safe-url` (link admission; its own closure `regex` and
  `publicsuffixlist` is hard), `pdfminer.six` (PDF text sweep), and `lxml` (strict XML).
  All three are plain imports: a broken install fails at import, there is no lazy or
  fallback path.
- Imported by `crawlutron-core` only, which is the sole caller in the workspace: extraction
  is a pure `bytes` → `Extraction` function, so the engine owns fetch, cache, and shaping.
- Credentials and URLs are object-invariant: `NormalizedUrl` is the sole URL chokepoint (it
  rejects userinfo), and a secret never surfaces unless it is intentionally consumed.

## Public types

All public symbols live in `crawlutron_extract` (see `__all__`).

**`Extraction`** — the bounded, deterministic result payload:
* `text: str` — extracted body text, capped at `max_text_chars`
* `markdown: str` — markdown rendering, capped at `max_markdown_chars`
* `charset: str | None` — detected charset for text/HTML
* `metadata: dict[str, str]` — content type, charset, url, container/format hints
* `links: list[NormalizedUrl]` — admitted links, capped at `max_links`
* `frames: list[dict[str, str]]` — frames, capped at `max_frames`; URL-valued attributes (`href`, `src`, `action`) stay raw until the URL door and a pair-shaped query/path/userinfo credential or ambiguous encoded name masks the whole affected component while preserving scheme and host (`https://example.com/embed?[REDACTED]`); a path-only secret word without a pair shape stays raw. Quiet URL metadata keys resolve against the document base, while a credential-bearing raw metadata value keeps its raw component-masked projection.
* `forms: list[dict]` — forms, capped at `max_forms`; a secret-typed or secret-named control carries no `value` key
* `tables: list[list[list[str]]]` — tables as row/cell grids, capped at `max_tables`
* `quality: Quality` — `HIGH` / `MEDIUM` / `LOW` / `FAILED`
* `flags: list[str]` — degradation signals, never data loss
* `truncated: bool` — a cap bit: an output list was capped, pages or frames were
  dropped, or input/container was refused
* `links_refused: int` — link count refused by the URL policy
* `records: tuple[Mapping[str, object], ...]` — schema records (schema path only)

**`Quality`** (`StrEnum`) — closed ladder: `HIGH`, `MEDIUM`, `LOW`, `FAILED`.

**`Selectors`** — the caller's selection, carried as one value:
* `css_selector: str | None` / `xpath: str | None` — one vocabulary per request
* `active` — whether the caller asked for a narrowed extraction at all
* `kind` — which vocabulary the selection is expressed in (see "Selection")

**`ExtractLimits`** (frozen dataclass) — every cap applied to an extraction; see
"Limits and defaults" below. `DEFAULT_LIMITS` is the module-level instance.

**`CappedText`** (`crawlutron_extract.limits`) — public streaming cap sink over
whitespace-collapsed text: `append(text)` collapses whitespace runs to single spaces up to
`cap`, `result()` returns the retained prefix, and `capped` is the sticky overflow flag.

**Schema types** (`crawlutron_extract.schema`):
* `FieldSpec(name, selector, kind=FieldKind.TEXT, attribute=None, required=False, many=False)`
* `FieldKind` — `TEXT`, `MARKDOWN`, `ATTR`, `LINK`, `NUMBER`, `INTEGER`
* `Schema(record: str | None, fields: tuple[FieldSpec, ...])`
* `extract_records(html, schema, *, url=None, limits=None) -> Extraction`

**Selector syntax**: `validate_css(selector)`, `validate_xpath(expr)`, both raise
`SelectorError` when an expression is outside the supported subset. `SelectorChain` is
the exported alias for a parsed selector — a list of steps, each a list of token tuples
plus an optional combinator — which is what the matcher accepts.

Other public doors: `extract_discovered_links`, `extract_js_endpoints`,
`extract_sitemap_locs`, `html_diagnostics`, `detect_pagination`, `LinkRecord`.

## Schema language with a worked example

The schema path extracts structured records from HTML using a closed CSS-selector
subset. A `Schema` pairs an optional record selector with a tuple of `FieldSpec`s. When
`record` is `None` the whole document is one record.

```python
from crawlutron_extract import DEFAULT_LIMITS, extract_records
from crawlutron_extract.schema import FieldKind, FieldSpec, Schema

schema = Schema(
    record="article.product",
    fields=(
        FieldSpec("title", "h1", FieldKind.TEXT),
        FieldSpec("price", "span.price", FieldKind.NUMBER),
        FieldSpec("link", "a", FieldKind.LINK, many=True),
        FieldSpec("in_stock", ".stock", FieldKind.TEXT),
    ),
)
result = extract_records(html_bytes, schema, url="https://example.com/", limits=DEFAULT_LIMITS)
# result.records -> tuple of dicts like {"title": "...", "price": 12.5, "link": (...), ...}
```

`FieldKind.LINK` resolves and admits each `href` through `crawlutron-safe-url`; refused
links are dropped. `NUMBER`/`INTEGER` coerce text; a missing required field sets
`schema_required_missing`. Output is bounded by `max_records`, `max_fields_per_record`, and one
extraction-wide value-character budget of `max_text_chars` shared by every retained field value;
`TEXT` fields are capped at `max_text_chars` (`text_capped`), `MARKDOWN` at
`max_markdown_chars` (`markdown_capped`), and `ATTR` at `max_attr_chars` (`attr_capped`). Each
retained value charges at least one character (empty strings included) to the shared budget;
once it is exhausted the remaining values are dropped, `fields_truncated` is set, and the cut
kind's cap flag is recorded (`text_capped` for `TEXT` and for a whole `LINK` dropped by the
budget; `NUMBER`/`INTEGER` are admitted whole or dropped with only `fields_truncated`), with any
cap setting `truncated`; a `LINK` value is never sliced mid-URL. `metadata.description` and other
surfaced metadata attributes are capped at
`max_attr_chars`, and JSON-LD at `max_text_chars`, setting `metadata_capped` when cut. A JSON-LD
block that hits the per-block or shared cap is dropped rather than stored truncated; complete
blocks are validated and malformed ones are dropped (service shaping also drops malformed JSON-LD).
Uncaptured attributes such as `viewport`, `robots` and stylesheet links are ignored before capping,
so they never set `metadata_capped`.

## CSS subset (closed — refused outside)

`validate_css` accepts only this subset; anything else raises `SelectorError`:

* type selector (`div`), universal (`*`)
* class (`.c`) and id (`#i`)
* attribute presence (`[a]`) and equality / prefix / suffix / contains
  (`[a='v']`, `[a^='v']`, `[a$='v']`, `[a*='v']`)
* combinators: descendant (whitespace), child (`>`), adjacent (`+`)
* pseudo-classes: `:first-child`, `:last-child`, `:nth-child(n)`, `:not(s)`
* comma-separated selector lists

Refused (outside the subset, raises `SelectorError`): namespaces, pseudo-elements (`::`),
`:hover`/`:nth-of-type`/`:has`/`:is`/`:where` and any pseudo-class not listed, attribute
operators other than `= ^= $= *=`, and `:not()` containing a non-simple selector. The
subset is closed by design: if `validate_css` accepts it, the evaluator can match it; if
the evaluator cannot match it, `validate_css` rejects it.

## XPath subset (closed — refused outside)

`validate_xpath` accepts only this subset; anything else raises `SelectorError` naming the
offending token:

* location steps: `/`, `//`, `.//`
* node test: `*`, a tag name, `text()`, `@attr`
* predicates: `[n]`, `[last()]`, `[@a]`, `[@a='v']`
* functions: `contains()`, `concat()`, `normalize-space()`, `starts-with()`

Refused (outside the subset): axes (`self::`, `parent::`, `child::`, `descendant::`,
`attribute::` and any other), any function not listed, any predicate form not listed, and
any unknown character or token. The subset is closed: `validate_xpath` rejects everything
the bounded evaluator cannot execute.

## Limits and defaults

`ExtractLimits` (frozen dataclass), defaults shown. `max_input_bytes` refuses oversized
input before any decode; every output list is capped and sets `truncated`, and so do the
PDF page ceiling, refused frames, and refused containers. A limit that does not apply to
a given path is inert on that path.

`deadline` (default `None`) is the one time-shaped field, not a size cap: a monotonic
instant past which a document sweep stops, flagged `pdf_deadline_exceeded` for the PDF
sweep and `office_deadline_exceeded` for DOCX/XLSX/PPTX/EPUB containers. PDF tier 2
checks it before document open, between pages, and before each pdfminer operator on a
page; office checks it around zip preflight, member reads, span scans, DTD scans,
tag-strip passes and each reader loop (paragraphs, tables, rows, cells, slides, notes,
sheets, shared strings, manifest, spine and chapters), preserving partial text and
marking the result truncated with low quality. The per-member zip ratio-sum loop and each
single bounded regex pass (DTD scan) can still overrun its deadline between checks; the tag
strip is a deterministic linear scanner checked at pass boundaries. The offloop document
door bounds that
worker thread by abandoning it after releasing the slot (refusing new admissions while
it is alive). The offloop document door fills the deadline from the slot's budget; the
table below lists the size caps.

| Limit | Default | Meaning |
|---|---|---|
| `max_text_chars` | 100,000 | cap on extracted `text`, and shared schema value-character budget |
| `max_markdown_chars` | 200,000 | cap on extracted `markdown` |
| `max_links` | 1,000 | cap on admitted links |
| `max_frames` | 100 | cap on frames |
| `max_forms` | 100 | cap on forms |
| `max_tables` | 50 | cap on tables |
| `max_table_rows` | 1,000 | rows per table |
| `max_table_cols` | 100 | columns per table |
| `max_table_cell_chars` | 10,000 | characters kept per table cell |
| `max_table_chars` | 200,000 | expanded table grid characters across all tables (colspan/rowspan slots charge at least one char each) |
| `max_input_bytes` | 50,000,000 | refuse input larger than this (50 MB) |
| `max_dom_nodes` | 50,000 | DOM node cap (HTML/schema path) |
| `max_dom_depth` | 50 | depth ceiling for both openers: `DOMBuilder`'s node stack (`html_dom.py`) and the streaming pass's open start-tag frames (unclosed siblings count, no implied end tags) |
| `max_attr_chars` | 1,000 | characters kept per attribute value |
| `max_records` | 10,000 | schema records cap |
| `max_fields_per_record` | 100 | fields per schema record or form cap |
| `max_zip_entries` | 10,000 | office container entry cap |
| `max_zip_ratio` | 1,000 | office container compression-bomb ratio cap |
| `max_zip_member_bytes` | 1,000,000 | inflated bytes per office container member |
| `max_zip_inflated_bytes` | 10,000,000 | cumulative inflated bytes, all members |
| `max_pdf_pages` | 1,000 | pages analysed per PDF, on both tiers |
| `max_pdf_page_chars` | 50,000 | characters walked per page on the tier-2 layout pass |
| `max_pdf_inflated_bytes` | 10,000,000 | cumulative inflated bytes, PDF streams |

`max_table_cell_chars` and `max_table_chars` are output-contract bounds, like `max_text_chars`
and `max_markdown_chars`, not host-resource knobs: memory/CPU sensing can decide worker width but
cannot decide how many characters a caller's table result may carry, so they stay declared contract
limits (#2321).

`RICH_TEXT_FLOOR = 200` (`crawlutron_extract.limits`) is the minimum body-text length for
`quality="high"` (it also requires a main-content element and a non-lossy decode).

## Quality ladder

Closed vocabulary, evaluated by `_resolve_quality`:

| Grade | Meaning |
|---|---|
| `HIGH` | main-content element found, body text ≥ `RICH_TEXT_FLOOR`, decode not lossy |
| `MEDIUM` | body text present, but below the floor or a lossy decode |
| `LOW` | decoded text or structural content (links/forms/tables) present, no body text / lossy |
| `FAILED` | no extractable content, refused format, or input refused |

A clean non-HTML document with decoded text is `LOW` (no main-content concept). An empty
result is never above `LOW`.

## Flags vocabulary (degradation, not failure)

Flags describe degradation, never silent data loss. `extract` never returns partial data
without saying so: `truncated` is true whenever output was cut or refused, and a flag
names what qualified the result. The table below is the complete vocabulary; it is
derived from the package's own declarations and checked row for row by
`tests/invariants/test_extract_readme_contract.py` (both tables, both directions: a flag
emitted but undocumented and a documented flag nobody emits each red the gate).

| Flag | Meaning |
|---|---|
| `<container>_unsupported` | the container subtype has no extraction path; result is empty |
| `attr_capped` | a schema `ATTR` field hit `max_attr_chars` or the shared value budget |
| `charset_lossy` | text had to be lossily re-encoded |
| `corrupt_container` | the container, or a member the reader opens, is damaged or unreadable |
| `csv_input_capped` | CSV text exceeded `max_input_bytes` before parsing |
| `csv_parse_error` | the CSV dialect could not be parsed |
| `dom_cap` | a selected extraction's DOM hit the caps; the match and the report are cut |
| `dom_depth_refused` | an HTML start tag past `max_dom_depth` was refused; its suppression still applies |
| `fields_capped` | a form hit `max_fields_per_record` |
| `fields_truncated` | a schema record hit `max_fields_per_record` or the shared value budget (including whole-dropped `NUMBER`/`INTEGER` values) |
| `form_value_withheld` | a control's value was dropped because its type or name marks it a secret |
| `format_refused` | the content type has no extraction path |
| `forms_capped` | forms past `max_forms` were dropped |
| `frames_capped` | frames past `max_frames` were dropped |
| `input_refused` | input exceeded `max_input_bytes` |
| `json_depth_capped` | nesting beyond the JSON depth bound was flattened |
| `json_depth_refused` | JSON nesting exceeded the parse bound; result is empty |
| `json_dict_capped` | an object exceeded `max_table_rows` entries |
| `json_input_capped` | JSON text exceeded `max_input_bytes` |
| `json_list_capped` | a list exceeded `max_table_rows` items |
| `json_parse_error` | neither JSON nor JSONL could be parsed |
| `jsonl_format` | input was accepted as one-JSON-per-line |
| `jsonl_parse_error` | a JSONL line could not be parsed |
| `links_refused` | one or more links were refused by the URL policy |
| `markdown_capped` | `markdown` hit `max_markdown_chars`, or a schema `MARKDOWN` field hit that cap/value budget |
| `metadata_capped` | a surfaced metadata attribute hit `max_attr_chars`, or JSON-LD hit `max_text_chars` and was dropped |
| `nested_table_flattened` | a nested table was flattened into the enclosing cell |
| `office_deadline_exceeded` | the document deadline stopped the office container sweep; output is truncated |
| `pdf_deadline_exceeded` | the document deadline stopped the PDF sweep; output is truncated |
| `pdf_encoding_partial` | the tier-1 sweep could not recover the full encoding |
| `pdf_inflated_exceeds_cumulative_cap` | a PDF stream would pass `max_pdf_inflated_bytes` |
| `pdf_page_chars_capped` | a tier-2 page hit `max_pdf_page_chars`; the walk stopped there |
| `pdf_pages_capped` | pages past `max_pdf_pages` were not analysed |
| `pdf_table_degraded` | tier-2 columns did not align into a grid |
| `pdf_tier2` | the pdfminer tier-2 re-read produced the returned text |
| `records_truncated` | the record list hit `max_records` |
| `regex_capped` | a bounded regex hit its timeout; that sweep was refused |
| `schema_dom_cap` | the DOM caps prevented schema extraction |
| `schema_required_missing` | a required schema field was absent |
| `secret_text_unclosed` | a secret control never closed; its body (and the rest of the page it swallowed as RCDATA) is withheld |
| `secret_value_withheld` | a schema field read a value that was withheld, so the field is omitted |
| `selection_suppressed` | every matched node was page chrome, so the selection rendered empty rather than matching nothing |
| `selector_conflict` | a request supplied both a css selector and an xpath; neither was honoured |
| `selector_ignored` | the body has no markup to scope, so the dispatched extraction is returned unselected |
| `selector_invalid` | a selector was outside the supported CSS/XPath subset |
| `selector_no_match` | a valid selector resolved against the DOM and matched nothing |
| `srcdoc_depth_refused` | `srcdoc` nesting exceeded the depth bound |
| `table_capped` | expanded table grid characters/slots hit `max_table_chars` (including ragged-row padding and shared nested srcdoc budgets), or tables past `max_tables` were dropped |
| `table_cell_capped` | a table cell hit `max_table_cell_chars` |
| `table_cols_capped` | columns past `max_table_cols` were dropped |
| `table_grid_degraded` | rows were kept as text instead of a rectangular grid |
| `table_rows_capped` | rows past `max_table_rows` were dropped |
| `text_capped` | `text` or a schema `TEXT` field hit `max_text_chars` or the shared value budget, or a schema `LINK` field was dropped whole by that budget |
| `title_capped` | `metadata.title` hit `max_text_chars` |
| `xml_dtd_refused` | DOCTYPE or entity markup was refused |
| `xml_input_capped` | XML text exceeded `max_input_bytes` |
| `xml_parse_error` | markup failed the strict XML parse |
| `zip_bomb_refused` | entry count or size ratio tripped the zip-bomb guard |
| `zip_duplicate_entry` | the archive repeated a member name |
| `zip_inflated_exceeds_cumulative_cap` | inflated members exceeded `max_zip_inflated_bytes` |
| `zip_member_exceeds_member_cap` | a member exceeded `max_zip_member_bytes` |
| `zip_traversal_refused` | a member name tried to escape the archive |

Text is never discarded because markdown cannot express a shape: nested tables flatten into
the enclosing cell (pipes escaped, `nested_table_flattened` set), `colspan` repeats content
and `rowspan` carries it down, and the grid stays rectangular.

## Deliberate non-features

* No OCR — scanned or image-only PDFs/pages yield no text.
* No JS execution — script content is never executed; JS endpoints are surfaced as text or
  links only, never evaluated.
* No network I/O — extraction is a pure `bytes` → `Extraction` function; DNS resolution and
  host pinning are the caller's responsibility.
* No DOM for the streaming path — text formats (CSV/JSON/XML) are swept single-pass
  without building a DOM; the HTML/schema path builds a bounded DOM under `max_dom_nodes`.
* PDF tables are reconstructed from layout rather than a full PDF object model — pdfminer.six
  supplies the tier-1 text sweep; there is no general PDF DOM.

## Guarantees

Bounded (every list capped, input size refused), deterministic (same bytes ⇒ same result),
never raises (hostile input, including a damaged member of any compression method the reader
can decode — store, deflate, bzip2 or lzma — ⇒ `quality="failed"`), and closed (CSS and
XPath subsets are refused outside, never silently extended).
