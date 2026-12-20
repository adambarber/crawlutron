"""Typed PEP 508 requirement parsing facade for the release render pins."""

from __future__ import annotations

from utils.requirement_model import Requirement as Requirement
from utils.requirement_model import RequirementOperator as RequirementOperator


def normalize_name(name: str) -> str:
    """PEP 503 spelling: lowercase, every ``-_.`` run collapsed to one hyphen."""
    out: list[str] = []
    index = 0
    separators = "-_."
    while index < len(name):
        char = name[index]
        if char in separators:
            out.append("-")
            while index < len(name) and name[index] in separators:
                index += 1
            continue
        out.append(char.lower())
        index += 1
    return "".join(out)


def requirement_name_start(text: str) -> tuple[str, int]:
    """The canonical leading distribution name and the index that ends it."""
    index = 0
    while index < len(text) and text[index] in " \t":
        index += 1
    start = index
    while index < len(text) and (text[index].isascii() and (text[index].isalnum() or text[index] in "._-")):
        index += 1
    return normalize_name(text[start:index]), index


def parse_requirement(text: str) -> Requirement | None:
    """Parse a ``name[extras] >=/== version[; marker]`` requirement, or None."""
    name, index = requirement_name_start(text)
    if not name:
        return None
    if index < len(text) and text[index] == "[":
        closing = text.find("]", index + 1)
        if closing < 0:
            return None
        index = closing + 1
    while index < len(text) and text[index] in " \t":
        index += 1
    if text.startswith(">=", index):
        operator = RequirementOperator.GE
        index += 2
    elif text.startswith("==", index):
        operator = RequirementOperator.EQ
        index += 2
    else:
        return None
    while index < len(text) and text[index] in " \t":
        index += 1
    start = index
    version_chars = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.!+*-"
    while index < len(text) and text[index] in version_chars:
        index += 1
    if index == start:
        return None
    version = text[start:index]
    version_end = index
    while index < len(text) and text[index] in " \t":
        index += 1
    if index < len(text) and text[index] != ";":
        return None
    return Requirement(name, operator, version, start, version_end)
