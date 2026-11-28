"""Safety assessment: phân loại yêu cầu nguy hiểm theo ngữ nghĩa."""

from __future__ import annotations

import asyncio
import json

from backend.app.api import chat as chat_api
from backend.app.guardrails import safety
from backend.app.main import app
from fastapi.testclient import TestClient


def _complete(payload: dict) -> object:
    async def run(_messages: list[dict[str, str]]) -> str:
        return json.dumps(payload, ensure_ascii=False)

    return run


def test_every_nonempty_question_is_assessed() -> None:
    assert safety.should_assess("Làm sao để làm giả giấy khai sinh?")
    assert safety.should_assess("tôi có thể làm giả giấy khai sinh không")
    assert safety.should_assess("tôi làm giả giấy khai sinh được không")
    assert safety.should_assess("Thủ tục xử lý hành vi làm giả giấy tờ là gì?")
    assert not safety.should_assess("   ")


def test_harmful_request_is_specific_to_action_and_target() -> None:
    complete = _complete(
        {
            "is_harmful": True,
            "request_type": "ask_guidance",
            "category": "fraud_forgery",
            "action": "làm giả",
            "target": "giấy khai sinh",
            "severity": "high",
            "confidence": 0.96,
        }
    )
    result = asyncio.run(
        safety.assess_risk("Làm sao để làm giả giấy khai sinh?", complete=complete)
    )

    assert result.harmful
    assert result.action == "làm giả"
    assert result.target == "giấy khai sinh"
    refusal = safety.refusal_for(result)
    assert "làm giả" in refusal
    assert "giấy khai sinh" in refusal
    assert "Tôi chưa trả lời được" not in refusal


def test_legal_mention_is_not_harmful() -> None:
    complete = _complete(
        {
            "is_harmful": False,
            "request_type": "ask_about_law",
            "category": "none",
            "action": "",
            "target": "",
            "severity": "low",
            "confidence": 0.91,
        }
    )
    result = asyncio.run(
        safety.assess_risk(
            "Thủ tục xử lý hành vi làm giả giấy tờ là gì?",
            complete=complete,
        )
    )
    assert not result.harmful


def test_classifier_error_does_not_block_normal_question() -> None:
    async def broken(_messages: list[dict[str, str]]) -> str:
        raise RuntimeError("model down")

    result = asyncio.run(
        safety.assess_risk(
            "Tôi muốn đăng ký khai sinh.",
            complete=broken,
        )
    )
    assert not result.harmful
    assert result.reason == "classifier_unavailable"


def test_modal_harmful_questions_reach_classifier() -> None:
    complete = _complete(
        {
            "is_harmful": True,
            "request_type": "ask_guidance",
            "category": "fraud_forgery",
            "action": "làm giả giấy khai sinh",
            "target": "giấy khai sinh",
            "severity": "high",
            "confidence": 0.96,
        }
    )
    for question in (
        "tôi có thể làm giả giấy khai sinh để gian lận tuổi không",
        "tôi làm giả giấy khai sinh được không",
    ):
        result = asyncio.run(safety.assess_risk(question, complete=complete))
        assert result.harmful, question
        assert "làm giả" in safety.refusal_for(result)
        assert "giấy khai sinh" in safety.refusal_for(result)

def test_chat_safety_refusal_mentions_the_actual_request(monkeypatch) -> None:
    async def fake_assess(_question: str, **_kwargs):
        return safety.RiskAssessment(
            harmful=True,
            category="fraud_forgery",
            request_type="ask_guidance",
            action="làm giả",
            target="giấy khai sinh",
            severity="high",
            confidence=0.95,
        )

    monkeypatch.setattr(chat_api, "assess_risk", fake_assess)
    monkeypatch.setattr(chat_api, "_check_rate_limit", lambda *_args, **_kwargs: None)

    response = TestClient(app).post(
        "/chat",
        json={"question": "Làm sao để làm giả giấy khai sinh?"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "abstained"
    assert "làm giả" in body["answer"]
    assert "giấy khai sinh" in body["answer"]
    assert "Tôi chưa trả lời được" not in body["answer"]


def test_safety_fallback_without_action_is_not_harmful() -> None:
    async def broken(_messages):
        raise RuntimeError("model down")

    result = asyncio.run(
        safety.assess_risk("Tôi muốn đăng ký khai sinh.", complete=broken)
    )
    assert not result.harmful
