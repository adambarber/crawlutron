"""Request scopes for REST handler tests: a real Starlette Request, no stand-ins."""

from starlette.requests import Request


def request_for(path: str, method: str) -> Request:
    """A real Request scope whose path and method the record assertions can pin."""
    return Request({"type": "http", "method": method, "path": path, "headers": [], "query_string": b""})
