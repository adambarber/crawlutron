"""The helper server answers GET and HEAD through one response door.

A handler that writes its own four-call block loses the HEAD guard, and a HEAD that
reaches no ``do_HEAD`` route answers 501 instead of the GET answer minus its body.
"""

import http.client
import socket

import pytest

from tests.helpers.server import CountingHandler, _Handler, spawn_threaded_server


@pytest.fixture
def counting_server():
    server = spawn_threaded_server(CountingHandler)
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def _request(server, method: str) -> tuple[int, bytes, dict[str, str]]:
    connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
    try:
        connection.request(method, "/")
        response = connection.getresponse()
        return response.status, response.read(), dict(response.getheaders())
    finally:
        connection.close()


def _raw_head(server) -> bytes:
    """The whole response off the wire: ``http.client`` discards a HEAD body, so it cannot see one."""
    with socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=5) as sock:
        sock.sendall(b"HEAD / HTTP/1.0\r\n\r\n")
        return b"".join(iter(lambda: sock.recv(65536), b""))


def test_a_head_reaches_the_silent_handler_route(counting_server):
    """A HEAD must be answered by the GET route, counted, and carry no body."""
    status, body, headers = _request(counting_server, "HEAD")
    assert (status, body, counting_server.hits) == (200, b"", 1)
    assert int(headers["content-length"]) > 0


def test_a_get_still_writes_the_body_the_head_length_promises(counting_server):
    status, body, headers = _request(counting_server, "GET")
    assert status == 200
    assert counting_server.hits == 1
    assert len(body) == int(headers["content-length"]) > 0


@pytest.mark.parametrize("handler_cls", [CountingHandler, _Handler])
def test_both_handlers_answer_a_head_with_the_get_length_and_no_body(handler_cls):
    """One door for both writers: the page handler and the silent one agree on HEAD."""
    server = spawn_threaded_server(handler_cls)
    try:
        head_status, head_body, head_headers = _request(server, "HEAD")
        get_status, get_body, _ = _request(server, "GET")
    finally:
        server.shutdown()
        server.server_close()
    assert (head_status, get_status) == (200, 200)
    assert head_body == b""
    assert int(head_headers["content-length"]) == len(get_body) > 0


@pytest.mark.parametrize("handler_cls", [CountingHandler, _Handler])
def test_a_head_puts_no_body_on_the_wire(handler_cls):
    """The guard itself: a client discards a HEAD body, so only raw bytes can prove silence."""
    server = spawn_threaded_server(handler_cls)
    try:
        raw = _raw_head(server)
    finally:
        server.shutdown()
        server.server_close()
    head, _, body = raw.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.0 200"), head
    assert body == b"", f"a HEAD wrote {body!r} onto the wire"
