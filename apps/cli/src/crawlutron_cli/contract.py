"""Derive the CLI's dialed routes from the service's live discovery record.

The CLI keeps no endpoint table: it proves the advertised contract and refuses
by name when the service does not offer what the CLI must dial.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from crawlutron.models.crawl_extraction_method import CrawlExtractionMethod

__all__ = ["WELL_KNOWN_PATH", "ContractMismatch", "ServiceContract", "prove_contract"]

#: The bootstrap door; its own location is the one path a client must know.
WELL_KNOWN_PATH = "/.well-known/crawler-service"

#: Links the CLI dials (liveness, result retrieval, trace) plus the caps door.
_REQUIRED_LINKS = ("liveness", "capabilities", "result_retrieval", "trace")

#: The operation the crawl command performs; matched by terminal segment so a
#: service that moves the path is followed rather than refused.
_CRAWL_OPERATION = "crawl"

_REQUEST_ID_PLACEHOLDER = "{request_id}"


class ContractMismatch(Exception):
    """The service does not advertise a contract this CLI can dial."""


@dataclass(frozen=True)
class ServiceContract:
    """Every route the CLI dials, as the service advertised them."""

    crawl_path: str
    result_template: str
    trace_template: str
    health_path: str


def _fetch(client: httpx.Client, base_url: str, path: str, label: str) -> dict[str, object]:
    """GET one discovery document, refusing a non-200 or a non-object body by name."""
    response = client.get(f"{base_url}{path}")
    if response.status_code != 200:
        raise ContractMismatch(f"GET {label} answered {response.status_code}, not 200")
    try:
        payload = response.json()
    except ValueError:
        raise ContractMismatch(f"GET {label} did not answer JSON") from None
    if not isinstance(payload, dict):
        raise ContractMismatch(f"GET {label} answered {type(payload).__name__}, not a JSON object")
    return payload


def _links(well_known: dict[str, object]) -> dict[str, str]:
    """The advertised links, each required key pinned to a rooted path."""
    links = well_known.get("links")
    if not isinstance(links, dict):
        raise ContractMismatch(f"{WELL_KNOWN_PATH} does not advertise a links map")
    derived: dict[str, str] = {}
    for key in _REQUIRED_LINKS:
        value = links.get(key)
        if not isinstance(value, str) or not value.startswith("/"):
            raise ContractMismatch(f"{WELL_KNOWN_PATH} does not advertise a rooted '{key}' link")
        derived[key] = value
    return derived


def _crawl_path(well_known: dict[str, object]) -> str:
    """The advertised POST door whose terminal segment names the crawl operation."""
    advertised = well_known.get("recommended_endpoints")
    if not isinstance(advertised, list):
        raise ContractMismatch(f"{WELL_KNOWN_PATH} does not advertise recommended_endpoints")
    for entry in advertised:
        if not isinstance(entry, str):
            continue
        method, _, path = entry.partition(" ")
        if method == "POST" and path.rstrip("/").rsplit("/", 1)[-1] == _CRAWL_OPERATION:
            return path
    raise ContractMismatch(
        f"{WELL_KNOWN_PATH} advertises no POST {_CRAWL_OPERATION} endpoint; advertised: {advertised!r}"
    )


def _identity(payload: dict[str, object], label: str) -> tuple[object, object]:
    """The service name and version a discovery document declares."""
    if "service" not in payload or "version" not in payload:
        raise ContractMismatch(f"GET {label} does not name its service and version")
    return payload["service"], payload["version"]


def _check_identity(well_known: dict[str, object], capabilities: dict[str, object], caps_path: str) -> None:
    """Refuse a service whose two discovery documents name different builds."""
    discovery_identity = _identity(well_known, WELL_KNOWN_PATH)
    capability_identity = _identity(capabilities, caps_path)
    if discovery_identity != capability_identity:
        raise ContractMismatch(
            "service identity skew: "
            f"{WELL_KNOWN_PATH} says {discovery_identity!r}, {caps_path} says {capability_identity!r}"
        )


def _check_extractions(capabilities: dict[str, object], caps_path: str) -> None:
    """Refuse a service missing an extraction method the CLI offers.

    Extra service support is not a CLI defect: a newer service may know methods
    this CLI has not learned yet, and the CLI simply never sends them.
    """
    advertised = capabilities.get("supported_extractions")
    if not isinstance(advertised, list) or not all(isinstance(item, str) for item in advertised):
        raise ContractMismatch(f"GET {caps_path} does not advertise supported_extractions")
    offered = {member.value for member in CrawlExtractionMethod}
    missing = sorted(offered - set(advertised))
    if missing:
        raise ContractMismatch(f"service does not support extraction methods the CLI offers: {missing}")


def _template(links: dict[str, str], key: str) -> str:
    """A retrieval link must carry the placeholder the client fills in."""
    template = links[key]
    if _REQUEST_ID_PLACEHOLDER not in template:
        raise ContractMismatch(
            f"{WELL_KNOWN_PATH} advertises a '{key}' link without {_REQUEST_ID_PLACEHOLDER}: {template!r}"
        )
    return template


def prove_contract(client: httpx.Client, base_url: str) -> ServiceContract:
    """Fetch and validate both discovery documents, deriving every dialed route."""
    well_known = _fetch(client, base_url, WELL_KNOWN_PATH, WELL_KNOWN_PATH)
    links = _links(well_known)
    caps_path = links["capabilities"]
    capabilities = _fetch(client, base_url, caps_path, caps_path)
    _check_identity(well_known, capabilities, caps_path)
    _check_extractions(capabilities, caps_path)
    return ServiceContract(
        crawl_path=_crawl_path(well_known),
        result_template=_template(links, "result_retrieval"),
        trace_template=_template(links, "trace"),
        health_path=links["liveness"],
    )
