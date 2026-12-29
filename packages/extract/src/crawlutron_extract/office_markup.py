"""XML/markup scanning helpers for office containers.

Linear, bounded scans over Office/EPUB XML fragments.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator

__all__ = [
    "_cell_type_attr",
    "_complete_spans",
    "_extract_idref_from_region",
    "_find_attr_match",
    "_find_opf_rootfile_path",
    "_find_pstyle",
    "_find_tag_texts",
    "_findall_itemref_idrefs",
    "_has_sld_num_ph",
    "_iter_manifest_item_tags",
    "_t_tag_texts",
    "_v_tag_texts",
]


def _find_tag_texts(xml: str, tag: str) -> list[str]:
    """Return inner text of each complete <tag ...>...</tag> with no nested markup."""
    open_marker = f"<{tag}"
    close_marker = f"</{tag}>"
    out: list[str] = []
    pos = 0
    while True:
        start = xml.find(open_marker, pos)
        if start < 0:
            return out
        after = start + len(open_marker)
        i = after
        while i < len(xml):
            ch = xml[i]
            if ch == ">":
                break
            if ch == "<":
                i = -1
                break
            i += 1
        if i < 0:
            pos = after
            continue
        content_start = i + 1
        lt = xml.find("<", content_start)
        if lt < 0:
            return out
        if not xml.startswith(close_marker, lt):
            pos = after
            continue
        out.append(xml[content_start:lt])
        pos = lt + len(close_marker)


def _find_pstyle(text: str) -> str | None:
    """Return the w:pStyle val, or None when absent."""
    marker = '<w:pStyle w:val="'
    start = text.find(marker)
    if start < 0:
        return None
    value_start = start + len(marker)
    end = text.find('"', value_start)
    if end <= value_start:
        return None
    return text[value_start:end]


def _has_sld_num_ph(text: str) -> bool:
    """True when text contains a p:ph slide-number placeholder marker."""
    marker = "<p:ph"
    pos = 0
    while True:
        start = text.find(marker, pos)
        if start < 0:
            return False
        after = start + len(marker)
        if after < len(text):
            nxt = text[after]
            if nxt.isalnum() or nxt == "_":
                pos = after
                continue
        i = after
        while i < len(text):
            ch = text[i]
            if ch in '<>"':
                break
            if text.startswith('type="sldNum"', i):
                return True
            i += 1
        pos = after


#: SpreadsheetML inline/shared strings: linear <t ...>...</t> scan (no regex, #2408).
def _t_tag_texts(text: str) -> list[str]:
    """Text content of each ``<t ...>...</t>`` span (linear, no regex)."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        start = text.find("<t", i)
        if start == -1:
            break
        j = start + 2
        while j < n and text[j] != "<" and text[j] != ">":
            j += 1
        if j >= n or text[j] == "<":
            i = start + 2
            continue
        content_start = j + 1
        k = content_start
        while k < n and text[k] != "<":
            k += 1
        if text.startswith("</t>", k):
            out.append(text[content_start:k])
            i = k + 4
        else:
            i = start + 2
    return out


def _cell_type_attr(head: str) -> str | None:
    """Value of the ``t="..."`` cell attribute, or None (linear, no regex)."""
    i = 0
    n = len(head)
    while i < n:
        j = head.find('t="', i)
        if j == -1:
            return None
        if j == 0 or not (head[j - 1] == "_" or head[j - 1].isalnum()):
            k = j + 3
            while k < n and head[k] != '"':
                k += 1
            if k < n:
                return head[j + 3 : k]
            return None
        i = j + 1
    return None


#: EPUB container OPF rootfile path: an optional namespace prefix, then a bounded span.
def _epub_attr_value(tag: str, name: str) -> str | None:
    """Return the value of a quoted ``name="..."`` attribute in ``tag``.

    Linear scan; preserves the retired regex semantics (first quoted, non-empty match).
    """
    needle = name + '="'
    pos = 0
    while pos <= len(tag) - len(needle):
        idx = tag.find(needle, pos)
        if idx == -1:
            return None
        end = tag.find('"', idx + len(needle))
        if end == -1:
            return None
        value = tag[idx + len(needle) : end]
        if value:
            return value
        pos = idx + 1
    return None


def _find_attr_match(tag: str, name: str) -> _MiniMatch | None:
    value = _epub_attr_value(tag, name)
    if value is None:
        return None
    return _MiniMatch(f'{name}="{value}"', value)


class _MiniMatch:
    __slots__ = ("_groups",)

    def __init__(self, *groups: str) -> None:
        self._groups = groups

    def group(self, n: int = 0) -> str:
        return self._groups[n]


