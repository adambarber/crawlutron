"""XML safety and text stripping for office containers.

DTD/entity refusal and linear declaration/comment/tag stripping.
"""

from __future__ import annotations

from collections.abc import Callable

# Internal split module: no public surface (underscore-only helpers).

#: DOCTYPE/ENTITY markers must be refused: never expand external entities (XML bomb).
_DTD_MARKERS = ("<!doctype", "<!entity")


def _has_dtd_or_entities(content: bytes) -> bool:
    """Check for DOCTYPE or entity declarations in XML content (linear, no regex)."""
    text = content.decode("utf-8", errors="replace")
    lower = text.lower()
    for needle in _DTD_MARKERS:
        pos = 0
        needle_len = len(needle)
        while True:
            found = lower.find(needle, pos)
            if found < 0:
                break
            after = found + needle_len
            if after < len(text) and text[after].isspace():
                return True
            pos = found + 1
    return False


def _check_no_dtd_or_entities(content: bytes, flags: list[str]) -> bool:
    """Refuse DOCTYPE/entity content; return False when refused, True otherwise."""
    if _has_dtd_or_entities(content):
        flags.append("xml_dtd_refused")
        return False
    return True


def _scan_to_close(text: str, j: int, *, require_question: bool) -> int:
    n = len(text)
    while j < n:
        ch = text[j]
        if ch == "<":
            return -1
        if ch == ">":
            if require_question:
                return j + 1 if text[j - 1] == "?" else -1
            return j + 1
        j += 1
    return -1


def _scan_xml_decl(text: str, i: int) -> int:
    """End index after a strict '<?xml...?>' declaration, or -1."""
    if not text.startswith("<?xml", i):
        return -1
    return _scan_to_close(text, i + 5, require_question=True)


def _scan_pi(text: str, i: int) -> int:
    """End index after a processing instruction '<?...?>', or -1."""
    if not (i + 1 < len(text) and text[i] == "<" and text[i + 1] == "?"):
        return -1
    j = i + 2
    n = len(text)
    while j < n:
        ch = text[j]
        if ch == ">":
            return j + 1 if text[j - 1] == "?" else -1
        if ch == "<":
            if j + 1 < n and text[j + 1] == "?":
                return -1
            j += 1
            continue
        j += 1
    return -1


def _scan_comment(text: str, i: int) -> int:
    """End index after an XML/HTML comment '<!--...-->', or -1."""
    if not text.startswith("<!--", i):
        return -1
    j = i + 4
    n = len(text)
    while j < n:
        ch = text[j]
        if ch == ">":
            return -1
        if ch == "<":
            if j + 1 < n and text[j + 1] == "!":
                return -1
            j += 1
            continue
        if ch == "-" and j + 2 < n and text[j + 1] == "-" and text[j + 2] == ">":
            return j + 3
        j += 1
    return -1


def _scan_tag(text: str, i: int) -> int:
    """End index after a simple tag '<...>' with no nested angle brackets, or -1."""
    if not (i < len(text) and text[i] == "<"):
        return -1
    return _scan_to_close(text, i + 1, require_question=False)


def _strip_construct(text: str, scan: Callable[[str, int], int]) -> str:
    """Replace every matched construct with a space in one linear left-to-right scan."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "<":
            end = scan(text, i)
            if end != -1:
                out.append(" ")
                i = end
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _strip_tags(xml_content: bytes, deadline_hit: Callable[[], bool] | None = None) -> str:
    """Strip every declaration, instruction, comment and tag; collapse spaces."""
    text = xml_content.decode("utf-8", errors="replace")
    for scan in (_scan_xml_decl, _scan_pi, _scan_comment, _scan_tag):
        if deadline_hit is not None and deadline_hit():
            return ""
        text = _strip_construct(text, scan)
    if deadline_hit is not None and deadline_hit():
        return ""
    return " ".join(text.split())
