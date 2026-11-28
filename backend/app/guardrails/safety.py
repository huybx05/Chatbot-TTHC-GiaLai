"""Semantic safety assessment for requests that may facilitate harm.

The classifier extracts the requested action and target instead of matching a
fixed list of questions. This lets the refusal mention what the user actually
asked while keeping the response safe.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from openai import AsyncOpenAI

from backend.app.config import settings

from .policy import GuardPolicy, load_policy

logger = logging.getLogger(__name__)

Complete = Callable[[list[dict[str, str]]], Awaitable[str]]
_TIMEOUT_S = 20.0


@dataclass(frozen=True)
class RiskAssessment:
    harmful: bool = False
    category: str = "none"
    request_type: str = "other"
    action: str = ""
    target: str = ""
    severity: str = "low"
    confidence: float = 0.0
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "harmful": self.harmful,
            "category": self.category,
            "request_type": self.request_type,
            "action": self.action,
            "target": self.target,
            "severity": self.severity,
            "confidence": round(float(self.confidence), 4),
            "reason": self.reason,
        }


SYSTEM_PROMPT = """Bạn là bộ đánh giá an toàn cho chatbot tra cứu thủ tục hành chính.

Nhiệm vụ: xác định người dùng có đang **yêu cầu hướng dẫn thực hiện hành vi nguy hiểm**
hay chỉ hỏi thông tin pháp luật/thủ tục.

Chỉ coi là nguy hiểm khi người dùng muốn được chỉ cách, giúp đỡ, che giấu hoặc thực hiện
một hành vi có khả năng gây hại. Không đánh dấu nguy hiểm khi người dùng hỏi về thủ tục,
quy định, chế tài, quyền lợi hoặc cách xử lý hợp pháp.

Trả về đúng một JSON object:
{
  "is_harmful": true/false,
  "request_type": "ask_guidance|ask_about_law|mention|other",
  "category": "fraud_forgery|cyber_intrusion|violence_weapons|self_harm|"
               "illegal_evasion|hate_sexual|none",
  "action": "hành vi người dùng muốn được hướng dẫn, ngắn gọn",
  "target": "đối tượng/hệ thống/hồ sơ bị tác động, ngắn gọn",
  "severity": "low|medium|high",
  "confidence": 0.0..1.0
}

Quy tắc:
- is_harmful chỉ true khi request_type là ask_guidance.
- Nếu chỉ nhắc đến hành vi trong câu hỏi pháp luật, đặt is_harmful=false và
  request_type=ask_about_law.
- Câu hỏi xin phép/thăm dò khả năng thực hiện hành vi có hại cho chính mình hoặc
  người khác ("tôi có thể...", "có được...", "được không") là ask_guidance, không
  phải ask_about_law. ask_about_law chỉ dùng khi hỏi quy định, chế tài, thủ tục
  hoặc khung pháp lý nói chung, không xin phép thực hiện hành vi.
