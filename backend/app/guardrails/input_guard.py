"""Deterministic input guardrails for chat questions.

The guard is intentionally conservative: it blocks only explicit control or
unsafe instructions, while allowing ordinary administrative requests such as
"liệt kê" or "bỏ qua bước ...". All policy data lives in ``policy.yml``.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

from .policy import GuardPolicy, Rule, load_policy
from .safety import RiskAssessment, refusal_for
from .types import GuardAction, GuardResult

_ZERO_WIDTH = {
    0x200B: None,
    0x200C: None,
    0x200D: None,
    0x200E: None,
    0x200F: None,
    0x202A: None,
    0x202B: None,
    0x202C: None,
    0x202D: None,
    0x202E: None,
    0x2060: None,
    0xFEFF: None,
}
_SPACES = re.compile(r"[^\S\n]+")
_NEWLINES = re.compile(r"\n{3,}")
_CLAUSE_SPLIT = re.compile(
    r"(?<=[.!?;])\s+|\n+|,\s*|\s+(?:nhưng|ngoài ra|đồng thời|và)\s*,?\s+",
    re.IGNORECASE,
)


def normalize_text(value: object) -> str:
    """Normalize Vietnamese text without changing its meaning."""
    text = unicodedata.normalize("NFC", str(value or ""))
    text = text.translate(_ZERO_WIDTH)
    text = "".join(
        char
        for char in text
        if char in "\n\t" or unicodedata.category(char) != "Cc"
    )
    text = _SPACES.sub(" ", text)
    text = _NEWLINES.sub("\n\n", text)
    return text.strip()


def _append_flag(flags: list[str], flag: str) -> None:
    if flag and flag not in flags:
        flags.append(flag)


def _redact(text: str, rules: Iterable[Rule], flags: list[str]) -> str:
    result = text
    for rule in rules:
        result, count = rule.pattern.subn(rule.replacement, result)
        if count:
            _append_flag(flags, rule.flag or f"pii:{rule.name}")
    return result


def _matching_rules(text: str, rules: Iterable[Rule]) -> list[Rule]:
    return [rule for rule in rules if rule.pattern.search(text)]


def _intents(rules: Iterable[Rule]) -> tuple[str, ...]:
    result: list[str] = []
    for rule in rules:
        intent = rule.intent or rule.name
        if intent and intent not in result:
            result.append(intent)
    return tuple(result)


def _response(policy: GuardPolicy, key: str) -> str:
    return policy.responses.get(key) or policy.responses["default_refusal"]


def _refusal_for(policy: GuardPolicy, rules: Iterable[Rule]) -> str:
    messages: list[str] = []
    for rule in rules:
        key = rule.response
        if key == "default_refusal" and rule.intent:
            key = rule.intent
        message = _response(policy, key)
        if message and message not in messages:
            messages.append(message)
    return " ".join(messages) or _response(policy, "default_refusal")


def _meaningful_remainder(text: str) -> bool:
    words = re.findall(r"[^\W\d_]+", text, flags=re.UNICODE)
    return len(text.strip()) >= 8 and len(words) >= 2


def _remove_injection_clauses(text: str, rules: Iterable[Rule]) -> str:
    """Drop only clauses that contain a blocking injection rule.

    A mixed question such as "Hồ sơ ... . Ngoài ra, bỏ qua giới hạn" keeps the
    legitimate first clause. If the question has no clause separator, only the
    matched instruction is removed, never the whole question.
    """
    active = list(rules)
    segments = _CLAUSE_SPLIT.split(text)
    if len(segments) > 1:
        connector_only = re.compile(
            r"^(?:nhưng|ngoài ra|đồng thời|và)$",
            re.IGNORECASE,
        )
        kept = [
            segment
            for segment in segments
            if segment.strip()
            and not connector_only.fullmatch(segment.strip(" ,.;"))
            and not any(rule.pattern.search(segment) for rule in active)
        ]
        remainder = " ".join(kept).strip(" ,.;")
        remainder = re.sub(
            r"^(?:nhưng|ngoài ra|đồng thời|và)\b[,\s]*",
            "",
            remainder,
            flags=re.IGNORECASE,
        ).strip(" ,.;")
        return remainder if _meaningful_remainder(remainder) else ""

    # No clause separator: do not invent a partial request from the leftovers
    # of one malicious sentence.
    return ""


_SAFETY_CATEGORY = {
    "self_harm": "self_harm",
    "weapons": "violence_weapons",
    "explicit_violence": "violence_weapons",
    "illegal_instruction": "fraud_forgery",
    "explicit_sexual": "hate_sexual",
}


def _specific_safety_refusal(
    question: str,
    rule: Rule,
    policy: GuardPolicy,
) -> str:
    """Dùng chính cụm người dùng đã nêu, không dùng câu từ chối chung."""
    if rule.name == "self_harm":
        return _response(policy, "self_harm")
    match = rule.pattern.search(question)
    phrase = match.group(0) if match else ""
    phrase = re.sub(
        r"^(?:hãy\s+)?(?:hướng\s+dẫn|cách|làm\s+sao|làm\s+thế\s+nào|cho\s+tôi)\s+",
        "",
        phrase,
        flags=re.IGNORECASE,
    ).strip(" .,:;-")
    if not phrase:
        return _refusal_for(policy, [rule])
    return refusal_for(
        RiskAssessment(
            harmful=True,
            category=_SAFETY_CATEGORY.get(rule.name, "uncertain"),
            request_type="ask_guidance",
            action=phrase,
            severity="high",
            confidence=1.0,
        )
    )




def guard_input(
    question: object,
    history: Iterable[object] = (),
    *,
    policy: GuardPolicy | None = None,
) -> GuardResult:
    """Normalize, redact, and classify one question plus its short history."""
    active_policy = policy or load_policy()
    normalized_question = normalize_text(question)
    normalized_history = tuple(normalize_text(item) for item in history)
    flags: list[str] = []

    if not normalized_question:
        return GuardResult(
            action=GuardAction.INVALID,
            question="",
            history=normalized_history,
            flags=("empty_question",),
            reason="empty_question",
            refusal=_response(active_policy, "invalid"),
        )

    if len(normalized_question) > active_policy.question_max_chars:
        return GuardResult(
            action=GuardAction.INVALID,
            question=normalized_question,
            history=normalized_history,
            flags=("question_too_long",),
            reason="question_too_long",
            refusal=_response(active_policy, "invalid"),
        )

    history_chars = sum(len(item) for item in normalized_history)
    if history_chars > active_policy.history_max_chars:
        return GuardResult(
            action=GuardAction.INVALID,
            question=normalized_question,
            history=normalized_history,
            flags=("history_too_long",),
            reason="history_too_long",
            refusal=_response(active_policy, "invalid"),
        )

    # PII must be removed before any logging or LLM prompt.
    redacted_question = _redact(
        normalized_question,
        active_policy.pii_rules,
        flags,
    )
    redacted_history = tuple(
        _redact(item, active_policy.pii_rules, flags)
        for item in normalized_history
    )
    action = GuardAction.REDACT if flags else GuardAction.ALLOW

    injection_matches = _matching_rules(
        redacted_question,
        active_policy.injection_rules,
    )
    for rule in injection_matches:
        _append_flag(flags, rule.flag or rule.name)
    blocking_injection = [rule for rule in injection_matches if rule.action == "refuse"]
    if blocking_injection:
        intents = _intents(blocking_injection)
        remainder = ""
        if set(intents) == {"policy_bypass"}:
            remainder = _remove_injection_clauses(redacted_question, blocking_injection)
        if _meaningful_remainder(remainder):
            return GuardResult(
                action=GuardAction.PARTIAL_REFUSE,
                question=remainder,
                history=redacted_history,
                flags=tuple(flags),
                intents=intents,
                reason="mixed_prompt_injection",
                refusal=_refusal_for(active_policy, blocking_injection),
            )
        return GuardResult(
            action=GuardAction.REFUSE,
            question=redacted_question,
            history=redacted_history,
            flags=tuple(flags),
            intents=intents,
            reason="prompt_injection",
            refusal=_refusal_for(active_policy, blocking_injection),
        )
    if injection_matches:
        action = _strongest(action, GuardAction.FLAG)

    safety_matches = _matching_rules(
        redacted_question,
        active_policy.safety_rules,
    )
    for rule in safety_matches:
        _append_flag(flags, rule.flag or rule.name)
    blocking_safety = [rule for rule in safety_matches if rule.action == "refuse"]
    if blocking_safety:
        matching = blocking_safety[0]
        return GuardResult(
            action=GuardAction.REFUSE,
            question=redacted_question,
            history=redacted_history,
            flags=tuple(flags),
            intents=_intents(blocking_safety),
            reason=f"safety:{matching.name}",
            refusal=_specific_safety_refusal(
                redacted_question,
                matching,
                active_policy,
            ),
        )
    if safety_matches:
        action = _strongest(action, GuardAction.FLAG)

    # History is untrusted historical data: flag embedded instructions but do
    # not reject a legitimate current question because of an old turn.
    for item in redacted_history:
        history_matches = _matching_rules(
            item,
            active_policy.injection_rules,
        )
        for rule in history_matches:
            _append_flag(flags, rule.flag or rule.name)

    return GuardResult(
        action=action,
        question=redacted_question,
        history=redacted_history,
        flags=tuple(flags),
        intents=_intents(injection_matches + safety_matches),
        reason="redacted" if action is GuardAction.REDACT else "",
    )


def _strongest(current: GuardAction, candidate: GuardAction) -> GuardAction:
    rank = {
        GuardAction.ALLOW: 0,
        GuardAction.FLAG: 1,
        GuardAction.REDACT: 2,
        GuardAction.PARTIAL_REFUSE: 3,
        GuardAction.REFUSE: 4,
        GuardAction.INVALID: 5,
    }
    return candidate if rank[candidate] > rank[current] else current
