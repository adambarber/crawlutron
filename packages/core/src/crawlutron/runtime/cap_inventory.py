"""Every hardcoded cap in production source, with the decision that justifies it.

A cap is a promise about the machine or the caller; the row says whether it is
derived from resources, an operator knob with documented bounds, or a safety bound.
"""

from __future__ import annotations

from typing import Final

from crawlutron.runtime.cap_inventory_limits_rows import PROMOTED_SAFETY_CAPS
from crawlutron.runtime.cap_inventory_model import CapRow
from crawlutron.runtime.cap_inventory_resource_rows import RESOURCE_CAPS
from crawlutron.runtime.cap_inventory_safety_rows import SAFETY_CAPS
from crawlutron.runtime.cap_inventory_safety_rows_extraction import EXTRACTION_SAFETY_CAPS

__all__ = ["CAPS", "LITERAL_CAP_RATCHET"]

CAPS: Final[tuple[CapRow, ...]] = (
    *SAFETY_CAPS,
    *EXTRACTION_SAFETY_CAPS,
    *PROMOTED_SAFETY_CAPS,
    *RESOURCE_CAPS,
)

#: Measured literal-cap count; deriving a cap lowers it. #782 added nine
#: extraction-contract safety caps; #2408 added one feed fan-out safety cap.
LITERAL_CAP_RATCHET: Final[int] = 106
