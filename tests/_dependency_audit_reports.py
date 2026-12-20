"""The pip-audit report shape the dependency-audit suites share."""

from __future__ import annotations

import json


def pip_audit_report(entries: dict[str, list[dict[str, object]]]) -> str:
    """pip-audit's report shape for ``{name: advisories}``."""
    return json.dumps(
        {
            "dependencies": [
                {"name": name, "version": "1.0.0", "vulns": advisories}
                for name, advisories in entries.items()
            ]
        }
    )
