"""XLSX cell/shared-string scans are linear (no bounded regex) — #2408 S4b slice.

Guards that the four XLSX static-literal regex scans (SST t, cell type attr,
inline/cell t, cell <v>) stay on deterministic linear scanners, not
safe_url.safe_regex match_bounded/compile_bounded.
"""

from __future__ import annotations

import crawlutron_extract.office as office
from crawlutron_extract import extract
from safe_url.safe_regex import DEFAULT_MATCH_TIMEOUT_SECONDS
from tests._office_container_harnesses import XLSX_TYPE, _make_xlsx


def _xlsx_payload() -> bytes:
    sst = b"<sst><si><t>alpha</t></si><si><t xml:space=\"preserve\">beta</t></si></sst>"
    sheet = (
        b'<worksheet><sheetData><row r="1">'
        b'<c r="A1" t="s"><v>0</v></c>'
        b'<c r="A2" t="s"><v>1</v></c>'
        b'<c r="B1"><v>1</v></c>'
        b'<c r="C1" t="inlineStr"><is><t>inline value</t></is></c>'
        b'<c r="D1" t="s"><v>9</v></c>'
        b'<c r="E1" t="str"><v>plain</v></c>'
        b"</row></sheetData></worksheet>"
    )
    return _make_xlsx(sst, sheet)


def test_xlsx_extraction_does_not_use_bounded_regex_for_cell_or_shared_string_scans(monkeypatch):
    """Mutant: reintroduce bounded-regex scan => match_bounded is called for these patterns."""
    calls: list[tuple[str, str]] = []
    real = office.match_bounded

    def spy(pattern, text, *, op="search", timeout=DEFAULT_MATCH_TIMEOUT_SECONDS):
        calls.append((getattr(pattern, "pattern", str(pattern)), op))
        return real(pattern, text, op=op, timeout=timeout)

    monkeypatch.setattr(office, "match_bounded", spy)
    extract(_xlsx_payload(), XLSX_TYPE)

    forbidden = {
        "<t[^<>]*>([^<]*)</t>",
        '\\bt="([^"]*)"',
        "<v>([^<]*)</v>",
    }
    used = {pattern for pattern, _op in calls}
    assert not (used & forbidden), f"xlsx bounded-regex scans reintroduced: {sorted(used & forbidden)}"


def test_xlsx_module_has_no_bounded_regex_constants_for_replaced_scans():
    """Structural guard: the four regex constants are gone (replaced by linear scanners)."""
    for name in ("_SST_TEXT_RE", "_CELL_TYPE_RE", "_CELL_TEXT_RE", "_XLSX_V_RE"):
        assert not hasattr(office, name), f"{name} should be replaced by a linear scanner"


def test_xlsx_linear_scan_parity_shared_strings_inline_and_numeric(monkeypatch):
    """Parity: shared strings, inlineStr, numeric, out-of-range, plain str all preserved."""
    result = extract(_xlsx_payload(), XLSX_TYPE)
    tokens = result.text.split()
    assert "alpha" in tokens
    assert "beta" in tokens
    assert "inline" in tokens and "value" in tokens
    assert "1" in tokens
    assert "9" in tokens
    assert "plain" in tokens


def test_xlsx_linear_scan_no_false_positive_on_malformed_t_tags():
    """No false positive: <table> is not a <t> text node; missing closer not captured."""
    sst = b"<sst><si><t>real</t></si><si><table>nope</t></si><si><t>unterminated</si></sst>"
    sheet = b'<worksheet><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c></row></sheetData></worksheet>'
    result = extract(_make_xlsx(sst, sheet), XLSX_TYPE)
    assert "real" in result.text
    # "unterminated" has no </t> closer - must not be captured
    assert "unterminated" not in result.text


def test_xlsx_linear_scan_handles_large_input_without_regex():
    """Large hostile-ish input completes and yields no regex_capped; linear scan only."""
    # Many cells with values - exercises v and cell type and t paths.
    rows = []
    for i in range(2000):
        rows.append(f'<c r="A{i}" t="inlineStr"><is><t>v{i}</t></is></c>'.encode())
    sheet = b"<worksheet><sheetData><row>" + b"".join(rows) + b"</row></sheetData></worksheet>"
    sst = b"<sst>" + b"".join(f"<si><t>s{i}</t></si>".encode() for i in range(500)) + b"</sst>"
    result = extract(_make_xlsx(sst, sheet), XLSX_TYPE)
    assert "regex_capped" not in result.flags
    assert "v0" in result.text
    assert "v1999" in result.text
