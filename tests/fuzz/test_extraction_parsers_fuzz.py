"""The extraction umbrella under arbitrary bytes: one sanctioned escape, never a crash (#2225).

``extract`` catches exactly ``RegexTimeout``; every other type that escapes is a
defect, and every return is an ``Extraction`` whose shape the caller may rely on.
"""

from __future__ import annotations

import io
import random
import zipfile
from collections.abc import Callable

import pytest

from crawlutron_extract import Extraction, ExtractLimits, Quality, extract
from safe_url.safe_regex import RegexTimeout
from tests._fuzz_corpus import byte_samples, corpus, is_kind, mutations, text_samples, walk
from tests.fuzz._edge_table import edges

pytestmark = pytest.mark.fuzz

SEED = 20260505
Door = Callable[..., object]

SEED_HTML = (
    "<!doctype html><html><head><title>T</title><style>body{color:red}</style></head>"
    '<body><main><h1>Hello</h1><p>Hello world</p><a href="/next">next</a></main>'
    "<script>var x=1;</script><table><tr><td>a</td></tr></table></body></html>"
)
SEED_CSV = 'name,count\n"a, b",1\n\n"broken,2\n'
SEED_JSON = '{"a": 1, "b": [true, null, {"c": "d"}], "e": 1e309}'
SEED_XML = '<?xml version="1.0"?><root><item id="1">a &amp; b</item><item/></root>'
SEED_ZIP_XML = (
    b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    b"<w:body><w:p><w:r><w:t>Hello</w:t></w:r></w:p></w:body></w:document>"
)
OFFICE_TYPES = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/epub+zip",
)
MUTATION_CHARS = "<>/&;\"'{}[]:,\\ \n\t\x00é\u202e"

ROSTER = (
    "text/html",
    "text/html; charset=utf-8",
    "text/plain",
    "text/csv",
    "text/json",
    "application/json",
    "application/jsonl",
    "application/xml",
    "text/xml",
    "application/pdf",
    "application/msword",
    "application/octet-stream",
    "image/png",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/epub+zip",
)


def _make_zip_seed() -> bytes:
    """A structured DOCX-shaped zip seed for byte mutations through the office parser."""
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("word/document.xml", SEED_ZIP_XML)
    return stream.getvalue()


SEED_ZIP = _make_zip_seed()


def _mutate_bytes(rng: random.Random, data: bytes) -> bytes:
    """Corrupt a structured byte seed five ways: flip, drop, insert, truncate, duplicate."""
    kind = rng.randrange(5)
    index = rng.randrange(0, max(1, len(data)))
    if kind == 0:
        return data[:index] + bytes([rng.randrange(256)]) + data[index + 1 :]
    if kind == 1:
        return data[:index] + data[index + 1 :]
    if kind == 2:
        return data[:index] + bytes([rng.randrange(256)]) + data[index:]
    if kind == 3:
        return data[:index]
    cut = rng.randrange(0, max(1, len(data)))
    return data[:cut] + data[cut : cut + 8] + data[cut:]


def _content(rng: random.Random, ctype: str) -> bytes:
    """Structure-aware content per family: a mutated seed, a magic prefix, or raw bytes."""
    if ctype.startswith("text/html"):
        return mutations(rng, SEED_HTML, MUTATION_CHARS, count=1)[0].encode("utf-8", "surrogatepass")
    if ctype in ("text/csv",):
        return mutations(rng, SEED_CSV, MUTATION_CHARS, count=1)[0].encode()
    if ctype in ("text/json", "application/json", "application/jsonl"):
        return mutations(rng, SEED_JSON, MUTATION_CHARS, count=1)[0].encode()
    if ctype in ("application/xml", "text/xml"):
        return mutations(rng, SEED_XML, MUTATION_CHARS, count=1)[0].encode()
    if ctype == "application/pdf":
        return b"%PDF-1.4\n1 0 obj\n" + byte_samples(rng, max_len=200)
    if ctype.startswith("application/vnd.openxmlformats") or ctype == "application/epub+zip":
        return b"PK\x03\x04" + byte_samples(rng, max_len=200)
    if ctype == "text/plain":
        return text_samples(rng, max_len=300).encode("utf-8", "surrogatepass")
    return byte_samples(rng, max_len=300)


def _check_shape(result: object, ctype: str) -> str | None:
    """The caller's contract: a real Extraction with typed fields on every path."""
    if not isinstance(result, Extraction):
        return f"returned {type(result).__name__}, not an Extraction"
    if not is_kind(result.quality, Quality):
        return f"quality is {result.quality!r}, not a Quality"
    if not is_kind(result.flags, list) or not all(is_kind(flag, str) for flag in result.flags):
        return f"flags is not a list of strings: {result.flags!r}"
    if not is_kind(result.text, str) or not is_kind(result.markdown, str):
        return "text/markdown are not strings"
    if not is_kind(result.truncated, bool):
        return f"truncated is {result.truncated!r}, not a bool"
    if not is_kind(result.metadata, dict) or not all(
        is_kind(key, str) and is_kind(value, str) for key, value in result.metadata.items()
    ):
        return f"metadata is not a str-keyed str map: {result.metadata!r}"
    return None


