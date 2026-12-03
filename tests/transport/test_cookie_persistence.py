"""Cookie persistence - pure tests (no mocks)."""

from crawlutron.transport.cookie_jar import CookieJar
from tests._cookie_helpers import write_legacy_jar
from tests._policy_factories import canonical


def test_cookie_jar_load_restores_a_legacy_jar_file(tmp_path):
    """A legacy ``{host: {name: value}}`` file imports into the shared namespace."""
    path = tmp_path / "cookies.json"
    write_legacy_jar(
        path,
        {"example.com": {"session_id": "abc123", "pref": "dark"}, "other.com": {"token": "xyz"}},
    )

    loaded = CookieJar.import_from_file(str(path))

    assert loaded.cookie_header_for(canonical("http://example.com/")) == "session_id=abc123; pref=dark"
    assert loaded.cookie_header_for(canonical("http://other.com/")) == "token=xyz"
    assert loaded.cookie_header_for(canonical("http://unknown.com/")) == ""


def test_cookie_jar_load_missing_file_returns_empty():
    """Loading from non-existent file returns empty jar."""
    jar = CookieJar.import_from_file("/nonexistent/path/cookies.json")
    assert jar.cookie_header_for(canonical("http://example.com/")) == ""


def test_cookie_jar_load_corrupted_file_returns_empty(tmp_path):
    """Loading from corrupted JSON returns empty jar (no crash)."""
    path = tmp_path / "corrupt.json"
    path.write_text("not valid json")
    jar = CookieJar.import_from_file(str(path))
    assert jar.cookie_header_for(canonical("http://example.com/")) == ""


def test_cookie_jar_load_restores_multiple_domains(tmp_path):
    """Multiple domains are all preserved."""
    path = tmp_path / "cookies.json"
    write_legacy_jar(path, {f"domain{i}.com": {f"val{i}": str(i)} for i in range(5)})

    loaded = CookieJar.import_from_file(str(path))

    for i in range(5):
        assert loaded.cookie_header_for(canonical(f"http://domain{i}.com/")) == f"val{i}={i}"
