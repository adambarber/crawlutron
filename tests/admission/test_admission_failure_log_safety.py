"""A kernel failure sink must survive a handler this project never installed.

``crawlutron-admit`` cannot call ``safe_url``, so its payload must be safe on its own: a bare
``StreamHandler`` renders no extras and must still see nothing credentialed.
"""

from __future__ import annotations

import io
import logging
import traceback

from crawlutron_admit.log_traceback import TRACEBACK_TYPE, failure_extra


class CredentialedFailure(RuntimeError):
    """An exception whose MESSAGE carries a credential URL, as a fetch failure would."""


def _emitted(record: logging.LogRecord, rendered_key: str = "") -> str:
    """What a handler writes for ``record``: a bare formatter, or one that names one extra key.

    A default formatter renders no extras, so only the naming form can see what the extra holds.
    """
    buffer = io.StringIO()
    handler = logging.StreamHandler(buffer)
    template = f"%(message)s %({rendered_key})s" if rendered_key else "%(message)s"
    handler.setFormatter(logging.Formatter(template))
    handler.emit(record)
    return buffer.getvalue()


def test_a_kernel_failure_prints_nothing_credentialed_to_a_bare_handler() -> None:
    """RED: attaching ``str(exc)`` or a formatted traceback puts ``hunter2`` on stderr.

    Control first: the formatted traceback really does carry the credential, so the absence
    below is the door's doing and not an empty fixture.
    """
    exc = CredentialedFailure("fetch failed for https://user:hunter2@host/x?token=s3cret")
    assert "hunter2" in "".join(traceback.format_exception(exc))
    record = logging.LogRecord(
        name="crawlutron_admit",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg="admission gauge failed; hard-saturated and marked stale",
        args=(),
        exc_info=None,
    )
    record.__dict__.update(failure_extra(exc))
    for line in (_emitted(record), _emitted(record, TRACEBACK_TYPE)):
        assert "admission gauge failed" in line
        assert "hunter2" not in line and "s3cret" not in line
    named = _emitted(record, TRACEBACK_TYPE)
    assert named.endswith("CredentialedFailure\n"), named


def test_the_kernel_extra_names_the_type_and_nothing_else() -> None:
    """The type is safe to carry; a message or a traceback string is not."""
    extra = failure_extra(CredentialedFailure("token=s3cret"))
    assert extra == {TRACEBACK_TYPE: "CredentialedFailure"}
