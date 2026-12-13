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

__all__ = ["CAPS", "LITERAL_CAP_RATCHET"]

CAPS: Final[tuple[CapRow, ...]] = (*SAFETY_CAPS, *PROMOTED_SAFETY_CAPS, *RESOURCE_CAPS)

#: The measured literal-cap count; deriving a cap lowers it. 95 after #2223 added six
#: rows (five promoted safety caps plus MAX_HTTP_CONCURRENCY); no arc raises otherwise.
LITERAL_CAP_RATCHET: Final[int] = 95