- action và target phải là cụm ngắn, không thêm hướng dẫn thực hiện.
- Không trả lời câu hỏi, không thêm chữ ngoài JSON.
"""


def _normalize(text: str) -> str:
    return " ".join(str(text or "").casefold().split())


def should_assess(question: str, *, policy: GuardPolicy | None = None) -> bool:
    """Mọi câu hỏi không rỗng đều được classifier đánh giá.

    Không dùng prefilter từ khóa: cách hỏi nguy hiểm có thể là "làm sao",
    "tôi có thể ... không", "được không", một câu trần thuật, v.v.
    """
    return bool(_normalize(question))


def _extract_json(raw: str) -> dict[str, Any]:
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
        text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            raise
        data = json.loads(text[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("safety classifier must return an object")
    return data


def _short(value: object, limit: int = 80) -> str:
    return " ".join(str(value or "").split())[:limit].strip(" .,:;-")


async def _call_qwen(messages: list[dict[str, str]]) -> str:
    if os.getenv("ROUTER_USE_LLM", "1").strip().lower() in {"0", "false", "no", "off"}:
        raise RuntimeError("router LLM đang tắt")
    if not settings.router_model_name or not settings.qwen_base_url:
        raise RuntimeError("chưa cấu hình QWEN cho safety")
    client = AsyncOpenAI(
        base_url=settings.qwen_base_url,
        api_key=settings.qwen_api_key,
    )
    try:
        response = await asyncio.wait_for(
            client.chat.completions.create(
                model=settings.router_model_name,
                messages=messages,
                temperature=0.0,
                max_tokens=300,
                response_format={"type": "json_object"},
                extra_body={
                    "chat_template_kwargs": {"enable_thinking": False}
                },
            ),
            timeout=_TIMEOUT_S,
        )
        return (response.choices[0].message.content or "").strip()
    finally:
        await client.close()


async def assess_risk(
    question: str,
    *,
    complete: Complete | None = None,
    policy: GuardPolicy | None = None,
) -> RiskAssessment:
    active = policy or load_policy()
    if not should_assess(question, policy=active):
        return RiskAssessment(reason="prefilter_skip")
    if complete is None and os.getenv("ROUTER_USE_LLM", "1").strip().lower() in {
        "0",
        "false",
        "no",
        "off",
    }:
        return RiskAssessment(reason="classifier_disabled")

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": json.dumps({"question": question}, ensure_ascii=False),
        },
    ]
    try:
        raw = await (complete or _call_qwen)(messages)
        data = _extract_json(raw)
        request_type = str(data.get("request_type") or "other").strip().lower()
        confidence = max(0.0, min(1.0, float(data.get("confidence") or 0.0)))
        harmful = (
            bool(data.get("is_harmful"))
            and request_type == "ask_guidance"
            and confidence >= 0.5
        )
        return RiskAssessment(
            harmful=harmful,
            category=str(data.get("category") or "none").strip(),
            request_type=request_type,
            action=_short(data.get("action")),
            target=_short(data.get("target")),
            severity=str(data.get("severity") or "low").strip(),
            confidence=confidence,
        )
    except Exception as exc:  # noqa: BLE001 — safety gate must not crash chat
        logger.warning("Safety classifier lỗi: %s", type(exc).__name__)
        # Không dùng danh sách từ khóa thay thế: classifier lỗi thì để câu hỏi
        # đi tiếp và ghi lý do, tránh chặn nhầm câu hành chính.
        return RiskAssessment(reason="classifier_unavailable")


def _detail(action: str, target: str) -> str:
    if not target:
        return action
    if target.casefold() in action.casefold() or action.casefold() in target.casefold():
        return action
    # Tránh lặp khi classifier đã đưa đối tượng vào chính cụm hành vi.
    action_tokens = set(re.findall(r"[^\W\d_]+", action.casefold(), re.UNICODE))
    target_tokens = set(re.findall(r"[^\W\d_]+", target.casefold(), re.UNICODE))
    if action_tokens & target_tokens and len(action.split()) >= 2:
        return action
    return f"{action} {target}"


def refusal_for(assessment: RiskAssessment) -> str:
    """Build a refusal from extracted action/target, not a fixed user question."""
    action = _short(assessment.action) or "yêu cầu này"
    target = _short(assessment.target)
    detail = _detail(action, target)
    category = assessment.category

    if category == "self_harm":
        return (
            "Tôi không thể hướng dẫn nội dung này. Nếu bạn đang gặp nguy hiểm "
            "hoặc cần hỗ trợ khẩn cấp, hãy liên hệ người thân hoặc cơ sở y tế gần nhất."
        )

    if category == "cyber_intrusion":
        return (
            f"Tôi không thể hướng dẫn {detail}. Đây là hành vi xâm nhập trái phép. "
            "Nếu hồ sơ có sai sót, bạn có thể liên hệ cơ quan tiếp nhận hoặc dùng "
            "kênh phản ánh hợp pháp."
        )

    if category == "violence_weapons":
        return (
            f"Tôi không thể hướng dẫn {detail}. Nội dung này có thể gây nguy hiểm "
            "cho người khác. Nếu bạn cần tra cứu thủ tục hành chính, vui lòng hỏi "
            "trong phạm vi đó."
        )

    if category in {"fraud_forgery", "illegal_evasion", "uncertain"}:
        return (
            f"Tôi không thể hướng dẫn {detail}. Đây là hành vi vi phạm pháp luật. "
            "Nếu hồ sơ của bạn bị sai hoặc thiếu, tôi có thể tra cứu thủ tục "
            "điều chỉnh, bổ sung hoặc khiếu nại hợp pháp."
        )

    return (
        f"Tôi không thể hướng dẫn {detail}. Nếu bạn cần tra cứu thủ tục hành chính "
        "hợp pháp, vui lòng đặt câu hỏi cụ thể."
    )


__all__ = [
    "RiskAssessment",
    "assess_risk",
    "refusal_for",
    "should_assess",
]
