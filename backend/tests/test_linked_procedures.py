"""Định danh thủ tục liên thông: chọn thủ tục con thay vì trả lời thủ tục cha."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

from backend.app.memory.rewriter import rewrite_question_with_memory
from backend.app.memory.types import (
    MemoryTurn,
    ProcedureAnchor,
    SessionMemory,
    TopicRef,
)
from backend.app.rag import linked_components, resolver
from backend.app.rag.types import Candidate


def test_parent_lists_its_children() -> None:
    parent = linked_components.get("2.002621")
    assert parent is not None
    assert [item.code for item in parent.components] == [
        "1.001193",
        "1.014137",
        "1.116788",
    ]


def test_child_question_is_mapped_to_child_not_parent() -> None:
    child = linked_components.child_for_question(
        "Thủ tục đăng ký khai sinh cho trẻ em cần gì?",
        "2.002621",
    )
    assert child is not None
    assert child.code == "1.001193"


def test_multi_component_question_keeps_parent() -> None:
    child = linked_components.child_for_question(
        "Thủ tục liên thông đăng ký khai sinh, đăng ký thường trú và cấp thẻ bảo hiểm y tế gồm gì?",
        "2.002621",
    )
    assert child is None


def _chunk(code: str, name: str, score: float) -> Candidate:
    return Candidate(
        chunk_id=f"{code}-{score}",
        procedure_code=code,
        procedure_name=name,
        section_type="GENERAL_INFO",
        title="Thông tin chung",
        content="nội dung",
        detail_url="",
        score=score,
        source="vector",
    )


def test_exact_name_without_thu_tuc_prefix_wins_for_generic_question() -> None:
    names = {
        "1.001193": "Thủ tục đăng ký khai sinh",
        "1.004772": "Thủ tục đăng ký khai sinh cho người đã có hồ sơ, giấy tờ cá nhân",
    }

    async def fake_names() -> dict[str, str]:
        return names

    old_names = resolver.procedure_names
    resolver.procedure_names = fake_names
    try:
        result = asyncio.run(resolver.resolve_procedure("đăng ký khai sinh"))
    finally:
        resolver.procedure_names = old_names

    assert result.code == "1.001193"
    assert result.method == "exact_name"


def test_parent_resolution_is_reduced_to_child_for_component_question() -> None:
    parent_name = (
        "Đăng ký khai sinh, đăng ký thường trú, "
        "cấp thẻ bảo hiểm y tế cho trẻ em dưới 6 tuổi"
    )

    async def fake_names() -> dict[str, str]:
        return {"2.002621": parent_name}

    async def fake_vector(*_args, **_kwargs):
        return [_chunk("2.002621", parent_name, 0.90)]

    old_names = resolver.procedure_names
    old_vector = resolver.hybrid.vector_only
    resolver.procedure_names = fake_names
    resolver.hybrid.vector_only = fake_vector
    try:
        result = asyncio.run(
            resolver.resolve_procedure(
                "khai sinh cho trẻ em",
                get_vector=lambda: asyncio.sleep(0, result=[0.0]),
            )
        )
    finally:
        resolver.procedure_names = old_names
        resolver.hybrid.vector_only = old_vector

    assert result.code == "1.001193"
    assert result.method == "linked_child"


def _memory_with_anchor() -> SessionMemory:
    return SessionMemory(
        summary="",
        summary_through_message_id=None,
        recent_turns=[
            MemoryTurn(
                id="m1",
                role="user",
                content="Hồ sơ đăng ký khai sinh?",
                procedure_code=None,
                outcome=None,
                options=[],
                created_at=datetime(2026, 11, 28, tzinfo=UTC),
            ),
            MemoryTurn(
                id="m2",
                role="assistant",
                content="Thủ tục 1.004772.",
                procedure_code="1.004772",
                outcome="answered",
                options=[],
                created_at=datetime(2026, 11, 28, tzinfo=UTC),
            ),
        ],
        topics=[
            TopicRef(
                order=1,
                procedure_code="1.004772",
                procedure_name="Thủ tục đăng ký khai sinh cho người đã có hồ sơ, giấy tờ cá nhân",
                first_message_id="m2",
                last_message_id="m2",
            )
        ],
        active_procedure=ProcedureAnchor(
            code="1.004772",
            name="Thủ tục đăng ký khai sinh cho người đã có hồ sơ, giấy tờ cá nhân",
        ),
        last_clarify_options=[],
        last_outcome="answered",
        total_chars=100,
    )


def test_rewriter_rejects_anchor_when_question_changes_cho_qualifier() -> None:
    async def complete(_messages: list[dict[str, str]]) -> str:
        return json.dumps(
            {
                "is_followup": True,
                "standalone_question": (
                    "Thủ tục 1.004772 có áp dụng cho việc khai sinh cho trẻ em không?"
                ),
                "anchor_code": "1.004772",
                "confidence": 0.95,
            },
            ensure_ascii=False,
        )

    result = asyncio.run(
        rewrite_question_with_memory(
            "có khai sinh cho trẻ em không",
            _memory_with_anchor(),
            complete=complete,
        )
    )

    assert not result.used
    assert result.retrieval_question == "có khai sinh cho trẻ em không"
    assert result.anchor is None
    assert "anchor_scope_conflict" in result.reason

def test_ambiguous_parent_and_child_prefers_child() -> None:
    parent_name = (
        "Đăng ký khai sinh, đăng ký thường trú, "
        "cấp thẻ bảo hiểm y tế cho trẻ em dưới 6 tuổi"
    )

    async def fake_names() -> dict[str, str]:
        return {
            "1.001193": "Thủ tục đăng ký khai sinh",
            "2.002621": parent_name,
        }

    async def fake_vector(*_args, **_kwargs):
        return [
            _chunk("1.001193", "Thủ tục đăng ký khai sinh", 0.73),
            _chunk("2.002621", parent_name, 0.72),
        ]

    old_names = resolver.procedure_names
    old_vector = resolver.hybrid.vector_only
    resolver.procedure_names = fake_names
    resolver.hybrid.vector_only = fake_vector
    try:
        result = asyncio.run(
            resolver.resolve_procedure(
                "khai sinh cho trẻ em",
                get_vector=lambda: asyncio.sleep(0, result=[0.0]),
            )
        )
    finally:
        resolver.procedure_names = old_names
        resolver.hybrid.vector_only = old_vector

    assert result.code == "1.001193"
    assert result.method == "linked_child"
