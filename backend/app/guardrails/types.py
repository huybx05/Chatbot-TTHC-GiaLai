"""Shared guardrail result types."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class GuardAction(StrEnum):
    ALLOW = "allow"
    FLAG = "flag"
    REDACT = "redact"
    PARTIAL_REFUSE = "partial_refuse"
    REFUSE = "refuse"
    INVALID = "invalid"


@dataclass(frozen=True)
class GuardResult:
    action: GuardAction
    question: str
    history: tuple[str, ...]
    flags: tuple[str, ...] = ()
    intents: tuple[str, ...] = ()
    reason: str = ""
    refusal: str = ""

    @property
    def blocked(self) -> bool:
        return self.action in {GuardAction.REFUSE, GuardAction.INVALID}

    @property
    def changed(self) -> bool:
        return self.action in {GuardAction.REDACT, GuardAction.REFUSE}
