"""A launch with no egress settings refuses instead of silently dialing (#1814).

The browser's proxy is the only SSRF gate in front of every render, so a driver
that cannot build it must not fall through to "no proxy, carry on".
"""

import dataclasses

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.transport.browser_driver import BrowserDriver
from crawlutron.transport.browser_egress import DirectEgressRefused


def test_a_driver_without_settings_refuses_to_build_launch_kwargs():
    """The absent-settings case is a named refusal, not kwargs without a proxy."""
    driver = BrowserDriver()
    with pytest.raises(DirectEgressRefused, match="allow_direct_egress"):
        driver.browser_kwargs({})


async def test_the_launch_path_refuses_before_any_browser_is_built(monkeypatch):
    """The refusal precedes the factory: no browser process starts unproxied."""
    from crawlutron.transport import browser_driver as module

    launched: list[dict[str, object]] = []

    def factory(**kwargs: object):
        launched.append(kwargs)
        raise AssertionError("the launch factory must not run without egress settings")

    monkeypatch.setattr(module, "create_camoufox_browser", factory)
    driver = BrowserDriver()
    with pytest.raises(DirectEgressRefused):
        await driver.open_page({})
    assert launched == []
    assert driver.browser is None


def test_the_explicit_escape_returns_unproxied_kwargs_and_warns_once(caplog):
    """Direct dialing is possible, but only on the record."""
    driver = BrowserDriver(allow_direct_egress=True)
    with caplog.at_level("WARNING"):
        kwargs = driver.browser_kwargs({})
    assert "proxy" not in kwargs
    assert "browser_launch_direct_egress" in caplog.text
    # Once per driver, not once per render: a page-per-render caller would
    # otherwise drown the log in the same line.
    caplog.clear()
    driver.browser_kwargs({})
    assert "browser_launch_direct_egress" not in caplog.text


def test_settings_install_the_egress_proxy_and_stay_quiet(caplog):
    """The quiet half: a configured proxy rides the kwargs and no refusal fires."""
    settings = dataclasses.replace(CrawlerSettings.from_mapping(), egress_proxy_url="http://127.0.0.1:3128")
    driver = BrowserDriver(settings=settings)
    with caplog.at_level("WARNING"):
        kwargs = driver.browser_kwargs({})
    assert kwargs["proxy"] == {"server": "http://127.0.0.1:3128"}
    assert "browser_launch_direct_egress" not in caplog.text
