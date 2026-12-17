"""The CLI's documented exit-code table, shared by every command door."""

from __future__ import annotations

__all__ = [
    "EXIT_PARTIAL",
    "EXIT_PROTOCOL",
    "EXIT_SERVER_OR_TRANSPORT",
    "EXIT_SIGINT",
    "EXIT_SUCCESS",
    "EXIT_USAGE",
]

EXIT_SUCCESS = 0
EXIT_PARTIAL = 1
EXIT_USAGE = 2
EXIT_SERVER_OR_TRANSPORT = 3
EXIT_PROTOCOL = 4
EXIT_SIGINT = 130

#: The service body cannot be echoed: stdout has no byte buffer (a text-only sink).
_EXIT_NO_BYTE_SINK = 5

#: An unexpected failure inside the CLI, kept apart from EXIT_PARTIAL (1).
_EXIT_INTERNAL = 70
