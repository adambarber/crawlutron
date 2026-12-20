"""Header NAMES carry the same injectable-bytes law as values (#544/S3)."""

import pytest
from pydantic import ValidationError

from crawlutron.models.crawl_policy import CrawlPolicy


def _assert_header_name_refused(name: str) -> None:
    with pytest.raises(ValidationError, match="smuggle"):
        CrawlPolicy(headers={name: "value"})


@pytest.mark.parametrize(
    "name",
    ["X-Evil\r\nX-Injected: yes", "X-Bad\n", "X-Nul\x00", "X-Bel\x07", "X-Del\x7f"],
)
def test_header_name_with_wire_bytes_is_refused(name: str) -> None:
    _assert_header_name_refused(name)


@pytest.mark.parametrize(
    "name",
    [
        "X Bad",
        "X\tBad",
        "X:Bad",
        "X@Bad",
        "X,Y",
        "X=Bad",
        'X"Bad',
        "X[Bad]",
        "X\\Bad",
        "",
        "X-\u00e9",
        "\uff38-Bad",
    ],
)
def test_header_name_outside_the_rfc7230_token_grammar_is_refused(name: str) -> None:
    _assert_header_name_refused(name)


_TCHAR_ALPHABET = "!#$%&'*+-.^_`|~0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


@pytest.mark.parametrize("name", ["Accept", "X-Custom-Header", "X_Tenant", "A1", _TCHAR_ALPHABET])
def test_token_names_still_admit(name: str) -> None:
    policy = CrawlPolicy(headers={name: "value"})
    assert name in policy.headers


def test_clean_names_still_admit() -> None:
    policy = CrawlPolicy(headers={"Accept": "text/html", "X-Custom-Header": "v"})
    assert policy.headers["Accept"] == "text/html"
