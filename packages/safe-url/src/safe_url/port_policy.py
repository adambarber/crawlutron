"""Destination-port admission: which ports an admitted URL may carry.

Address classification answers *where*; this answers *to which service*, because a
public host on 6379 is still an open relay, so the port is part of the identity.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["DEFAULT_DENIED_PORTS", "PORT_SPACE", "PortPolicy", "WEB_PORTS"]

#: The web ports every policy keeps reachable; a default-port URL strips them.
WEB_PORTS = frozenset({80, 443})

#: The default deny set: shell, mail, SMB, and the database/cache/admin ports.
DEFAULT_DENIED_PORTS = frozenset({21, 22, 23, 24, 25, 445, 1433, 3306, 5432, 6379, 9200, 11211, 27017})

#: The dialable port range: 0 addresses no service, 65535 is the ceiling.
PORT_SPACE = range(1, 65536)


def _parse_ports(raw: str) -> frozenset[int]:
    ports: set[int] = set()
    for token in (raw or "").split(","):
        piece = token.strip()
        if not piece:
            continue
        try:
            port = int(piece)
        except ValueError:
            raise ValueError("invalid_port_config") from None
        if port not in PORT_SPACE:
            raise ValueError("invalid_port_config")
        ports.add(port)
    return frozenset(ports)


@dataclass(frozen=True, slots=True)
class PortPolicy:
    """An effective port allow/deny pair; the empty allow set means no exclusivity."""

    allowed: frozenset[int] = frozenset()
    denied: frozenset[int] = frozenset()

    @classmethod
    def from_strings(cls, allowed: str = "", denied: str = "") -> PortPolicy:
        """Parse the operator's comma-separated lists; a bad entry is a loud config refusal."""
        allowed_ports = _parse_ports(allowed)
        effective_allow = (allowed_ports | WEB_PORTS) if allowed_ports else frozenset()
        return cls(allowed=effective_allow, denied=_parse_ports(denied))

    def reason(self, port: int) -> str | None:
        """The named refusal for a destination port, or None to admit it."""
        if port in self.denied:
            return "port_denied"
        if port in self.allowed:
            return None
        if port in DEFAULT_DENIED_PORTS:
            return "port_denied"
        if self.allowed and port not in self.allowed:
            return "port_not_allowed"
        return None
