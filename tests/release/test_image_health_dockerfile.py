"""Dockerfile heredoc token walk and quiet quote/here-string/comment matrix."""

from __future__ import annotations

import pytest

from scripts.release import image_health
from tests.release._image_health_doubles import REAL_HEALTHCHECK, assert_healthcheck_refusal

_HEREDOC_REFUSAL = "Dockerfile heredoc syntax is not supported for HEALTHCHECK derivation"


def _quiet_budget(prefix: str) -> float:
    separator = "" if prefix.endswith("\n") else "\n"
    timing = image_health.parse_healthcheck(prefix + separator + REAL_HEALTHCHECK)
    return timing.budget_seconds


@pytest.mark.parametrize(
    "text",
    [
        "RUN <<EOF\nnot instructions\nEOF\n" + REAL_HEALTHCHECK,
        REAL_HEALTHCHECK + "\nRUN <<EOF\nnot instructions\nEOF",
        "COPY <<EOF /app/x\nbody\nEOF\n" + REAL_HEALTHCHECK,
        "COPY <<-EOF /app/x\nbody\nEOF\n" + REAL_HEALTHCHECK,
        'COPY <<"EOF" /app/x\nbody\nEOF\n' + REAL_HEALTHCHECK,
        'COPY <<"E\\"OF" /app/x\nbody\nEOF\n' + REAL_HEALTHCHECK,
        'COPY <<"unclosed /app\nbody\n' + REAL_HEALTHCHECK,
        "RUN <<'EOF'\nbody\nEOF\n" + REAL_HEALTHCHECK,
        "RUN echo hi \\\n    <<EOF\nbody\nEOF\n" + REAL_HEALTHCHECK,
        'HEALTHCHECK <<EOF\nCMD ["true"]\nEOF\n',
        "RUN echo $((1<<2))\n" + REAL_HEALTHCHECK,
    ],
    ids=[
        "before-healthcheck",
        "after-healthcheck",
        "copy-heredoc",
        "copy-heredoc-dash",
        "double-quoted-delimiter",
        "quoted-delimiter-with-escaped-quote",
        "unclosed-quoted-delimiter",
        "single-quoted-delimiter",
        "continuation-introducer",
        "healthcheck-heredoc",
        "unquoted-bitshift",
    ],
)
def test_heredoc_introducer_anywhere_refuses_with_exact_message(text: str) -> None:
    """Kills m13-heredoc-parsed, m48-heredoc-healthcheck-excluded and m49-heredoc-healthcheck-only-scan."""
    assert_healthcheck_refusal(text, _HEREDOC_REFUSAL)


def test_heredoc_refusal_happens_before_reading_body_lines() -> None:
    """Kills m50-late-scan-bodies: body trailing continuation never masks the refusal."""
    assert_healthcheck_refusal("RUN <<EOF\nbody \\\n", _HEREDOC_REFUSAL)
    assert_healthcheck_refusal(
        "RUN <<EOF\nHEALTHCHECK NONE\nnot closed\n",
        _HEREDOC_REFUSAL,
    )


@pytest.mark.parametrize(
    "instruction",
    [
        'RUN echo "a << b"',
        "RUN echo 'a << b'",
        r"RUN echo \<\<literal",
        'RUN echo "$((1<<2))"',
        "RUN echo '$((1<<2))'",
        r'RUN echo "a\"<< b"',
    ],
    ids=[
        "double-quoted-double-angle",
        "single-quoted-double-angle",
        "escaped-double-angle",
        "double-quoted-bitshift",
        "single-quoted-bitshift",
        "escaped-quote-inside-double-quote",
    ],
)
def test_quoted_and_escaped_heredoc_markers_are_quiet(instruction: str) -> None:
    """Kills m46-heredoc-substring-detector and m51-heredoc-escaped-detected."""
    assert _quiet_budget(instruction) == 165.0


def test_here_string_triple_angle_is_quiet() -> None:
    """Kills m47-heredoc-herestring-detected and m46-heredoc-substring-detector."""
    assert _quiet_budget("RUN bash -c 'cat' <<< payload") == 165.0


@pytest.mark.parametrize(
    "instruction",
    [
        "RUN echo a < < b",
        "RUN echo a << b",
        'RUN echo a <<""',
        "RUN echo a <<''",
        'RUN echo a <<-""',
        'RUN cat<<<"x"',
    ],
    ids=[
        "spaced-angle-operator",
        "space-after-introducer",
        "empty-double-quoted-delimiter",
        "empty-single-quoted-delimiter",
        "empty-dash-quoted-delimiter",
        "bare-here-string",
    ],
)
def test_spaced_angle_operators_and_empty_delimiters_are_quiet(instruction: str) -> None:
    """Kills m52-heredoc-strips-whitespace-before-scan and m53-heredoc-empty-delimiter-detected."""
    assert _quiet_budget(instruction) == 165.0


def test_comment_lines_with_heredoc_markers_are_quiet() -> None:
    """Kills m54-heredoc-comment-lines-scanned and m13-comment-not-skipped-in-continuation."""
    assert _quiet_budget("# RUN <<EOF ignored comment\n") == 165.0
    assert _quiet_budget("RUN echo hi \\\n# <<EOF comment in continuation\n  ok\n") == 165.0


def test_real_dockerfile_is_quiet_and_derives_165_seconds() -> None:
    """Kills m46-heredoc-substring-detector on the real Dockerfile and pins 165s."""
    timing = image_health.load_health_timing()
    assert timing.budget_seconds == 165.0
    assert timing.budget_nanoseconds == 165_000_000_000
