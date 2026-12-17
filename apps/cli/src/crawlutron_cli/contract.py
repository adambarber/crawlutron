"""Derive the CLI's dialed routes from the service's live discovery record.

The CLI keeps no endpoint table: it proves the advertised contract and refuses
by name when the service does not offer what the CLI must dial.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from string import Formatter
from urllib.parse import urlparse

import httpx

from crawlutron.discovery.links import WELL_KNOWN_LINK
from crawlutron.models.crawl_extraction_method import CrawlExtractionMethod
from crawlutron.models.json_value import JsonValue
from crawlutron.safety.json_safe import ParseRefused, parse_json

from .body import DISCOVERY_MAX_DEPTH, BodyTooLarge, read_body

__all__ = [
    "ContractMismatch",
    "DEFAULT_CONTRACT",
    "DiscoveryMissing",
    "MIN_SUPPORTED_SERVICE_VERSION",
    "ServiceContract",
    "prove_contract",
]

#: The oldest service build the CLI's discovery contract was written against.
MIN_SUPPORTED_SERVICE_VERSION = "0.6.0"

#: Links the discovery contract requires (liveness, capabilities, admit, retrieval, trace).
_REQUIRED_LINKS = ("liveness", "capabilities", "admit", "result_retrieval", "trace")

#: The operation the crawl command performs; the advertised path must end in it and
#: be admitted as /v<digits>/crawl (one trailing slash allowed).
_CRAWL_OPERATION = "crawl"


class ContractMismatch(Exception):
    """The service does not advertise a contract this CLI can dial."""


class DiscoveryMissing(ContractMismatch):
    """The service predates the discovery door (a 404): fall back loudly."""


@dataclass(frozen=True)
class ServiceContract:
    """Every route the CLI dials, as the service advertised them."""

    crawl_path: str
    admit_path: str
    result_template: str
    trace_template: str


#: The documented routes an older service serves without a discovery record.
DEFAULT_CONTRACT = ServiceContract(
    crawl_path="/v1/crawl",
    admit_path="/v1/admit",
    result_template="/v1/crawl/{request_id}",
    trace_template="/v1/crawl/{request_id}/trace",
)


def _fetch(client: httpx.Client, base_url: str, path: str, label: str) -> dict[str, JsonValue]:
    """GET one discovery document, refusing a non-200 or a non-object body by name."""
    with client.stream("GET", f"{base_url}{path}") as response:
        if response.status_code == 404:
            raise DiscoveryMissing(f"GET {label} answered 404, not 200")
        if response.status_code != 200:
            raise ContractMismatch(
                f"GET {label} answered {response.status_code}, not 200; {_needs_service()}"
            )
        try:
            body = read_body(response, label=f"GET {label}")
        except BodyTooLarge as exc:
            raise ContractMismatch(str(exc)) from exc
    try:
        payload = parse_json(body.decode("utf-8"), expected=object, max_depth=DISCOVERY_MAX_DEPTH)
    except (UnicodeDecodeError, ParseRefused) as exc:
        raise ContractMismatch(f"GET {label} did not answer JSON ({exc})") from None
    if not isinstance(payload, dict):
        raise ContractMismatch(f"GET {label} answered {type(payload).__name__}, not a JSON object")
    return payload


def _links(well_known: dict[str, JsonValue]) -> dict[str, str]:
    """The advertised links, each required key pinned to a dialable rooted path."""
    links = well_known.get("links")
    if not isinstance(links, dict):
        raise ContractMismatch(f"{WELL_KNOWN_LINK} does not advertise a links map; {_needs_service()}")
    derived: dict[str, str] = {}
    for key in _REQUIRED_LINKS:
        value = links.get(key)
        if not isinstance(value, str) or not value.startswith("/"):
            raise ContractMismatch(f"{WELL_KNOWN_LINK} does not advertise a rooted '{key}' link")
        derived[key] = _dialable_path(value, what=f"advertised '{key}' link")
    return derived


def _crawl_path(well_known: dict[str, JsonValue]) -> str:
    """The advertised /v<digits>/crawl door, with an optional trailing slash."""
    advertised = well_known.get("recommended_endpoints")
    if not isinstance(advertised, list):
        raise ContractMismatch(f"{WELL_KNOWN_LINK} does not advertise recommended_endpoints")
    for entry in advertised:
        if not isinstance(entry, str):
            continue
        method, _, path = entry.partition(" ")
        if method != "POST" or path.rstrip("/").rsplit("/", 1)[-1] != _CRAWL_OPERATION:
            continue
        candidate = _dialable_path(path, what="advertised crawl path")
        if _is_admitted_crawl_route(candidate):
            return candidate
    raise ContractMismatch(
        f"{WELL_KNOWN_LINK} advertises no POST {_CRAWL_OPERATION} endpoint; advertised: {advertised!r}"
    )


def _is_admitted_crawl_route(path: str) -> bool:
    """True only for /v<digits>/crawl with at most one trailing slash."""
    segments = path[1:].split("/")
    if segments and segments[-1] == "":
        segments.pop()
    if len(segments) != 2:
        return False
    version, operation = segments
    return version.startswith("v") and version[1:].isdigit() and operation == _CRAWL_OPERATION


def _dialable_path(path: str, *, what: str) -> str:
    """Refuse a dialed path that is not rooted, printable, and whitespace-free."""
    if not path.startswith("/"):
        raise ContractMismatch(f"{what} is not a rooted path: {path!r}")
    if any(character.isspace() for character in path):
        raise ContractMismatch(f"{what} carries whitespace: {path!r}")
    if urlparse(path).netloc:
        raise ContractMismatch(f"{what} carries a network location: {path!r}")
    if not path.isprintable():
        raise ContractMismatch(f"{what} carries non-printable characters: {path!r}")
    return path


def _identity(payload: dict[str, JsonValue], label: str) -> tuple[object, object]:
    """The service name and version a discovery document declares."""
    if "service" not in payload or "version" not in payload:
        raise ContractMismatch(f"GET {label} does not name its service and version")
    return payload["service"], payload["version"]


def _check_identity(
    well_known: dict[str, JsonValue], capabilities: dict[str, JsonValue], caps_path: str
) -> None:
    """Refuse a service whose two discovery documents name different builds."""
    discovery_identity = _identity(well_known, WELL_KNOWN_LINK)
    capability_identity = _identity(capabilities, caps_path)
    if discovery_identity != capability_identity:
        raise ContractMismatch(
            "service identity skew: "
            f"{WELL_KNOWN_LINK} says {discovery_identity!r}, {caps_path} says {capability_identity!r}"
        )


def _check_extractions(capabilities: dict[str, JsonValue], caps_path: str) -> None:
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
    """A retrieval link carries exactly one plain ``{request_id}`` field, and formats dialable."""
    template = links[key]
    try:
        fields = [(field, spec, conversion) for _text, field, spec, conversion in Formatter().parse(template)]
    except ValueError as exc:
        raise ContractMismatch(
            f"{WELL_KNOWN_LINK} advertises a '{key}' link that cannot be formatted: {template!r} ({exc})"
        ) from exc
    named = [field for field in fields if field[0] is not None]
    if len(named) != 1 or any(name != "request_id" or spec or conversion for name, spec, conversion in named):
        raise ContractMismatch(
            f"{WELL_KNOWN_LINK} advertises a '{key}' link that cannot be formatted as one "
            f"{{request_id}} field: {template!r}"
        )
    _dialable_path(template.format(request_id="probe"), what=f"advertised '{key}' link")
    return template


def _needs_service() -> str:
    """One line naming the contract this CLI reads and the oldest build that has it."""
    return (
        "this CLI needs a service advertising the crawler-service discovery contract "
        f"(crawlutron >= {MIN_SUPPORTED_SERVICE_VERSION})"
    )


def prove_contract(client: httpx.Client, base_url: str) -> ServiceContract:
    """Fetch and validate both discovery documents, deriving every dialed route.

    A 404 for the well-known door means the service predates the contract: the
    documented default routes are used, with a loud warning on stderr.
    """
    try:
        well_known = _fetch(client, base_url, WELL_KNOWN_LINK, WELL_KNOWN_LINK)
    except DiscoveryMissing:
        sys.stderr.write(
            f"warning: {WELL_KNOWN_LINK} is absent (service older than "
            f"{MIN_SUPPORTED_SERVICE_VERSION}); using the documented default routes\n"
        )
        return DEFAULT_CONTRACT
    links = _links(well_known)
    caps_path = links["capabilities"]
    capabilities = _fetch(client, base_url, caps_path, caps_path)
    _check_identity(well_known, capabilities, caps_path)
    _check_extractions(capabilities, caps_path)
    return ServiceContract(
        crawl_path=_crawl_path(well_known),
        admit_path=links["admit"],
        result_template=_template(links, "result_retrieval"),
        trace_template=_template(links, "trace"),
    )
