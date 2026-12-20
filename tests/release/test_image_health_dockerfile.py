"""Dockerfile heredoc grammar and quiet/refusal matrix for HEALTHCHECK derivation."""

from __future__ import annotations

import sys
from collections.abc import Callable
from types import FrameType

import pytest

from scripts.release import dockerfile_heredoc, image_health
from scripts.release.dockerfile_heredoc import logical_instructions
from tests.release._image_health_doubles import REAL_HEALTHCHECK, assert_healthcheck_refusal
from utils.image_health_model import HeredocScan

_HEREDOC_REFUSAL = "Dockerfile heredoc syntax is not supported for HEALTHCHECK derivation"
_NON_HEREDOC_HEALTHCHECK = "HEALTHCHECK has an invalid option token: '<<EOF'"
_Tracer = Callable[[FrameType, str, object], "_Tracer | None"]


def _quiet_budget(prefix: str) -> float:
    separator = "" if prefix.endswith("\n") else "\n"
    try:
        timing = image_health.parse_healthcheck(prefix + separator + REAL_HEALTHCHECK)
    except Exception as exc:
        pytest.fail(f"quiet fixture raised {type(exc).__name__}: {exc}")
    assert timing.budget_nanoseconds == 165_000_000_000
    return timing.budget_seconds


@pytest.mark.parametrize(
    "text",
    [
        "RUN <<EOF\nbody\nEOF\n",
        REAL_HEALTHCHECK + "\nRUN <<EOF\nbody\nEOF",
        "RUN << EOF\nbody\nEOF\n",
        "RUN <<\tEOF\nbody\nEOF\n",
        "RUN <<\rEOF\nbody\nEOF\n",
        "RUN << 'EOF'\nbody\nEOF\n",
        'RUN << "EOF"\nbody\nEOF\n',
        "RUN <<-EOF\n\tbody\n\tEOF\n",
        "RUN << -EOF\nbody\n-EOF\n",
        "RUN << -'EOF'\nbody\n-'EOF'\n",
        "RUN echo a << b\n",
        "RUN echo a << b c\n",
        "RUN echo $(( 1 << 2 ))\n",
        "RUN echo hi \\\n<<EOF\nbody\nEOF\n",
        "RUN 12<<EOF\nbody\nEOF\n",
        'RUN <<"EO"F\nbody\nEOF\n',
        "RUN <<'EO'F\nbody\nEOF\n",
        "RUN <<'E O'F\nbody\nE OF\n",
        "COPY <<EOF /app/x\nbody\nEOF\n",
        "COPY <<-EOF /app/x\nbody\nEOF\n",
        'COPY <<"EOF" /app/x\nbody\nEOF\n',
        'COPY <<"E\\"OF" /app/x\nbody\nEOF\n',
        "RUN <<'EOF'\nbody\nEOF\n",
        "RUN echo hi \\\n    <<EOF\nbody\nEOF\n",
        "ONBUILD RUN << EOF\nbody\nEOF\n",
        "ONBUILD COPY <<EOF /x\nbody\nEOF\n",
        'RUN --mount=type=cache,target="/a b" << EOF\nbody\nEOF\n',
        "COPY --chown=0:0 << EOF /x\nbody\nEOF\n",
        "# escape=`\nRUN echo hi `\n<< EOF\nbody\nEOF\n",
        "# hello\nRUN << EOF\nbody\nEOF\n",
        "RUN <<${UNSET}\nbody\n${UNSET}\n",
        'RUN <<"${UNSET}"\nbody\n${UNSET}\n',
        "RUN <<$UNSET\nbody\n$UNSET\n",
        'RUN <<"$UNSET"\nbody\n$UNSET\n',
        "RUN <<EOF\nHEALTHCHECK NONE\nnot closed\n",
        "RUN << EOF\nHEALTHCHECK NONE\nEOF\n",
        "RUN <<\tEOF\nHEALTHCHECK NONE\nEOF\n",
        "RUN <<\rEOF\nHEALTHCHECK NONE\nEOF\n",
        'RUN << "EOF"\nHEALTHCHECK NONE\nEOF\n',
        "RUN <<EOF\nbody \\\n",
        "RUN <<EOF\rbody\rEOF\r",
        "   \\\n   RUN <<EOF\nbody\nEOF\n",
        "# escape=\nRUN << EOF\nbody\nEOF\n",
        "# foo=bar\nRUN << EOF\nbody\nEOF\n",
        r"RUN --mount=x\ y << EOF" + "\nbody\nEOF\n",
    ],
    ids=[
        "run-adjacent",
        "after-healthcheck",
        "space-after-introducer",
        "tab-after-introducer",
        "cr-after-introducer",
        "space-quoted-single",
        "space-quoted-double",
        "dash-adjacent",
        "dash-in-delimiter",
        "space-dash-quoted",
        "space-after-introducer-word",
        "space-after-introducer-two-words",
        "spaced-arithmetic-shift",
        "continuation-operator",
        "fd-prefix",
        "quote-adjacent-name",
        "single-quote-adjacent-name",
        "quoted-mixed-space",
        "copy-heredoc",
        "copy-heredoc-dash",
        "copy-double-quoted-delimiter",
        "copy-quoted-escaped-quote",
        "single-quoted-delimiter",
        "continuation-introducer",
        "onbuild-run-space",
        "onbuild-copy-adjacent",
        "flag-quoted-space",
        "flag-chown-space",
        "escape-directive-backtick-continuation",
        "leading-comment-directive",
        "dollar-brace-unset",
        "quoted-brace-unset",
        "dollar-unset",
        "quoted-dollar-unset",
        "body-fake-healthcheck-not-closed",
        "body-fake-healthcheck-space",
        "body-fake-healthcheck-tab",
        "body-fake-healthcheck-cr",
        "body-fake-healthcheck-quoted-space",
        "streaming-refusal-before-body-continuation",
        "cr-only-separator",
        "continuation-leading-space-assembly",
        "empty-directive-value",
        "invalid-directive-key",
        "flag-escape-scan",
    ],
)
def test_heredoc_instruction_anywhere_refuses_with_exact_message(text: str) -> None:
    """Kills whitespace-skip, body-healthcheck-accepted and any-instruction."""
    assert_healthcheck_refusal(text, _HEREDOC_REFUSAL)


