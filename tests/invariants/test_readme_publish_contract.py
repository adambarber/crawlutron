"""Publish gate: every fenced docker -p/--publish binds a loopback host.

Case-insensitive matching; joined short forms parsed as one token.
"""

from __future__ import annotations

from tests.invariants._readme_documents import _Command, _commands, readme_texts

#: Publish flags taking one host-or-port spec.
_PUBLISH_SPEC_FLAGS = frozenset({"-p", "--publish"})

#: Publish-all flags; they bind every interface by definition.
_PUBLISH_ALL_FLAGS = frozenset({"-P", "--publish-all"})

#: The only host sides a publish spec may bind.
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})


def _program(tokens: list[str]) -> str:
    """The program token, past any leading ``NAME=value`` assignments."""
    position = 0
    while position < len(tokens):
        token = tokens[position]
        if "=" not in token:
            return token
        name = token.partition("=")[0]
        if not name.isidentifier():
            return token
        position += 1
    return ""


def _publish_flag_kind(token: str) -> str | None:
    """``spec`` when the token needs a publish value, ``all`` for publish-all."""
    lowered = token.lower()
    if lowered == "--publish":
        return "spec"
    if lowered == "-p":
        return "all" if token == "-P" else "spec"
    if lowered == "--publish-all":
        return "all"
    if lowered.startswith("-p="):
        return "spec"
    if lowered.startswith("--publish="):
        return "spec"
    if token[:2] == "-p" and token[1] == "p" and len(token) > 2:
        return "spec"
    return None


def _embedded_spec(token: str) -> str | None:
    """The publish spec embedded in ``-p=<spec>`` or ``--publish=<spec>``."""
    lowered = token.lower()
    if lowered.startswith("-p=") and token[1] == "p":
        return token.split("=", 1)[1]
    if lowered.startswith("--publish="):
        return token.split("=", 1)[1]
    return None


def _spec_offense(spec: str) -> str | None:
    """One publish spec's offense, or None when its host side is loopback."""
    parts = spec.split(":")
    host_field = parts[0] if len(parts) >= 2 else ""
    if host_field in _LOOPBACK_HOSTS:
        return None
    container_port = parts[-1] if parts else ""
    if host_field == "0.0.0.0":
        return "publishes on 0.0.0.0; use 127.0.0.1 or localhost"
    return f"publishes port {container_port} on all interfaces; host side must be 127.0.0.1 or localhost"


def _publish_offense(command: _Command) -> str | None:
    """One docker run/create command's offense, or None when loopback-bound."""
    tokens = command.tokens
    if _program(tokens).lower() != "docker":
        return None
    args = tokens[1:]
    if not any(arg.lower() in ("run", "create") for arg in args):
        return None
    position = 0
    while position < len(args):
        token = args[position]
        kind = _publish_flag_kind(token)
        if kind == "all":
            return "publishes all ports on all interfaces; bind 127.0.0.1 or localhost instead"
        if kind == "spec":
            spec = _embedded_spec(token)
            if spec is None:
                if position + 1 >= len(args):
                    return None
                spec = args[position + 1]
                position += 2
            else:
                position += 1
            offense = _spec_offense(spec)
            if offense is not None:
                return offense
            continue
        position += 1
    return None


def _publish_offenders(documents: dict[str, str]) -> list[str]:
    """Every document:line whose fenced docker publish is not loopback-bound."""
    offenders: list[str] = []
    for document in sorted(documents):
        for command in _commands(document, documents[document]):
            offense = _publish_offense(command)
            if offense is not None:
                offenders.append(f"{document}:{command.line}: {offense}")
    return offenders


def test_every_docker_publish_is_loopback_bound() -> None:
    # main gate: every fenced docker -p/--publish in README-docs binds loopback host
    assert not (failures := _publish_offenders(readme_texts())), "; ".join(failures)


def test_publish_gate_bites_stale_all_interfaces_port() -> None:
    """M-ALL-IFACES-ACCEPT: `-p 8765:8765` host side `8765`, no loopback prefix.
    M-PORT-NUMBER-ONLY: keys only on container port == SERVICE_PORT, ignores host.
    """
    documents = {"fake/README.md": "```sh\ndocker run -d -p 8765:8765 img\n```\n"}
    expected = [
        "fake/README.md:2: publishes port 8765 on all interfaces; host side must be 127.0.0.1 or localhost"
    ]
    assert _publish_offenders(documents) == expected


def test_publish_gate_bites_zero_dot_zero_quickstart() -> None:
    """M-ZERO-DOT-ZERO-ACCEPT: explicit 0.0.0.0 host is an all-interface quickstart.
    M-PORT-NUMBER-ONLY: keys only on container port == SERVICE_PORT, ignores host.
    """
    documents = {"fake/README.md": "```sh\ndocker run -d -p 0.0.0.0:8765:8765 img\n```\n"}
    expected = ["fake/README.md:2: publishes on 0.0.0.0; use 127.0.0.1 or localhost"]
    assert _publish_offenders(documents) == expected


def test_publish_gate_quiet_on_loopback_ip() -> None:
    """`127.0.0.1` is a loopback host and stays quiet."""
    documents = {"fake/README.md": "```sh\ndocker run -d -p 127.0.0.1:8765:8765 img\n```\n"}
    assert _publish_offenders(documents) == []


def test_publish_gate_quiet_on_loopback_name() -> None:
    """M-LOCALHOST-MISSED: gate only recognizes 127.0.0.1, not localhost."""
    documents = {"fake/README.md": "```sh\ndocker run -d -p localhost:8765:8765 img\n```\n"}
    assert _publish_offenders(documents) == []


def test_publish_gate_bites_publish_all() -> None:
    """`-P` publishes every interface with no loopback host to deny it."""
    documents = {"fake/README.md": "```sh\ndocker run -d -P img\n```\n"}
    assert any("all interfaces" in f for f in _publish_offenders(documents))


def test_publish_gate_bites_uppercase_docker_run() -> None:
    """M-UPPERCASE-BYPASS: `DOCKER RUN -p 8765:8765` must not bypass case matching."""
    documents = {"fake/README.md": "```sh\nDOCKER RUN -d -p 8765:8765 img\n```\n"}
    expected = [
        "fake/README.md:2: publishes port 8765 on all interfaces; host side must be 127.0.0.1 or localhost"
    ]
    assert _publish_offenders(documents) == expected


def test_publish_gate_bites_publish_all_forms() -> None:
    """M-UPPERCASE-BYPASS: `--PUBLISH-ALL` and joined `-p8765:8765` must not bypass."""
    documents = {
        "fake/README.md": (
            "```sh\ndocker run -d --PUBLISH-ALL img\n```\n```sh\ndocker run -d -p8765:8765 img\n```\n"
        )
    }
    offenses = _publish_offenders(documents)
    assert len(offenses) == 2
    assert all("all interfaces" in offense for offense in offenses)


def test_publish_gate_bites_publish_equals() -> None:
    """M-PUBLISH-EQUALS: `--publish=<spec>` long-form equals must not bypass."""
    documents = {
        "fake/README.md": (
            "```sh\ndocker run -d --publish=8765:8765 img\n```\n"
            "```sh\ndocker run -d --PUBLISH=8765:8765 img\n```\n"
        )
    }
    offenses = _publish_offenders(documents)
    assert len(offenses) == 2
    assert all("all interfaces" in offense for offense in offenses)