def _find_opf_rootfile_path(text: str) -> _MiniMatch | None:
    """Find EPUB container rootfile full-path (linear, no regex)."""
    needle = "rootfile"
    pos = 0
    while pos <= len(text) - len(needle):
        idx = text.find(needle, pos)
        if idx == -1:
            return None
        # accept optional "<ns:" prefix immediately before rootfile
        start = idx
        if idx > 0 and text[idx - 1] == ":":
            # walk back over namespace chars
            j = idx - 2
            while j >= 0 and (text[j].isalnum() or text[j] == "_"):
                j -= 1
            if j >= 0 and text[j] == "<":
                start = j
        # scan forward up to 512 chars, no < or >
        limit = min(len(text), idx + len(needle) + 512)
        i = idx + len(needle)
        while i < limit:
            ch = text[i]
            if ch in {"<", ">"}:
                break
            if text.startswith('full-path="', i):
                value_start = i + len('full-path="')
                end = text.find('"', value_start)
                if end == -1:
                    break
                if end > value_start:
                    return _MiniMatch(text[start : end + 1], text[value_start:end])
            i += 1
        pos = idx + 1
    return None


def _findall_itemref_idrefs(text: str) -> list[str]:
    """Find EPUB spine itemref idref values (linear, no regex)."""
    needle = "<itemref"
    out: list[str] = []
    pos = 0
    while pos < len(text):
        idx = text.find(needle, pos)
        if idx == -1:
            break
        after = idx + len(needle)
        # scan within tag but do not cross < >
        j = after
        tag_end = -1
        while j < len(text):
            ch = text[j]
            if ch == "<":
                # malformed / nested: recover idref from scanned region, then continue at '<'
                tag_end = -2  # sentinel: unclosed due to '<'
                break
            if ch == ">":
                tag_end = j
                break
            j += 1
        if tag_end == -1:
            # EOF without closing '>': recover from scanned region
            region = text[idx:j]
            value = _extract_idref_from_region(region)
            if value:
                out.append(value)
            break
        if tag_end == -2:
            region = text[idx:j]
            value = _extract_idref_from_region(region)
            if value:
                out.append(value)
            pos = j  # continue at '<' so next <itemref can be found
            continue
        region = text[idx : tag_end + 1]
        value = _extract_idref_from_region(region)
        if value:
            out.append(value)
        pos = tag_end + 1
    return out


def _extract_idref_from_region(region: str) -> str | None:
    """Extract first non-empty idref="..." value from an itemref tag region."""
    # original: <itemref[^<>]+idref="([^"]+)" means >=1 char between <itemref and idref="
    needle_attr = 'idref="'
    search = len("<itemref") + 1
    while search <= len(region) - len(needle_attr):
        attr_idx = region.find(needle_attr, search)
        if attr_idx == -1:
            break
        end = region.find('"', attr_idx + len(needle_attr))
        if end == -1:
            break
        value = region[attr_idx + len(needle_attr) : end]
        if value:
            return value
        search = attr_idx + 1
    return None


def _iter_manifest_item_tags(text: str):
    """Yield manifest <item ...> tags as _MiniMatch(group0) (linear, no regex)."""
    needle = "<item"
    pos = 0
    while pos < len(text):
        idx = text.find(needle, pos)
        if idx == -1:
            return
        after = idx + len(needle)
        # \b boundary: next char must not be alnum or underscore
        if after < len(text) and (text[after].isalnum() or text[after] == "_"):
            pos = after
            continue
        j = after
        while j < len(text):
            ch = text[j]
            if ch == ">":
                yield _MiniMatch(text[idx : j + 1])
                pos = j + 1
                break
            if ch == "<":
                # malformed
                pos = idx + 1
                break
            j += 1
        else:
            return


def _v_tag_texts(text: str) -> list[str]:
    """Text content of each ``<v>...</v>`` span (linear, no regex)."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        start = text.find("<v>", i)
        if start == -1:
            break
        content_start = start + 3
        k = content_start
        while k < n and text[k] != "<":
            k += 1
        if text.startswith("</v>", k):
            out.append(text[content_start:k])
            i = k + 4
        else:
            i = start + 3
    return out


def _complete_spans(
    text: str,
    tag: str,
    *,
    word_bounded: bool = False,
    deadline_hit: Callable[[], bool] | None = None,
) -> Iterator[tuple[int, int, str]]:
    """Yield ``(start, end, span)`` for each complete ``<tag ...>...</tag>``.

    The cursor advances past each span, so no candidate rescans the tail: linear.
    """
    open_marker = f"<{tag}"
    close_marker = f"</{tag}>"
    cursor = 0
    while True:
        if deadline_hit is not None and deadline_hit():
            return
        start = text.find(open_marker, cursor)
        if start < 0:
            return
        after = start + len(open_marker)
        if word_bounded and after < len(text):
            next_char = text[after]
            if next_char.isalnum() or next_char == "_":
                cursor = after
                continue
        head_end = text.find(">", start)
        if head_end < 0:
            return
        close_at = text.find(close_marker, head_end)
        if close_at < 0:
            return
        yield start, close_at + len(close_marker), text[start : close_at + len(close_marker)]
        cursor = close_at + len(close_marker)