@pytest.mark.parametrize(
    "text",
    [
        'RUN echo "a << b"',
        "RUN echo 'a << b'",
        r"RUN echo \<\<literal",
        'RUN echo "$((1<<2))"',
        "RUN echo '$((1<<2))'",
        r'RUN echo "a\"<< b"',
        "RUN echo $((1<<2))",
        'COPY <<"unclosed /app\nbody\n',
        "RUN echo a < < b",
        'RUN echo a <<""',
        "RUN echo a <<''",
        'RUN echo a <<-""',
        'RUN cat<<<"x"',
        "RUN bash -c 'cat' <<< payload",
        "RUN <<- EOF\nbody\nEOF\n",
        "RUN <<\fEOF\nbody\nEOF\n",
        "RUN <<\vEOF\nbody\nEOF\n",
        "RUN <<${UNSET:-a}\nbody\n${UNSET:-a}\n",
        'RUN <<"${UNSET:-a}"\nbody\n${UNSET:-a}\n',
        'RUN << "${UNSET:-a}"\nbody\n${UNSET:-a}\n',
        "RUN <<'EOF\nbody\nEOF\n",
        'RUN <<"EOF\nbody\nEOF\n',
        'RUN <<""\nbody\n',
        "RUN ['cat', '<<EOF']\n",
        'RUN ["cat", "<<EOF"]\n',
        'COPY ["<<EOF", "/x"]\n',
        'ADD ["a", "] <<EOF"]\n',
        'RUN ["cat", "<<EOF"\nbody\nEOF\n',
        "ONBUILD ONBUILD RUN << EOF\nbody\nEOF\n",
        'ONBUILD RUN ["cat", "<<EOF"]\n',
        "ONBUILD ENV <<EOF\nbody\n",
        "# RUN <<EOF ignored comment\n",
        "RUN echo hi \\\n# <<EOF comment in continuation\n  ok\n",
        "#\n# escape=`\nRUN echo hi `\n<< EOF\nbody\nEOF\n",
        "# escape=`\nRUN echo hi \\\n<< EOF\nbody\nEOF\n",
        'RUN <<"E\\\\"OF"\nbody\nE"OF\n',
        'RUN --mount="x << EOF\nbody\nEOF\n',
        "RUN echo <<<< EOF\n",
        "RUN echo ${UNSET:-<<EOF}\nbody\n",
        'RUN echo "$@"',
        'RUN echo "${"',
        'RUN echo "${}"',
        'RUN echo "${UNSET',
        'RUN echo "${UNSET:',
        'RUN echo "${UNSET:#x}"',
        'RUN echo "${UNSET:-a',
        'RUN echo "${UNSET/a',
        'RUN echo "${UNSET/a/b',
        'RUN echo "${UNSET@x}"',
        '# escape=`\nRUN echo "abc\\',
        "ONBUILD\n",
    ],
    ids=[
        "double-quoted-double-angle",
        "single-quoted-double-angle",
        "escaped-double-angle",
        "double-quoted-bitshift",
        "single-quoted-bitshift",
        "escaped-quote-inside-double-quote",
        "unquoted-bitshift",
        "unclosed-quoted-delimiter",
        "spaced-angle-operator",
        "empty-double-quoted-delimiter",
        "empty-single-quoted-delimiter",
        "empty-dash-quoted-delimiter",
        "bare-here-string",
        "spaced-here-string",
        "dash-space-eof",
        "formfeed-delimiter",
        "vtab-delimiter",
        "unquoted-modifier-reset",
        "quoted-modifier-reset",
        "spaced-quoted-modifier-reset",
        "unclosed-single-quote-delimiter",
        "unclosed-double-quote-delimiter",
        "empty-quote-delimiter",
        "shell-list-not-json",
        "json-string-array",
        "copy-json-string-array",
        "add-json-string-array",
        "malformed-json-fallback",
        "nested-onbuild-depth",
        "onbuild-json-array",
        "onbuild-env",
        "comment-line",
        "comment-in-continuation",
        "comment-stops-escape-directive",
        "backtick-escape-backslash-not-continuation",
        "escaped-quote-in-double",
        "unclosed-flag-quote",
        "four-angle-here-string",
        "modifier-pattern-heredoc",
        "special-parameter-dollar",
        "dollar-brace-open",
        "dollar-empty-brace",
        "dollar-unterminated-name",
        "dollar-colon-missing-modifier",
        "dollar-colon-raw-modifier",
        "dollar-modifier-missing-brace",
        "dollar-slash-missing-pattern-end",
        "dollar-slash-missing-replacement-end",
        "dollar-unsupported-modifier",
        "double-quote-trailing-escape",
        "onbuild-without-arguments",
    ],
)
def test_quiet_heredoc_forms_keep_exact_165_second_budget(text: str) -> None:
    """Kills word-suffix-anchor, dash-space-confused, unclosed-quote-refused,
    onbuild-depth, dollar-buffer-reset and m13-comment-not-skipped-in-continuation."""
    assert _quiet_budget(text) == 165.0


