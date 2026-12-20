"""The counted residual of test-code clones: a ledger that can only fall.

An entry stops reproducing when its clone is deduplicated, and the gate refuses a stale
entry, so the count -- and the debt -- only goes down.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from scripts.walk_primitives import read_file_text

RATCHET_PATH = Path(__file__).with_name("_jscpd_ratchet.json")

#: Ceiling: 974 #2302, 938 #2322, 925 roster, 924/#2218+#2321, 921/#2326, 920/#2005, 917/#2139, 915/#2313,
#: 906/#2366, 905/#735, 904/#2382, 344/#2346, 343/#2404, 342/#2456, 341/#2449, 340/#2410, 338/#2395.
RATCHET_CEILING = 338


def _digest(fragment: str) -> str:
    return hashlib.sha256(fragment.encode("utf-8")).hexdigest()[:16]


def clone_key(first_path: str, second_path: str, fragment: str) -> str:
    """One clone's identity: its two repository-relative paths and its fragment digest.

    Paths are sorted so the pair has one spelling; the digest keeps two distinct clones
    between the same files apart, and survives a rewrite that changes the clone's content.
    """
    first, second = sorted((first_path, second_path))
    return f"{first} | {second} | {_digest(fragment)}"


def load_ledger(path: Path | None = None) -> dict[str, int]:
    """Read ``{"count": N, "clones": {...}}``, refusing a count its rows contradict.

    The total is hand-edited and read by a reviewer, so a stale one is a refusal rather
    than a silent override of the rows.
    """
    ledger_path = path or RATCHET_PATH
    document = json.loads(read_file_text(ledger_path))
    if not isinstance(document, dict):
        raise ValueError(f"{ledger_path.name} must be an object")
    extra = set(document) - {"count", "clones"}
    if extra:
        raise ValueError(f"{ledger_path.name} contains unknown keys: {sorted(extra)}")
    clones = document.get("clones")
    if not isinstance(clones, dict) or not all(
        isinstance(key, str) and isinstance(multiplicity, int) and multiplicity > 0
        for key, multiplicity in clones.items()
    ):
        raise ValueError(f"{ledger_path.name} clones must map a key to a positive multiplicity")
    declared = document.get("count")
    if not isinstance(declared, int) or declared != sum(clones.values()):
        raise ValueError(
            f"{ledger_path.name} declares count={declared!r} but its rows sum to "
            f"{sum(clones.values())}; the ledger's total and its entries must agree"
        )
    return dict(clones)
