"""Trigger readers shared by the workflow rules: one spelling of a cron list (#2285)."""

from __future__ import annotations

from collections.abc import Mapping


def schedule_crons(on: Mapping[str, object]) -> list[str]:
    """Every cron a workflow's ``schedule:`` trigger declares, in file order."""
    schedule = on.get("schedule")
    if isinstance(schedule, list):
        crons: list[str] = []
        for entry in schedule:
            if isinstance(entry, dict) and isinstance(entry.get("cron"), str):
                crons.append(entry["cron"])
        return crons
    return []


def trigger_branches(on: Mapping[str, object], trigger: str) -> list[str] | None:
    """A push-like trigger's branch filter, or None when it declares no ``branches`` list."""
    value = on.get(trigger)
    if isinstance(value, dict):
        branches = value.get("branches")
        if isinstance(branches, list):
            return [str(branch) for branch in branches]
    return None
