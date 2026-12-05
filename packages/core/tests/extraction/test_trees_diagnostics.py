"""html_diagnostics form controls: hidden and password values are dropped at collection time."""

from __future__ import annotations

from crawlutron.extraction.trees import html_diagnostics
from safe_url import HostPolicy, NormalizedUrl

_SOURCE = NormalizedUrl("https://example.test/", policy=HostPolicy.unrestricted())


def _controls(html: str) -> list[dict]:
    diagnostics = html_diagnostics(html, _SOURCE)
    assert "forms" in diagnostics
    return diagnostics["forms"][0]["controls"]


def test_hidden_control_value_is_dropped_from_diagnostics():
    """A hidden input's value never reaches caller-visible diagnostics (#1940)."""
    controls = _controls('<form><input type="hidden" name="csrf" value="S3CRET"></form>')
    assert controls[0]["type"] == "hidden"
    assert controls[0]["name"] == "csrf"
    assert "value" not in controls[0]


def test_password_control_value_is_dropped_from_diagnostics():
    """A password input's value never reaches caller-visible diagnostics (#1940)."""
    controls = _controls('<form><input type="password" name="pw" value="hunter2"></form>')
    assert controls[0]["type"] == "password"
    assert "value" not in controls[0]


def test_hidden_control_mixed_case_and_whitespace_is_dropped():
    """Secret-type matching ignores case and surrounding whitespace (#1940)."""
    controls = _controls('<form><input type=" Hidden " name="csrf" value="S3CRET"></form>')
    assert "value" not in controls[0]


def test_text_and_email_controls_keep_value():
    """Ordinary inputs still carry their values (#1940 quiet row)."""
    controls = _controls('<form><input type="text" name="q" value="needle"></form>')
    assert controls[0]["value"] == "needle"
    controls = _controls('<form><input type="email" name="e" value="a@b.test"></form>')
    assert controls[0]["value"] == "a@b.test"


def test_untyped_control_keeps_value():
    """An untyped input defaults to text and keeps its value (#1940 quiet row)."""
    controls = _controls('<form><input name="q" value="needle"></form>')
    assert controls[0]["type"] == "text"
    assert controls[0]["value"] == "needle"


def test_hidden_control_without_value_stays_absent():
    """A hidden input with no value attribute stays absent, not value=\"\" (#1940 quiet row)."""
    controls = _controls('<form><input type="hidden" name="csrf"></form>')
    assert controls[0]["type"] == "hidden"
    assert "value" not in controls[0]
