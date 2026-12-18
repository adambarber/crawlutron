"""Forms and frames collection: required, textarea, select options, frameset, sandbox.

srcdoc recursion is delegated to the traversal core, which calls back in here.
"""

from __future__ import annotations

from crawlutron_extract.html_dom import is_secret_control
from crawlutron_extract.limits import ExtractLimits, cap_attr
from safe_url.url_redaction import mask_urls_for_display

__all__ = ["FormFrameCollector"]


class FormFrameCollector:
    """Collects forms and frames during one parse pass.

    srcdoc inline documents are parsed by the traversal core, which calls
    back into this collector for any nested frames/forms found inside.
    """

    def __init__(self, limits: ExtractLimits) -> None:
        self._limits = limits
        self._forms: list[dict] = []
        self._frames: list[dict] = []
        self._forms_capped = False
        self._fields_capped = False
        self._frames_capped = False
        self._in_select = False
        self._select_name = ""
        self._select_secret = False
        self._value_withheld = False
        self._textarea_field: dict | None = None
        self._option_field: dict | None = None
        self._option_has_value_attr = False

    @property
    def forms_capped(self) -> bool:
        """True when a form arrived at a full max_forms ceiling."""
        return self._forms_capped

    @property
    def fields_capped(self) -> bool:
        """True when a field arrived at a full max_fields_per_record ceiling."""
        return self._fields_capped

    @property
    def frames_capped(self) -> bool:
        """True when a frame arrived at a full max_frames ceiling."""
        return self._frames_capped

    @property
    def frames_full(self) -> bool:
        """True when the frame list already holds ``max_frames`` entries."""
        return len(self._frames) >= self._limits.max_frames

    @property
    def value_withheld(self) -> bool:
        """True when a value was withheld, by the control's name or by its declared type."""
        return self._value_withheld

    def _ensure_form(self) -> bool:
        """Start the implicit form that controls outside a <form> land in."""
        if not self._forms:
            return self.add_form({"action": "", "method": "GET", "fields": []})
        return True

    def suppresses_text(self, tag: str, attrs: dict[str, str]) -> bool:
        """True when the element's body IS the value, so no text/markdown sink may take it.

        A secret select's own text and its option text are values, withheld like a
        secret textarea's body (#1951).
        """
        if tag == "textarea":
            return is_secret_control(attrs)
        if tag == "select":
            return is_secret_control(attrs)
        return tag == "option" and self._in_select and (self._select_secret or is_secret_control(attrs))

    def handle_starttag(self, tag: str, attrs: dict[str, str]) -> None:
        if tag == "form":
            self._handle_form_start(attrs)
        elif tag == "select":
            self._in_select = True
            self._select_name = cap_attr(attrs.get("name", ""), self._limits)
            self._select_secret = is_secret_control(attrs)
        elif tag == "option" and self._in_select:
            self._handle_option(attrs)
        elif tag in ("input", "button", "textarea"):
            self._handle_form_field(tag, attrs)
        elif tag in ("iframe", "frame"):
            self.handle_frame_start(attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag == "textarea":
            self._textarea_field = None
        elif tag in ("option", "select"):
            self._option_field = None
        if tag == "select":
            self._in_select = False
            self._select_name = ""
            self._select_secret = False

    def handle_data(self, data: str) -> None:
        self._accumulate_option_text(data)
        if self._textarea_field is not None:
            collected = self._textarea_field["value"] + data
            self._textarea_field["value"] = cap_attr(collected, self._limits)

    def _accumulate_option_text(self, data: str) -> None:
        """A value-less option's text IS its submitted value, so the text is the value."""
        if self._option_field is None or self._option_has_value_attr:
            return
        collected = self._option_field["value"] + data
        self._option_field["value"] = cap_attr(collected, self._limits)

    def _handle_option(self, attrs: dict[str, str]) -> None:
        option_type = attrs.get("type", "")
        self._option_field = None
        self._option_has_value_attr = False
        field: dict = {
            "type": cap_attr(option_type or "option", self._limits),
            "name": self._select_name,
            "selected": "true" if attrs.get("selected") is not None else "false",
        }
        if self._select_secret or is_secret_control(attrs):
            self._value_withheld = True
        else:
            field["value"] = cap_attr(attrs.get("value", ""), self._limits)
            self._option_field = field
            self._option_has_value_attr = "value" in attrs
        self.add_field(field)

    def _handle_form_start(self, attrs: dict[str, str]) -> None:
        # Caller-visible field: the display door, which keeps controls a log line never may.
        action = mask_urls_for_display(attrs.get("action", ""))
        self.add_form(
            {
                "action": cap_attr(action, self._limits),
                "method": cap_attr(attrs.get("method", "GET").upper(), self._limits),
                "fields": [],
            }
        )

    def _handle_form_field(self, tag: str, attrs: dict[str, str]) -> None:
        field: dict = {
            "type": cap_attr(attrs.get("type", ""), self._limits),
            "name": cap_attr(attrs.get("name", ""), self._limits),
            "required": "true" if attrs.get("required") is not None else "false",
        }
        secret = is_secret_control(attrs)
        if not secret:
            field["value"] = cap_attr(attrs.get("value", ""), self._limits)
        if not self.add_field(field):
            return
        if secret:
            self._value_withheld = True
        if tag == "textarea" and "value" in field:
            self._textarea_field = field

    def handle_frame_start(self, attrs: dict[str, str], srcdoc: str | None = None) -> bool:
        """Record one frame entry; False when the max_frames ceiling refused it.

        ``srcdoc`` arrives already redacted by the caller; ``None`` means the
        attribute was absent, so the entry gains no field.
        """
        source = mask_urls_for_display(attrs.get("src", ""), keep_fragment=True)
        frame = {
            "src": cap_attr(source, self._limits),
            "name": cap_attr(attrs.get("name", ""), self._limits),
            "sandbox": cap_attr(attrs.get("sandbox", ""), self._limits),
        }
        if srcdoc is not None:
            frame["srcdoc"] = cap_attr(srcdoc, self._limits)
        return self.add_frame(frame)

    def result(self) -> tuple[list[dict], list[dict]]:
        """The collected forms and frames; the capped properties report refusals."""
        return self._forms, self._frames

    def add_form(self, form: dict) -> bool:
        """Admit one form through the max_forms ceiling; False when full.

        The main parse, a collector start tag, and the implicit form for controls
        outside one all enter here, so the ceiling holds once.
        """
        if len(self._forms) >= self._limits.max_forms:
            self._forms_capped = True
            return False
        self._forms.append(form)
        return True

    def add_forms(self, forms: list[dict]) -> None:
        """Admit nested forms through the same ceiling, stopping at the first refusal."""
        for form in forms:
            if not self.add_form(form):
                return

    def add_field(self, field: dict) -> bool:
        """Admit one field through the host form's max_fields_per_record ceiling.

        Every field path -- input, button, textarea and select option -- enters
        here, so one form cannot overflow by routing around the ceiling.
        """
        if not self._ensure_form():
            return False
        if len(self._forms[-1]["fields"]) >= self._limits.max_fields_per_record:
            self._fields_capped = True
            return False
        self._forms[-1]["fields"].append(field)
        return True

    def add_frame(self, frame: dict) -> bool:
        """Admit one frame through the max_frames ceiling; False when full.

        Every path that adds a frame -- the main parse, a collector start tag,
        and srcdoc's nested frames -- enters here, so the ceiling holds once.
        """
        if len(self._frames) >= self._limits.max_frames:
            self._frames_capped = True
            return False
        self._frames.append(frame)
        return True

    def add_frames(self, frames: list[dict]) -> None:
        """Admit nested frames through the same ceiling, stopping at the first refusal."""
        for frame in frames:
            if not self.add_frame(frame):
                return
