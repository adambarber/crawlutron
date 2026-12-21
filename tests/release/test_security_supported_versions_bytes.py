"""Exact-byte rows for SECURITY.md supported-versions block rewrites and its oracle."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from scripts import render_release_pins
from tests.release._pin_tree import render_one_owned, stage_owned_override
from utils.paths import file_bytes
from utils.text_lines import MarkedBlock, assert_marked_block_preserved, replace_marked_block

BEGIN = "<!-- SUPPORTED_VERSIONS:BEGIN -->"
END = "<!-- SUPPORTED_VERSIONS:END -->"
OLD_BODY = (
    "| Version | Supported     |",
    "|---------|---------------|",
    "| 0.5.x   | Yes (current) |",
    "| < 0.5   | No            |",
)
NEW_BODY = (
    "| Version | Supported     |",
    "|---------|---------------|",
    "| 0.6.x   | Yes (current) |",
    "| < 0.6   | No            |",
)
BLOCK = MarkedBlock(BEGIN, END, NEW_BODY)


def _block_text(body: tuple[str, ...], newline: str, *, terminated: bool = True) -> str:
    rendered = newline.join((BEGIN, *body, END))
    return rendered + (newline if terminated else "")


def _render_security(tmp_path: Path, original: str) -> bytes:
    stage_owned_override(tmp_path, "SECURITY.md", original)
    return render_one_owned(tmp_path, "SECURITY.md")


SECURITY_BYTE_CASES = (
    (
        "crlf-mid-file",
        "# Security Policy\r\n\r\nIntro line.\r\n",
        "\r\n## Tail\r\nkept line\r\n",
        "\r\n",
        True,
    ),
    ("lf-baseline", "# Security Policy\n\nIntro line.\n", "\n## Tail\nkept line\n", "\n", True),
    (
        "crlf-block-last-no-final-newline",
        "# Security Policy\r\n\r\n",
        "",
        "\r\n",
        False,
    ),
    (
        "tail-no-final-newline",
        "# Security Policy\n\n",
        "\nlast line without newline",
        "\n",
        True,
    ),
    (
        "unicode-separators-and-lone-cr",
        "# Head\r\nline\u2028sep\u0085next\rlone\r\n",
        "\nsuffix\u2028\u0085\rmore",
        "\r\n",
        True,
    ),
)


@pytest.mark.parametrize(
    ("name", "prefix", "tail", "newline", "terminated"),
    SECURITY_BYTE_CASES,
    ids=[item[0] for item in SECURITY_BYTE_CASES],
)
def test_security_block_rewrites_preserve_exact_outside_bytes(
    tmp_path: Path,
    name: str,
    prefix: str,
    tail: str,
    newline: str,
    terminated: bool,
) -> None:
    """Kills mutant M-SEC-SPLITLINES: splitlines() loses CRLF, U+2028, U+0085 and lone CR."""
    del name
    original = prefix + _block_text(OLD_BODY, newline, terminated=terminated) + tail
    expected = prefix + _block_text(NEW_BODY, newline, terminated=terminated) + tail
    assert _render_security(tmp_path, original) == expected.encode("utf-8")


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("# Security\n", "SECURITY.md must carry exactly one supported-versions block"),
        (
            f"{BEGIN}\n{END}\n{BEGIN}\n{END}\n",
            "SECURITY.md must carry exactly one supported-versions block",
        ),
        (
            f"{BEGIN}\n{END}\n{END}\n",
            "SECURITY.md must carry exactly one supported-versions block",
        ),
        (
            f"{BEGIN} extra\n{END}\n",
            "SECURITY.md must carry exactly one supported-versions block",
        ),
        (
            f"{END}\n{BEGIN}\n",
            "SECURITY.md supported-versions block ends before it begins",
        ),
    ],
    ids=["missing", "duplicate-begin", "duplicate-end", "non-exact-marker", "reversed"],
)
def test_security_marker_shape_refusals_are_exact(tmp_path: Path, body: str, message: str) -> None:
    """Kills mutant: accepting missing, repeated, inexact or reversed marker lines."""
    stage_owned_override(tmp_path, "SECURITY.md", body)
    with pytest.raises(ValueError) as raised:
        render_release_pins.check(tmp_path)
    assert str(raised.value) == message


def _oracle_fixture() -> tuple[str, str]:
    prefix = "# Security Policy\r\n\r\nIntro line.\r\n"
    suffix = "\r\n## Tail\r\nkept line\r\n"
    original = prefix + _block_text(OLD_BODY, "\r\n") + suffix
    rendered = replace_marked_block(original, BLOCK, "SECURITY.md")
    assert original != rendered
    return original, rendered


def test_security_oracle_accepts_the_replaced_block() -> None:
    """Kills mutant M-SEC-WEAK-ORACLE: the exact rewrite must pass the outside oracle."""
    original, rendered = _oracle_fixture()
    assert_marked_block_preserved(original, rendered, BLOCK, "SECURITY.md")


ORACLE_MUTATIONS = (
    (
        "prefix",
        lambda text: text.replace("Intro line.", "Changed intro.", 1),
        "SECURITY.md: bytes outside supported-versions block changed",
    ),
    (
        "suffix",
        lambda text: text.replace("kept line", "changed tail", 1),
        "SECURITY.md: bytes outside supported-versions block changed",
    ),
    (
        "crlf-outside",
        lambda text: text.replace("\r\n", "\n"),
        "SECURITY.md: bytes outside supported-versions block changed",
    ),
    (
        "crlf-block",
        lambda text: text.replace(_block_text(NEW_BODY, "\r\n"), _block_text(NEW_BODY, "\n"), 1),
        "SECURITY.md: supported-versions block body changed",
    ),
    (
        "body-drift",
        lambda text: text.replace("| 0.6.x   | Yes (current) |", "| 0.7.x   | Yes (current) |", 1),
        "SECURITY.md: supported-versions block body changed",
    ),
)


def _oracle_refusal(mutate: Callable[[str], str]) -> str:
    original, rendered = _oracle_fixture()
    damaged = mutate(rendered)
    assert damaged != rendered
    with pytest.raises(ValueError) as raised:
        assert_marked_block_preserved(original, damaged, BLOCK, "SECURITY.md")
    return str(raised.value)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [(mutate, message) for _name, mutate, message in ORACLE_MUTATIONS],
    ids=[name for name, _mutate, _message in ORACLE_MUTATIONS],
)
def test_security_oracle_bites_prefix_suffix_crlf_and_body_drift(
    mutate: Callable[[str], str], message: str
) -> None:
    """Kills mutants M-SEC-WEAK-ORACLE and M-SEC-NO-ORACLE on each oracle axis."""
    assert _oracle_refusal(mutate) == message


def test_security_oracle_refuses_a_changed_final_newline_state() -> None:
    """Kills mutant: dropping the END-at-EOF final-newline preservation check."""
    prefix = "# Security Policy\r\n"
    original = prefix + _block_text(OLD_BODY, "\r\n", terminated=False)
    rendered = replace_marked_block(original, BLOCK, "SECURITY.md")
    damaged = rendered + "\r\n"
    with pytest.raises(ValueError) as raised:
        assert_marked_block_preserved(original, damaged, BLOCK, "SECURITY.md")
    assert str(raised.value) == "SECURITY.md: supported-versions block body changed"


def _damage_block(rendered: str, body_text: str, *, begin_end: str = "\r\n", end_end: str = "\r\n") -> str:
    start = rendered.index(BEGIN)
    end = rendered.index(END) + len(END) + len(end_end)
    return rendered[:start] + BEGIN + begin_end + body_text + END + end_end + rendered[end:]


ORACLE_ENDING_MUTATIONS = (
    (
        "one-body-line-ending",
        lambda rendered: rendered.replace(
            "| 0.6.x   | Yes (current) |\r\n", "| 0.6.x   | Yes (current) |\n", 1
        ),
    ),
    (
        "all-body-endings",
        lambda rendered: _damage_block(rendered, "".join(f"{line}\n" for line in NEW_BODY), begin_end="\r\n"),
    ),
    (
        "end-ending-same-terminated-bool",
        lambda rendered: rendered.replace(f"{END}\r\n", f"{END}\n", 1),
    ),
    (
        "begin-ending",
        lambda rendered: rendered.replace(f"{BEGIN}\r\n", f"{BEGIN}\n", 1),
    ),
)


@pytest.mark.parametrize(
    ("name", "mutate"),
    ORACLE_ENDING_MUTATIONS,
    ids=[name for name, _mutate in ORACLE_ENDING_MUTATIONS],
)
def test_security_oracle_bites_every_block_line_ending(name: str, mutate: Callable[[str], str]) -> None:
    """Kills mutants M-SEC-ENDING and M-SEC-END-ENDING: raw LineRecord endings all matter."""
    del name
    assert _oracle_refusal(mutate) == "SECURITY.md: supported-versions block body changed"


_MARKER_DAMAGE = (
    (
        "missing-begin",
        lambda text: text.replace(f"{BEGIN}\r\n", "", 1),
        "SECURITY.md must carry exactly one supported-versions block",
    ),
    (
        "missing-end",
        lambda text: text.replace(f"{END}\r\n", "", 1),
        "SECURITY.md must carry exactly one supported-versions block",
    ),
    (
        "duplicate-begin",
        lambda text: text.replace(f"{BEGIN}\r\n", f"{BEGIN}\r\n{BEGIN}\r\n", 1),
        "SECURITY.md must carry exactly one supported-versions block",
    ),
    (
        "duplicate-end",
        lambda text: text.replace(f"{END}\r\n", f"{END}\r\n{END}\r\n", 1),
        "SECURITY.md must carry exactly one supported-versions block",
    ),
    (
        "extra-marker",
        lambda text: text.replace(
            "| Version | Supported     |\r\n", f"{BEGIN}\r\n| Version | Supported     |\r\n", 1
        ),
        "SECURITY.md must carry exactly one supported-versions block",
    ),
    (
        "reversed",
        lambda text: f"{END}\r\n{BEGIN}\r\n",
        "SECURITY.md supported-versions block ends before it begins",
    ),
)


@pytest.mark.parametrize(
    ("name", "mutate", "message"),
    _MARKER_DAMAGE,
    ids=[item[0] for item in _MARKER_DAMAGE],
)
def test_security_oracle_refuses_damaged_marker_shapes(
    name: str, mutate: Callable[[str], str], message: str
) -> None:
    """Kills mutant: an oracle accepting missing, extra, duplicate or reversed markers."""
    del name
    assert _oracle_refusal(mutate) == message


def test_security_oracle_accepts_a_byte_identical_rendered_block() -> None:
    """Kills mutant: refusing an already-rendered block or changing its bytes on replace."""
    prefix = "# Security Policy\r\n\r\nIntro line.\r\n"
    suffix = "\r\n## Tail\r\nkept line\r\n"
    original = prefix + _block_text(NEW_BODY, "\r\n") + suffix
    assert replace_marked_block(original, BLOCK, "SECURITY.md") == original
    assert_marked_block_preserved(original, original, BLOCK, "SECURITY.md")


@pytest.mark.parametrize(
    ("begin_end", "end_end"),
    [("\r\n", "\n"), ("\n", "\r\n")],
    ids=["crlf-begin-lf-end", "lf-begin-crlf-end"],
)
def test_mixed_marker_endings_refuse_publicly_before_any_write(
    tmp_path: Path, begin_end: str, end_end: str
) -> None:
    """Kills mutant M-SEC-NO-ORACLE: the marker oracle refuses a changed END ending."""
    original = (
        f"# Security Policy{begin_end}{begin_end}"
        f"{BEGIN}{begin_end}" + begin_end.join(OLD_BODY) + f"{begin_end}{END}{end_end}after{end_end}"
    )
    target = stage_owned_override(tmp_path, "SECURITY.md", original)
    before = file_bytes(target)
    for door in (render_release_pins.check, render_release_pins.render):
        with pytest.raises(ValueError) as raised:
            door(tmp_path)
        assert str(raised.value) == "SECURITY.md: supported-versions block body changed"
        assert file_bytes(target) == before