def test_healthcheck_heredoc_shape_is_a_non_heredoc_invalid_option_error() -> None:
    """Kills any-instruction: HEALTHCHECK is not a heredoc carrier; option parsing refuses it."""
    assert_healthcheck_refusal('HEALTHCHECK <<EOF\nCMD ["true"]\nEOF\n', _NON_HEREDOC_HEALTHCHECK)


@pytest.mark.parametrize(
    "text",
    [
        "# escape=x\nRUN << EOF\nbody\nEOF\n",
        "# escape=`\n# escape=`\nRUN << EOF\nbody\nEOF\n",
    ],
    ids=["invalid-escape", "duplicate-escape"],
)
def test_invalid_or_duplicate_escape_directive_stops_without_heredoc_refusal(text: str) -> None:
    """Kills escape-directive-ignored: invalid/duplicate escape stops BuildKit parsing."""
    assert list(logical_instructions(text)) == []
    assert_healthcheck_refusal(text + REAL_HEALTHCHECK, "Dockerfile declares no HEALTHCHECK instruction")


def test_heredoc_refusal_happens_before_reading_body_lines() -> None:
    """Kills body-healthcheck-accepted: body trailing continuation never masks the refusal."""
    assert_healthcheck_refusal("RUN <<EOF\nbody \\\n", _HEREDOC_REFUSAL)
    assert_healthcheck_refusal("RUN <<EOF\nHEALTHCHECK NONE\nnot closed\n", _HEREDOC_REFUSAL)
    yielded = list(logical_instructions("RUN <<EOF\nHEALTHCHECK NONE\nEOF\n"))
    assert len(yielded) == 1
    assert yielded[0].heredoc is HeredocScan.HEREDOC


