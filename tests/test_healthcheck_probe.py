"""Behavioral tests for scripts/healthcheck.py: an answer is liveness, silence is not.

Each row names the mutant it kills. The probe's whole value is that a 4xx still
proves the handler answered, while a wedged accept loop cannot false-green it.
"""

from __future__ import annotations

import socket
import threading
from collections.abc import Generator
from contextlib import contextmanager

import pytest

from scripts import healthcheck


def _answering_status(status_line: bytes) -> bytes:
    """One complete HTTP/1.1 response head carrying ``status_line``."""
    return status_line + b"\r\ncontent-length: 0\r\nconnection: close\r\n\r\n"


def _answer_once(sock: socket.socket, response: bytes) -> None:
    """Answer exactly one request on ``sock``, then release both sockets."""
    try:
        conn, _ = sock.accept()
    except OSError:
        return
    with conn:
        conn.recv(65536)
        conn.sendall(response)


@contextmanager
def _answering(raw: bytes) -> Generator[int, None, None]:
    """A loopback server answering one request with exactly ``raw`` bytes."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    port = sock.getsockname()[1]
    thread = threading.Thread(target=_answer_once, args=(sock, raw), daemon=True)
    thread.start()
    try:
        yield port
    finally:
        thread.join(timeout=5.0)
        sock.close()


@contextmanager
def _mute() -> Generator[int, None, None]:
    """A loopback port that completes the handshake and never answers."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    try:
        yield sock.getsockname()[1]
    finally:
        sock.close()


def _closed_port() -> int:
    """A loopback port nothing listens on, so a dial there is refused."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _probe(port: int) -> int:
    """Run the shipped probe against one loopback port."""
    return healthcheck.main(["healthcheck.py", f"http://127.0.0.1:{port}/"])


def test_a_two_hundred_answer_is_healthy() -> None:
    """Kills mutant: invert the verdict, so a served request reports unhealthy."""
    with _answering(_answering_status(b"HTTP/1.1 200 OK")) as port:
        assert _probe(port) == 0


def test_a_four_hundred_answer_is_healthy_because_the_handler_answered() -> None:
    """Kills mutant: treat a 4xx answer as failure, so a live handler reads unhealthy."""
    with _answering(_answering_status(b"HTTP/1.1 400 Bad Request")) as port:
        assert _probe(port) == 0


def test_a_garbage_answer_is_unhealthy_with_one_line(capsys: pytest.CaptureFixture[str]) -> None:
    """Kills mutant: catch only OSError, so a non-HTTP answer surfaces as a traceback."""
    with _answering(b"garbage\r\n\r\n") as port:
        assert _probe(port) == 1
    assert len(capsys.readouterr().err.strip().splitlines()) == 1, "a bad status is one line, not a trace"


def test_a_refused_connection_is_unhealthy(capsys: pytest.CaptureFixture[str]) -> None:
    """Kills mutant: treat every OSError as an answer, so a dead port reads healthy."""
    assert _probe(_closed_port()) == 1
    assert len(capsys.readouterr().err.strip().splitlines()) == 1, "the refusal must say one line"


def test_a_silent_peer_is_unhealthy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills mutant: a timeout counts as an answer, so a wedged accept loop reads healthy."""
    monkeypatch.setattr(healthcheck, "_TIMEOUT_SECONDS", 0.2)
    with _mute() as port:
        assert _probe(port) == 1


def test_a_missing_argument_is_unhealthy(capsys: pytest.CaptureFixture[str]) -> None:
    """Kills mutant: ignore argv, so a misconfigured probe reads healthy."""
    assert healthcheck.main(["healthcheck.py"]) == 1
    assert "usage" in capsys.readouterr().err


def test_a_non_http_url_is_unhealthy(capsys: pytest.CaptureFixture[str]) -> None:
    """Kills mutant: dial any scheme as http, so a typo in the probe URL reads healthy."""
    assert healthcheck.main(["healthcheck.py", "ftp://example.com/"]) == 1
    assert capsys.readouterr().err.strip(), "an unusable URL must say why"
