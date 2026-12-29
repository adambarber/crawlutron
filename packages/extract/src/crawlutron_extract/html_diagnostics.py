"""HTML diagnostics: bounded frame/form/link counts over one parse."""

from __future__ import annotations

from crawlutron_extract._html_common import HtmlParser, tag_attrs
from crawlutron_extract.html_forms_frames import FormFrameCollector
from crawlutron_extract.html_links import LinkCollector
from crawlutron_extract.limits import ExtractLimits
from safe_url import HostPolicy

__all__ = ["html_diagnostics"]


def _frame_srcs_in_data(data: str):
    """Yield iframe/frame src values found in raw data chunks.

    Scans linearly (no regex) for ``<iframe``/``<frame`` tags that carry a
    quoted ``src=`` attribute, matching the legacy bounded-regex semantics.
    """
    lower = data.lower()
    i = 0
    n = len(data)
    while i < n:
        lt = lower.find("<", i)
        if lt < 0:
            return
        if lower.startswith("iframe", lt + 1):
            name_end = lt + 1 + 6
        elif lower.startswith("frame", lt + 1):
            name_end = lt + 1 + 5
        else:
            i = lt + 1
            continue
        if name_end < n and (lower[name_end].isalnum() or lower[name_end] == "_"):
            i = lt + 1
            continue

        j = name_end
        yielded = False
        while j < n:
            ch = data[j]
            if ch == ">":
                break
            if lower.startswith("src=", j):
                k = j + 4
                if k < n and data[k] in ('"', "'"):
                    quote_end = k + 1
                    while quote_end < n and data[quote_end] not in ('"', "'"):
                        quote_end += 1
                    if quote_end < n:
                        yield data[k + 1 : quote_end]
                        i = quote_end + 1
                        yielded = True
                        break
            j += 1
        if not yielded:
            if j >= n:
                return
            i = lt + 1


def html_diagnostics(html: bytes | str) -> dict:
    """Frame/form/link counts and records for ``html``.

    One parse admits links through ``safe_url`` and builds the frames and
    forms records the collectors already own.
    """
    text = html.decode("utf-8", "replace") if isinstance(html, bytes) else html
    limits = ExtractLimits()
    links = LinkCollector(limits, policy=HostPolicy.unrestricted())
    collector = FormFrameCollector(limits)
    has_frameset = False

    class _P(HtmlParser):
        def handle_starttag(self, tag, attrs):
            nonlocal has_frameset
            attr_dict = tag_attrs(attrs)
            if tag == "frameset":
                has_frameset = True
            elif tag == "a":
                links.handle_starttag(tag, attr_dict)
            elif tag in ("iframe", "frame"):
                collector.handle_frame_start(attr_dict)
            else:
                collector.handle_starttag(tag, attr_dict)

        def handle_endtag(self, tag):
            if tag == "a":
                links.handle_endtag(tag)
            collector.handle_endtag(tag)

        def handle_data(self, data):
            links.handle_data(data)
            collector.handle_data(data)
            for src in _frame_srcs_in_data(data):
                collector.handle_frame_start({"src": src})

    parser = _P()
    parser.feed(text)
    parser.close()
    link_list, _links_refused = links.result()
    forms, frames = collector.result()
    return {
        "frame_count": len(frames),
        "form_count": len(forms),
        "link_count": len(link_list),
        "has_frameset": has_frameset,
        "frames": frames,
        "forms": forms,
    }
