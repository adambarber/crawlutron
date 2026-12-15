"""The member-inflate fence covers every decompressor ``zipfile`` can dispatch to.

#1670 (a corrupt office document is a reported network fault): zipfile picks a member's
decompressor from that member's method, so a fence naming one codec's damage is a hole.
"""

from __future__ import annotations

import zipfile

import pytest

from crawlutron_extract import Quality, extract
from tests._office_container_harnesses import (
    DOCX_TYPE,
    _corrupt_member,
    _make_docx,
    _readable_zip_methods,
)


@pytest.mark.parametrize("shape", ["blank", "truncate_half", "zero_header"])
@pytest.mark.parametrize("method", _readable_zip_methods())
def test_every_codec_zipfile_can_decode_is_fenced(method, shape):
    """The damaged member of one codec is flagged; the same codec intact is not.

    Three damage shapes per codec, so a type the fence misses (M9) or a refusal of the
    healthy document (M10) reds rather than passing.
    """
    healthy = extract(_make_docx(compress_type=method), DOCX_TYPE)
    assert healthy.quality == Quality.MEDIUM
    assert "Hello World" in healthy.text
    assert healthy.flags == []

    damaged = extract(
        _corrupt_member(_make_docx(compress_type=method), "word/document.xml", shape), DOCX_TYPE
    )
    assert damaged.quality == Quality.FAILED
    assert damaged.flags == ["corrupt_container"]
    assert damaged.text == ""


def test_a_fault_inside_the_member_read_is_not_relabelled_as_input_damage(monkeypatch):
    """Kills a bare ``except Exception`` (M11): a fault is not input damage.

    The document is built BEFORE the patch: ``writestr`` also goes through
    ``ZipFile.open``, so patching first would green this row for the wrong reason.
    """
    payload = _make_docx()

    def explode(*_args, **_kwargs):
        raise AttributeError("zipfile changed shape")

    monkeypatch.setattr(zipfile.ZipFile, "open", explode)
    with pytest.raises(AttributeError, match="zipfile changed shape"):
        extract(payload, DOCX_TYPE)