def _check_extract(door: Door, case: tuple[bytes, str]) -> str | None:
    """No escape outside RegexTimeout, and every return satisfies the shape contract."""
    content, ctype = case
    try:
        result = door(content, ctype)
    except RegexTimeout:
        return None
    except Exception as error:
        return f"{type(error).__name__} escaped extract() for {ctype}: {error!r}"
    return _check_shape(result, ctype)


def _check_deterministic(case: tuple[bytes, str]) -> str | None:
    """The docstring's second promise: the same bytes twice produce the same extraction."""
    content, ctype = case
    first = extract(content, ctype)
    second = extract(content, ctype)
    if (first.quality, first.flags, first.text, first.markdown) != (
        second.quality,
        second.flags,
        second.text,
        second.markdown,
    ):
        return f"two runs of {ctype} disagree"
    return None


def test_the_seeded_corpus_never_raises_outside_the_sanctioned_type() -> None:
    """Forty seeded cases across the whole content-type roster: no escape, shape holds."""
    cases = corpus(SEED, 40, lambda rng: (_content(rng, ctype := rng.choice(ROSTER)), ctype))
    walk("extract/shape", cases, lambda case: _check_extract(extract, case))


def test_binary_and_office_prefixes_refuse_instead_of_raising() -> None:
    """Magic-prefixed garbage is refused with a flag; a container never crashes the caller."""
    prefixes = [b"%PDF-", b"PK\x03\x04", b"%!PS", b"\x89PNG\r\n"]
    bodies = [b"", b"\x00" * 16, b"obj<<>>stream\x00\xff" * 8]
    cases = [
        (prefix + body, ctype)
        for prefix in prefixes
        for body in bodies
        for ctype in ("application/pdf", "application/epub+zip")
    ]
    walk("extract/binary", cases, lambda case: _check_extract(extract, case))


def test_the_checked_in_edge_cases_never_escape() -> None:
    """The checked-in edge table's empty and hostile bodies, on the text and html branches."""
    cases = [(raw.encode("utf-8", "surrogatepass"), "text/html") for raw in edges("html")]
    walk("extract/edges", cases, lambda case: _check_extract(extract, case))


def test_extraction_is_deterministic_for_the_seeded_corpus() -> None:
    """Determinism is a stated promise, so it is fuzzed alongside the shape."""
    cases = corpus(SEED + 1, 20, lambda rng: (_content(rng, ctype := rng.choice(ROSTER)), ctype))
    walk("extract/deterministic", cases, _check_deterministic)


def test_structured_zip_seed_and_byte_mutations_never_escape() -> None:
    """A valid zip seed reaches deep parser seams; mutated bytes never escape extract()."""
    pristine = extract(SEED_ZIP, OFFICE_TYPES[0])
    assert pristine.quality is Quality.MEDIUM
    assert "Hello" in pristine.text
    cases = corpus(SEED + 2, 40, lambda rng: (_mutate_bytes(rng, SEED_ZIP), rng.choice(OFFICE_TYPES)))
    walk("extract/zip-structured", cases, lambda case: _check_extract(extract, case))


def test_oversized_input_is_refused_by_quality_not_by_raise() -> None:
    """The size cap is a reported refusal: FAILED plus the input_refused flag."""
    limits = ExtractLimits(max_input_bytes=64)
    result = extract(b"x" * 65, "text/html", limits=limits)
    assert result.quality is Quality.FAILED
    assert "input_refused" in result.flags
    assert _check_shape(result, "text/html") is None


def test_a_plain_document_still_extracts_cleanly() -> None:
    """The two-sided control: benign HTML yields text and is not a failure."""
    result = extract(SEED_HTML.encode(), "text/html")
    assert result.quality is not Quality.FAILED
    assert "Hello" in result.text
    assert _check_shape(result, "text/html") is None


def test_an_escaping_exception_is_reported() -> None:
    """The escape arm bites: a crash in a sub-extractor is a finding, not a refusal."""

    def _boom(content: bytes, ctype: str, **kwargs: object) -> object:
        raise RuntimeError("a sub-extractor leaked its own bug")

    assert _check_extract(_boom, (b"{}", "text/html")) is not None


def test_a_wrongly_shaped_result_is_reported() -> None:
    """The shape arm bites: a plain dict where an Extraction is promised is a violation."""

    def _dict_door(content: bytes, ctype: str, **kwargs: object) -> object:
        return {"quality": "failed"}

    assert _check_extract(_dict_door, (b"{}", "text/html")) is not None
