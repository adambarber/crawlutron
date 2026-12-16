"""A pdfminer page interpreter that consults the document deadline per operator.

The subclass repeats the stock operator loop and raises ``DeadlineStop`` before the next
operator once the deadline passes; one operator's own decode can still overrun.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from pdfminer import settings
from pdfminer.pdfdevice import PDFDevice
from pdfminer.pdfinterp import PDFContentParser, PDFInterpreterError, PDFPageInterpreter, PDFResourceManager
from pdfminer.pdftypes import PDFStream, stream_value
from pdfminer.psexceptions import PSEOF
from pdfminer.psparser import PSKeyword, keyword_name


class DeadlineStop(Exception):
    """Raised when the deadline is spent before the next operator runs."""


class DeadlineInterpreter(PDFPageInterpreter):
    """The stock interpreter with a deadline check before every operator."""

    def __init__(
        self,
        rsrcmgr: PDFResourceManager,
        device: PDFDevice,
        deadline_spent: Callable[[], bool],
    ) -> None:
        super().__init__(rsrcmgr, device)
        self._deadline_spent = deadline_spent

    def dup(self) -> DeadlineInterpreter:
        """A copy for nested Form XObjects that keeps the same deadline seam."""
        return self.__class__(self.rsrcmgr, self.device, self._deadline_spent)

    def execute(self, streams: Sequence[object]) -> None:
        """Run the content-stream operator loop, stopping before an operator past deadline."""
        valid_streams: list[PDFStream] = []
        self.stream_ids.clear()
        for obj in streams:
            stream = stream_value(obj)
            if stream.objid is None:
                continue
            if stream.objid in self.parent_stream_ids:
                continue
            valid_streams.append(stream)
            self.stream_ids.add(stream.objid)
        try:
            parser = PDFContentParser(valid_streams)
        except PSEOF:
            return
        while True:
            if self._deadline_spent():
                raise DeadlineStop
            try:
                (_, obj) = parser.nextobject()
            except PSEOF:
                break
            if isinstance(obj, PSKeyword):
                name = keyword_name(obj)
                method = "do_{}".format(name.replace("*", "_a").replace('"', "_w").replace("'", "_q"))
                if hasattr(self, method):
                    func = getattr(self, method)
                    nargs = func.__code__.co_argcount - 1
                    if nargs:
                        args = self.pop(nargs)
                        if len(args) == nargs:
                            func(*args)
                    else:
                        func()
                elif settings.STRICT:
                    error_msg = f"Unknown operator: {name!r}"
                    raise PDFInterpreterError(error_msg)
            else:
                self.push(obj)
