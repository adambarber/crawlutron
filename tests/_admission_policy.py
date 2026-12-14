"""One admitted waiver surface shared by the contract suites.

A waiver is an exemption carrying a rule id and a reason; the policy admits it only
when it names a live target, and each rule's waiver count must equal its ceiling.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, ClassVar, Protocol, runtime_checkable

from pydantic import AfterValidator, ConfigDict


@runtime_checkable
class TargetLike(Protocol):
    """What a waiver names: any modelled object carrying a stable string key."""

    @property
    def key(self) -> str: ...


@runtime_checkable
class WaiverLike(Protocol):
    """The part of a waiver row admission reads: the rule it exempts."""

    @property
    def rule(self) -> StrEnum: ...


STRICT = ConfigDict(extra="forbid", frozen=True)


def _reason(value: str) -> str:
    if not value.strip() or len(value) > 160:
        raise ValueError("blank_reason")
    return value.strip()


Reason = Annotated[str, AfterValidator(_reason)]


class AdmissionPolicy[T: WaiverLike]:
    """An admitted waiver surface: no waiver without a live target and a pinned ceiling.

    Subclasses name their rule ids and decide what "live" means for their targets; the
    ceiling arithmetic, the storage and the refusal mapping live here once.
    """

    __slots__ = ("_ceilings", "_waivers")

    #: Every rule id the subclass's ceiling table must pin, exactly.
    RULE_IDS: ClassVar[tuple[StrEnum, ...]] = ()
    #: The refusal literals a subclass can raise; anything else reads as ceiling drift.
    REFUSALS: ClassVar[frozenset[str]] = frozenset()

    def __init__(
        self,
        waivers: tuple[T, ...],
        targets: Sequence[TargetLike],
        *,
        ceilings: Mapping[StrEnum, int],
    ) -> None:
        try:
            self._admit(waivers, targets, ceilings)
        except ValueError as error:
            raise ValueError(self.refusal_literal(str(error))) from error
        self._waivers = tuple(waivers)
        self._ceilings = MappingProxyType(dict(ceilings))

    @classmethod
    def refusal_literal(cls, reason: str) -> str:
        """A known refusal as itself; anything unrecognised reads as ceiling drift."""
        return reason if reason in cls.REFUSALS else "ceiling_drift"

    def _admit(
        self,
        waivers: tuple[T, ...],
        targets: Sequence[TargetLike],
        ceilings: Mapping[StrEnum, int],
    ) -> None:
        """Refuse an unadmitted surface: an empty tree, an unpinned rule, a stale waiver."""
        if not targets:
            raise ValueError("empty_tree")
        if set(ceilings) != set(self.RULE_IDS):
            raise ValueError("missing_ceiling")
        for waiver in waivers:
            refusal = self._stale(waiver, targets)
            if refusal is not None:
                raise ValueError(refusal)
        for rule in self.RULE_IDS:
            if sum(item.rule is rule for item in waivers) != ceilings[rule]:
                raise ValueError("ceiling_drift")

    def _stale(self, waiver: T, targets: Sequence[TargetLike]) -> str | None:
        """The refusal literal for a waiver naming nothing live, or None when admitted."""
        raise NotImplementedError

    def count(self, rule: StrEnum) -> int:
        """How many admitted waivers name ``rule``: the number its ceiling pins."""
        return sum(item.rule is rule for item in self._waivers)

    @property
    def waivers(self) -> tuple[T, ...]:
        return self._waivers

    @property
    def ceilings(self) -> Mapping[StrEnum, int]:
        return self._ceilings
