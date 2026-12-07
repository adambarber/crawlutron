"""Every port a README states is the service's own ``SERVICE_PORT``, at the stating layer.

The claim is two literals, one written and one derived; a gate keyed on the literal
``8765`` would pass while a second README still advertised the old number.
"""

from __future__ import annotations

import re

from crawlutron.deployment import DEFAULT_BASE_URL
from crawlutron_sdk.wire import DEFAULT_BASE_URL as SDK_DEFAULT_BASE_URL
from crawlutron_service.runtime import SERVICE_PORT
from tests.invariants._readme_documents import readme_texts

#: Where a README states a port: a loopback URL, a published mapping, a flag, or prose.
_LOOPBACK_PORT = re.compile(r"(?:127\.0\.0\.1|localhost):(\d+)")
_PUBLISHED_PORT = re.compile(r"(?:^|\s)-p(?:ublish)?[=\s]+(?:\S+?:)?(\d+):\d+")
_FLAG_PORT = re.compile(r"--port[= ](\d+)")
_PORT_WORD = re.compile(r"\bport\b", re.I)
_BACKTICK_INT = re.compile(r"`(\d{2,5})`")


def _stated_ports(line: str) -> list[int]:
    """Each port one README line states: loopback URL, published mapping, flag, or prose."""
    found = [int(value) for value in _LOOPBACK_PORT.findall(line)]
    found += [int(value) for value in _PUBLISHED_PORT.findall(line)]
    found += [int(value) for value in _FLAG_PORT.findall(line)]
    if _PORT_WORD.search(line):
        found += [int(value) for value in _BACKTICK_INT.findall(line) if 1024 <= int(value) <= 65535]
    return list(dict.fromkeys(found))


def _port_offenders(documents: dict[str, str], port: int = SERVICE_PORT) -> list[str]:
    """Every README port statement that disagrees with the service's own port."""
    offenders: list[str] = []
    for document, text in sorted(documents.items()):
        for number, line in enumerate(text.splitlines(), start=1):
            for stated in _stated_ports(line):
                if stated != port:
                    offenders.append(f"{document}:{number}: states port {stated}; SERVICE_PORT is {port}")
    return offenders


def test_every_port_a_readme_states_is_the_service_port() -> None:
    assert not (failures := _port_offenders(readme_texts())), "; ".join(failures)


def test_the_sdk_and_deployment_default_base_urls_are_one_address() -> None:
    """Each package declares its own default; they must name one address, and it is the service's.

    This subsumes the former parsed-port pin: it compares the two literals to
    each other and to SERVICE_PORT, so either side drifting reds.
    """
    assert SDK_DEFAULT_BASE_URL == DEFAULT_BASE_URL == f"http://127.0.0.1:{SERVICE_PORT}"


def test_the_port_gate_reds_every_readme_when_the_constant_moves() -> None:
    """The discriminating probe: a gate keyed on the literal 8765 stays green here."""
    failures = _port_offenders(readme_texts(), port=SERVICE_PORT + 1)
    named = {failure.split(":", 1)[0] for failure in failures}
    assert {"README.md", "apps/mcp/README.md", "apps/service/README.md"} <= named, failures


def test_port_gate_bites_a_stale_published_port() -> None:
    documents = {"fake/README.md": "```bash\ndocker run -p 8000:8000 image\n```\n"}
    assert _port_offenders(documents) == [
        f"fake/README.md:2: states port 8000; SERVICE_PORT is {SERVICE_PORT}"
    ]


def test_port_gate_bites_a_stale_loopback_url() -> None:
    documents = {"fake/README.md": "```sh\ncrawl --base-url http://127.0.0.1:8000/x\n```\n"}
    assert _port_offenders(documents) == [
        f"fake/README.md:2: states port 8000; SERVICE_PORT is {SERVICE_PORT}"
    ]


def test_port_gate_bites_a_stale_flagged_port() -> None:
    documents = {"fake/README.md": "serve it with `--port 8000` now\n"}
    assert _port_offenders(documents) == [
        f"fake/README.md:1: states port 8000; SERVICE_PORT is {SERVICE_PORT}"
    ]


def test_port_gate_bites_stale_prose() -> None:
    """Prose is where the second README hid: `The port is fixed at 8000`."""
    documents = {"fake/README.md": "The port is fixed at `8000`, and nothing else.\n"}
    assert _port_offenders(documents) == [
        f"fake/README.md:1: states port 8000; SERVICE_PORT is {SERVICE_PORT}"
    ]


def test_every_production_declaration_of_the_service_port_agrees() -> None:
    """Four modules declare the service port; one value, or this names the drift."""
    from crawlutron.config.sidecar import SidecarConfig
    from crawlutron_sdk.wire import DEFAULT_BASE_URL as SDK_BASE_URL

    ingress = SidecarConfig.for_ingress({})
    assert ingress.bind_port == SERVICE_PORT
    assert ingress.upstream_port == SERVICE_PORT
    assert urlparse(SDK_BASE_URL).port == SERVICE_PORT