def test_empty_trailing_continuation_is_refused_as_incomplete() -> None:
    """Kills continuation-joins-space on an empty assembled instruction line."""
    assert_healthcheck_refusal("\\\n", "Dockerfile HEALTHCHECK ends with an incomplete continuation")


def test_trailing_continuation_at_eof_is_flagged_on_the_logical_instruction() -> None:
    """Kills flag-drop: the trailing continuation at EOF sets unterminated_continuation True."""
    text = "HEALTHCHECK --interval=30s \\\n"
    yielded = list(logical_instructions(text))
    assert len(yielded) == 1
    assert yielded[0].unterminated_continuation is True
    assert_healthcheck_refusal(text, "Dockerfile HEALTHCHECK ends with an incomplete continuation")


@pytest.mark.parametrize("length", [65535, 65536], ids=["at-65535", "over-65535"])
def test_lines_over_64kib_are_scanned_before_the_healthcheck(length: int) -> None:
    """Kills 64KiB cap: a 65535/65536-byte line before HEALTHCHECK still derives 165.0s."""
    prefix = "RUN echo " + "x" * (length - len("RUN echo "))
    assert len(prefix) == length
    assert _quiet_budget(prefix) == 165.0


def test_continuation_joins_without_inserted_space() -> None:
    """Kills continuation-joins-space: 'RUN cat\\' + '<<EOF' stays one non-heredoc word."""
    assert _quiet_budget("RUN cat\\\n<<EOF\nbody\nEOF\n") == 165.0
    assert _quiet_budget("RUN cat\\\n<< EOF\nbody\nEOF\n") == 165.0


def _scan_line_events(text: str) -> int:
    target = dockerfile_heredoc.__file__
    count = 0

    def tracer(frame: FrameType, event: str, arg: object) -> _Tracer | None:
        nonlocal count
        if event == "line" and frame.f_code.co_filename == target:
            count += 1
        return tracer

    previous = sys.gettrace()
    sys.settrace(tracer)
    try:
        assert sum(1 for _ in logical_instructions(text)) == 1
    finally:
        sys.settrace(previous)
    return count


def test_hostile_instruction_line_work_scales_linearly() -> None:
    """Kills linear-scan-retry: 1x/2x/4x hostile single-line scans scale line events linearly."""
    events = [_scan_line_events("RUN echo " + "a " * count + "\n") for count in (40, 80, 160)]
    assert 1.6 <= events[1] / events[0] <= 2.3, events
    assert 3.0 <= events[2] / events[0] <= 4.6, events


def test_real_dockerfile_is_quiet_and_derives_165_seconds() -> None:
    """Kills any-instruction and the stale fixed budget on the real Dockerfile."""
    timing = image_health.load_health_timing()
    assert timing.budget_seconds == 165.0
    assert timing.budget_nanoseconds == 165_000_000_000
