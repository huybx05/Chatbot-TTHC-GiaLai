"""Load and compile the declarative guardrail policy.

Patterns and limits live in ``policy.yml``. Code only interprets the rules, so
new policy changes do not require editing Python guardrail logic.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class Rule:
    name: str
    pattern: re.Pattern[str]
    action: str = "refuse"
    flag: str = ""
    replacement: str = ""
    response: str = "default_refusal"
    intent: str = ""


@dataclass(frozen=True)
class GuardPolicy:
    question_max_chars: int
    history_max_chars: int
    pii_rules: tuple[Rule, ...]
    injection_rules: tuple[Rule, ...]
    safety_rules: tuple[Rule, ...]
    responses: dict[str, str]


DEFAULT_POLICY_PATH = Path(__file__).with_name("policy.yml")


def _rules(items: Any, *, kind: str) -> tuple[Rule, ...]:
    result: list[Rule] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        pattern = str(item.get("pattern") or "").strip()
        if not pattern:
            continue
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"Guardrail policy has invalid {kind} regex: {exc}") from exc
        result.append(
            Rule(
                name=str(item.get("name") or item.get("id") or "").strip(),
                pattern=compiled,
                action=str(item.get("action") or "refuse").strip().lower(),
                flag=str(
                    item.get("flag")
                    or ("" if kind == "pii" else item.get("name") or item.get("id") or "")
                ).strip(),
                replacement=str(item.get("replacement") or "[REDACTED]"),
                response=str(item.get("response") or "default_refusal").strip(),
                intent=str(item.get("intent") or "").strip(),
            )
        )
    return tuple(result)


@lru_cache(maxsize=4)
def load_policy(path: str | None = None) -> GuardPolicy:
    policy_path = Path(
        path or os.getenv("GUARDRAILS_POLICY_PATH") or DEFAULT_POLICY_PATH
    )
    try:
        raw = yaml.safe_load(policy_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RuntimeError(f"Guardrail policy not found: {policy_path}") from exc
    if not isinstance(raw, dict):
        raise RuntimeError(f"Guardrail policy must be a mapping: {policy_path}")

    limits = raw.get("limits") or {}
    responses = {
        str(key): str(value)
        for key, value in (raw.get("responses") or {}).items()
    }
    return GuardPolicy(
        question_max_chars=int(limits.get("question_max_chars") or 1000),
        history_max_chars=int(limits.get("history_max_chars") or 16000),
        pii_rules=_rules((raw.get("pii") or {}).get("rules"), kind="pii"),
        injection_rules=_rules(
            (raw.get("injection") or {}).get("rules"), kind="injection"
        ),
        safety_rules=_rules((raw.get("safety") or {}).get("rules"), kind="safety"),
        responses=responses,
    )


def clear_policy_cache() -> None:
    load_policy.cache_clear()
