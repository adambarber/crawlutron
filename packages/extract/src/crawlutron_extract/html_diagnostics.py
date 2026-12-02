"""HTML diagnostics: bounded frame/form/link counts over one parse."""

from __future__ import annotations

from crawlutron_extract._html_common import _HtmlParser, tag_attrs
from crawlutron_extract.html_forms_frames import FormFrameCollector
from crawlutron_extract.html_links import LinkCollector
from crawlutron_extract.limits import ExtractLimits
from safe_url import HostPolicy
from safe_url.safe_regex import compile_bounded, match_bounded

__all__ = ["html_diagnostics"]

#: html.parser delivers iframe/frame content as raw text, so nested frames and
#: iframes arrive as markup in handle_data; scan data to count nesting.
_FRAME_TAG_RE = compile_bounded(r"(?i)<(?:iframe|frame)\b")
_FRAME_SRC_RE = compile_bounded(r"(?i)<(?:iframe|frame)\b[^>]*?src=[\"']([^\"']*)[\"']")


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

    class _P(_HtmlParser):
        def handle_starttag(self, tag, attrs):
            nonlocal has_frameset
            attr_dict = tag_attrs(attrs)
            if tag == "frameset":
                has_frameset = True
            elif tag == "a":
                links.handle_starttag(tag, attr_dict)
            elif tag in ("iframe", "frame"):
                collector._handle_frame_start(attr_dict)
            else:
                collector.handle_starttag(tag, attr_dict)

        def handle_endtag(self, tag):
            if tag == "a":
                links.handle_endtag(tag)
            collector.handle_endtag(tag)

        def handle_data(self, data):
            links.handle_data(data)
            collector.handle_data(data)
            for match in match_bounded(_FRAME_SRC_RE, data, op="finditer"):
                collector._handle_frame_start(
                    {"src": match.group(1), "srcdoc": "", "name": "", "sandbox": ""}
                )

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
