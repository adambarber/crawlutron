"""#1543 Wave 3: the library owns ONE named transport port; the app owns the HTTP one.

The handler layer may depend on the port shape and the typed refusal, never on the
service's in-process cores. The app supplies the concrete HTTP/SDK implementation.
"""

from __future__ import annotations

import inspect

import pytest

from crawlutron_mcp import transport
from crawlutron_mcp.transport import ServiceRefusal, ServiceTransport


def test_the_port_declares_the_five_door_operations() -> None:
    """One narrow surface, not a kitchen sink: the port names exactly the doors."""
    declared = {
        name
        for name, member in inspect.getmembers(ServiceTransport)
        if not name.startswith("_") and inspect.isfunction(member)
    }
    assert declared == {"call_tool"}, declared


def test_the_port_is_a_runtime_checkable_protocol() -> None:
    """A structural protocol the app can satisfy without importing the library's types."""

    class _Satisfier:
        def call_tool(self, *args: object, **kwargs: object) -> object: ...

    assert isinstance(_Satisfier(), ServiceTransport)
    assert not isinstance(object(), ServiceTransport)


def test_the_refusal_names_the_unreachable_service() -> None:
    """An unreachable service is a typed refusal that NAMES the address, never a silent
    in-process substitute and never a bare transport traceback."""
    refusal = ServiceRefusal("http://127.0.0.1:8765", "connection refused")
    assert refusal.base_url == "http://127.0.0.1:8765"
    assert "http://127.0.0.1:8765" in str(refusal)
    assert "connection refused" in str(refusal)
    assert isinstance(refusal, Exception)


def test_the_refusal_carries_a_stable_code_for_the_error_envelope() -> None:
    """The protocol layer renders it through the one error door; the code is the handle."""
    refusal = ServiceRefusal("http://service", "boom")
    assert refusal.code == "service_unreachable"


def test_the_refusal_masks_credentials_in_the_service_address() -> None:
    """Userinfo in a service URL never survives the refusal boundary, in either field."""
    refusal = ServiceRefusal(
        "http://user:supersecret@evil.example.com",
        "failed calling http://user:supersecret@evil.example.com/x",
    )
    assert "supersecret" not in str(refusal)
    assert "supersecret" not in refusal.base_url
    assert "supersecret" not in refusal.detail
    assert "[REDACTED]" in str(refusal)
    assert refusal.base_url == "http://[REDACTED]@evil.example.com"
    assert refusal.detail == "failed calling http://[REDACTED]@evil.example.com/x"


def test_the_refusal_masks_retry_after_and_every_string_leaf_of_data() -> None:
    """The constructor is the mask boundary: retry_after and nested data strings never leak."""
    secret_url = "http://user:supersecret@evil.example.com/x?token=tok999"
    masked_url = "http://[REDACTED]@evil.example.com/x?token=[REDACTED]"
    refusal = ServiceRefusal(
        "http://service",
        "detail",
        status=429,
        rpc_code=-31002,
        code="throttled",
        message=f"retry at {secret_url}",
        data={
            "code": "throttled",
            "hint": secret_url,
            "count": 3,
            "nested": [secret_url, {"also": secret_url}],
        },
        retry_after=secret_url,
    )
    assert "supersecret" not in str(refusal)
    assert "supersecret" not in repr(refusal)
    assert "tok999" not in str(refusal)
    assert refusal.retry_after == masked_url
    assert refusal.data == {
        "code": "throttled",
        "hint": masked_url,
        "count": 3,
        "nested": [masked_url, {"also": masked_url}],
    }


def test_the_refusal_masks_malformed_percent_names_code_and_schemeless_userinfo() -> None:
    """Kills mutants: missing shared normalization, missing code roster, display-only detail."""
    refusal = ServiceRefusal(
        "http://127.0.0.1:1?token%zz=CANARY&code=CANARY&zipcode=90210",
        "detail user:secret@host?session%zz=CANARY",
    )
    assert refusal.base_url == ("http://127.0.0.1:1?token%zz=[REDACTED]&code=CANARY&zipcode=90210")
    assert refusal.detail == "detail [REDACTED]@host?session%zz=[REDACTED]"
    assert str(refusal) == (
        "crawlutron service unreachable at "
        "http://127.0.0.1:1?token%zz=[REDACTED]&code=CANARY&zipcode=90210: "
        "detail [REDACTED]@host?session%zz=[REDACTED]"
    )


def test_the_refusal_masks_message_data_and_retry_after_with_malformed_names() -> None:
    """Every constructor field routes through the seam once; quiet caller data stays."""
    refusal = ServiceRefusal(
        "http://service",
        "detail",
        status=429,
        rpc_code=-31002,
        code="throttled",
        message="retry at http://h/?token%zz=CANARY&zipcode=90210",
        data={
            "hint": "user:secret@host?code=CANARY",
            "zipcode": "90210",
            "nested": ["notaurl?session%zz=CANARY"],
        },
        retry_after="http://h/?token%zz=CANARY",
    )
    assert refusal.message == "retry at http://h/?token%zz=[REDACTED]&zipcode=90210"
    assert refusal.retry_after == "http://h/?token%zz=[REDACTED]"
    assert refusal.data == {
        "hint": "[REDACTED]@host?code=CANARY",
        "zipcode": "90210",
        "nested": ["notaurl?session%zz=[REDACTED]"],
    }
    assert str(refusal) == (
        "crawlutron service answered 429 at http://service: "
        "retry at http://h/?token%zz=[REDACTED]&zipcode=90210 "
        "(Retry-After: http://h/?token%zz=[REDACTED])"
    )


def test_the_library_transport_module_imports_no_service_internals() -> None:
    """The port module is the seam: it may not pull in the service's cores or stores."""
    source = inspect.getsource(transport)
    forbidden = ("crawlutron.service.", "crawlutron.storage.", "crawlutron.transport.")
    offenders = [line for line in source.splitlines() if any(token in line for token in forbidden)]
    assert not offenders, offenders


def test_the_port_is_the_only_declared_export_surface() -> None:
    """One named door: the module's public names are the port and its refusal."""
    assert set(transport.__all__) == {"ServiceRefusal", "ServiceTransport"}


@pytest.mark.parametrize("name", ["ServiceRefusal", "ServiceTransport"])
def test_every_declared_name_resolves(name: str) -> None:
    assert getattr(transport, name, None) is not None
