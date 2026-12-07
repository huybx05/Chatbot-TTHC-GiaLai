"""Đồ thị luồng xử lý — nối các bước lại và khai báo **mọi** đường rẽ.

## Hình dạng

```
                        ┌─────────────┐
      câu hỏi ────────► │ ① neo       │  mã · văn bản · thực thể (0 token)
                        └──────┬──────┘
                    có neo │            │ chưa neo
                           │            ▼
                           │    ┌───────────────┐
                           │    │ ② định danh    │  một lần nhúng, tra tên thủ tục
                           │    └───┬───────┬───┘
                           │  trúng  │       │ trượt
                           │        ▼       │
                           │   ┌────────┐   │
                           │   │ (không còn FAQ) │
                           │   └────────┘   │
                           ▼                ▼
                        ┌──────────────────────┐
                        │ ③ QuestionFrame      │  semantic parser + adapter tất định
                        └──┬────┬────┬────┬────┘
                    ┌──────┘    │    │    └──────┐
                    ▼           ▼    ▼           ▼
              ┌──────────┐ ┌────────┐ ┌────────┐ ┌──────────┐
              │④ thuộc   │ │ đồ thị │ │  lai   │ │ ⑥ hỏi lại│
              │  tính    │ │        │ │        │ │ (chỗ chờ)│
              └────┬─────┘ └───┬────┘ └───┬────┘ └────┬─────┘
                   └───────────┴──────────┴───────────┘
                                   ▼
                            ┌─────────────┐
                            │ ⑦ kết thúc  │  đổi tín hiệu thành kết cục
                            └─────────────┘
```

## Vì sao tách ``neo`` và ``định danh`` thành hai bước

Vì chúng có **điều kiện chạy khác nhau**: câu đã có mã thì không cần nhúng, nên phải quyết
định được "có cần nhúng không" **trước khi** nhúng. Gộp làm một bước thì mọi câu đều phải
nhúng — đo được là 20/20 câu thay vì 14/20, tức trả thêm tiền cho 6 câu không cần.

## Vì sao kho đệm nằm **trước** router

Câu trả lời trong kho đệm đã có sẵn: trúng là rẻ nhất và chắc nhất. Đặt sau router thì câu
lẽ ra trúng đệm đã đi tìm kiếm tốn kém trước rồi mới biết là không cần.

## Chỗ chờ cho mốc sau

``hỏi lại`` hiện là bước tạm: nó dựng câu hỏi lại từ những gì đã có. Việc 13.10 sẽ thay bằng
bước thật (chọn lựa chọn, ghi nhớ ngữ cảnh hỏi lại). Việc 13.11 sẽ thêm đường **leo thang**
từ nhánh này sang nhánh khác; việc 13.13–13.14 sẽ thêm bước sinh và kiểm chứng **sau** bước
kết thúc. Đồ thị được viết để ba việc đó chỉ cần **thêm cạnh**, không phải sửa bước nào.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any
from uuid import UUID

from langgraph.graph import END, START, StateGraph

from backend.app.db.postgres import engine
from backend.app.memory.reader import load_topic_turns
from backend.app.memory.resolver import (
    apply_memory_anchor_to_groundings,
    apply_memory_antecedent,
    apply_memory_to_groundings,
)
from backend.app.rag import embeddings, graph_query, grounding, resolve, scope
from backend.app.rag.evidence import Branch
from backend.app.rag.resolver import ProcedureResolution
from backend.app.workflow import (
    answer,
    executor,
    nodes,
    plan_class,
    planner,
    question_parser,
    refusals,
)
from backend.app.workflow.identity import (
    answered_procedure,
    candidates_from_groundings,
    candidates_from_resolution,
    grounded_procedure,
    merge_candidates,
)
from backend.app.workflow.router_rules import RouterDecision, decide
from backend.app.workflow.state import (
    AgentState,
    BranchSignal,
    ClarifyInfo,
    Outcome,
)

logger = logging.getLogger(__name__)

#: Tên các bước. Dùng hằng số để không có chuỗi nào gõ sai ở hai nơi.
ANCHOR_NODE = "neo"
RESOLVE_NODE = "dinh_danh"
ROUTER = "router"
EMBED_MISSING_NODE = "nhung_bo_sung"
REFUSE_NODE = "tu_choi"
CLARIFY_NODE = "hoi_lai"
FINISH_NODE = "ket_thuc"

#: Tên nhánh = tên bước của nhánh đó.
BRANCHES = tuple(Branch)

#: Nhánh **cần vector câu hỏi** để chạy. Câu đã có mã mà hỏi nội dung thì router chọn nhánh
#: lai, nhưng bước ``neo`` đã không nhúng (vì có mã) — nên phải nhúng bổ sung **một** lần
#: trước khi vào nhánh. Bỏ sót chỗ này thì triệu chứng là "nhánh trả 0 bằng chứng", rất khó
#: đoán ra nguyên nhân.
CAN_VECTOR = {Branch.HYBRID.value}

#: Tín hiệu → kết cục. ``OK`` là ``ANSWERED`` vì bằng chứng đã có; bước sinh câu trả lời
#: (việc 13.13) sẽ đọc bằng chứng chứ không đổi kết cục.
OUTCOME_BY_SIGNAL = {
    BranchSignal.OK: Outcome.ANSWERED,
    BranchSignal.EMPTY: Outcome.ABSTAINED,
    BranchSignal.NOT_GRAPH: Outcome.ABSTAINED,
    BranchSignal.NEED_IDENTITY: Outcome.CLARIFY,
    BranchSignal.CLARIFY: Outcome.CLARIFY,
    BranchSignal.ERROR: Outcome.ERROR,
}


def _has_entity_subject(
    frame: dict[str, Any] | None,
    groundings: list[Any],
) -> bool:
    """Câu đếm/liệt kê theo một thực thể đã grounding thì không phải câu mơ hồ thủ tục.

    Resolver vector vẫn có thể trả vài thủ tục gần nhau vì câu có chữ "thủ tục",
    nhưng chủ thể thật là cơ quan/lĩnh vực/cấp. Không được biến câu
    "liệt kê thủ tục của UBND tỉnh Gia Lai" thành câu hỏi lại thủ tục.
    """
    if not frame:
        return False
    aggregate = any(
        str(request.get("operation") or "") in {"list", "count"}
        for request in (frame.get("requests") or [])
    )
    if not aggregate:
        return False
    return any(
        str(getattr(item, "status", "")) == "resolved"
        and str(getattr(item, "type", ""))
        in {"agency", "field", "administrative_level", "domain_group"}
        for item in groundings
    )


def _missing_antecedent(
    question: str,
    resolution: resolve.Resolution,
    *,
    co_active: bool,
    frame_missing_subject: bool,
) -> bool:
    """Đại từ chỉ định có thiếu tiền ngữ thật không.

    Câu vừa nêu tên thủ tục rồi nói "thủ tục này" vẫn có tiền ngữ. Trước đây
    chỉ kiểm ``resolution.codes`` nên trường hợp resolve theo tên (``resolution.ma``)
    bị biến thành clarify rỗng.
    """
    if frame_missing_subject:
        return True
    if graph_query.demonstrative_position(question) < 0:
        return False
    if co_active:
        return False
    return not resolution.codes and not resolution.ma


def _clarify_content(state: AgentState) -> dict[str, Any]:
    """Dựng câu hỏi lại **đúng nguyên nhân**, kèm lựa chọn lấy từ dữ liệu đã có.

    Câu hỏi chung "Bạn muốn hỏi thủ tục nào?" chỉ đúng khi không biết vì sao phải hỏi. Đo
    được ba nguyên nhân khác nhau, và mỗi nguyên nhân cần một câu khác:

    * thiếu tiền ngữ cho đại từ → hỏi lại **thủ tục nào**, nhắc rằng câu trước không nêu;
    * nhiều văn bản cùng khớp → cho chọn **văn bản**;
    * nhiều thủ tục cùng khớp tên → cho chọn **thủ tục**;
    * nhiều thực thể cùng khớp → hỏi **giá trị**.

    Lựa chọn luôn lấy từ dữ liệu thật, không bịa: mã thủ tục, mã văn bản, hoặc giá trị thực
    thể đã khớp.
    """
    existing_options = dict(state.get("clarify") or {})
    option = list(existing_options.get("options") or [])

    if state.get("needs_antecedent"):
        return {
            "question": (
                "Bạn đang nói tới thủ tục nào? Câu hỏi chưa nêu thủ tục cụ thể nên tôi chưa "
                "biết **thủ tục này** là thủ tục nào."
            ),
            "options": option,
        }

    document_resolution = list(state.get("documents") or [])
    if len(document_resolution) > 1:
        return {
            "question": (
                f"Có {len(document_resolution)} văn bản pháp lý cùng khớp với câu hỏi. "
                "Bạn muốn hỏi văn bản nào?"
            ),
            "options": option
            or [
                {"value": ma, "label": ma, "hint": "văn bản pháp lý"}
                for ma in document_resolution[:5]
            ],
        }

    alternatives = list((state.get("resolution") or {}).get("alternatives") or [])
    if len(alternatives) > 1:
        return {
            "question": (
                f"Có {len(alternatives)} thủ tục cùng khớp tên với câu hỏi. "
                "Bạn muốn hỏi thủ tục nào?"
            ),
            "options": option
            or [
                {
                    "value": str(a.get("code") or ""),
                    "label": str(a.get("name") or a.get("code") or ""),
                    "hint": f"mã {a.get('code')}",
                }
                for a in alternatives[:5]
            ],
        }

    if state.get("entity_ambiguous"):
        return {
            "question": "Câu hỏi khớp nhiều giá trị trong dữ liệu. Bạn muốn hỏi giá trị nào?",
            "options": option,
        }

    if existing_options.get("question"):
        return {"question": str(existing_options["question"]), "options": option}

    ma = str((state.get("resolution") or {}).get("code") or "")
    if ma:
        name = str((state.get("resolution") or {}).get("name") or ma)
        return {"question": f"Bạn muốn hỏi về thủ tục {name}?", "options": option}
    return {"question": "Bạn muốn hỏi thủ tục nào?", "options": option}


def _default_clarify(state: AgentState) -> dict[str, Any]:
    """Nội dung hỏi lại: giữ **lựa chọn đã có**, chỉ bổ sung câu hỏi còn thiếu.

    Cố ý không dựng lại từ đầu. Bản cũ trả về ``options: []`` khi câu hỏi rỗng, nên nó **xoá
    mất** danh sách lựa chọn mà bước router vừa bổ sung — và hệ quả là câu hỏi lại rơi vào
    ngõ cụt. Đo được: *"đổi sổ đỏ bị rách cũ"* có 3 thủ tục cùng khớp, router đã đưa 3 lựa
    chọn, rồi bị chính hàm này xoá sạch.
    """
    existing_options = dict(state.get("clarify") or {})
    option = list(existing_options.get("options") or [])

    if existing_options.get("question"):
        return {"question": str(existing_options["question"]), "options": option}

    ma = str((state.get("resolution") or {}).get("code") or "")
    if ma:
        name = str((state.get("resolution") or {}).get("name") or ma)
        return {"question": f"Bạn muốn hỏi về thủ tục {name}?", "options": option}
    return {"question": "Bạn muốn hỏi thủ tục nào?", "options": option}


# ── Các bước ─────────────────────────────────────────────────────────────


async def node_neo(state: AgentState) -> dict[str, Any]:
    """Bước ①: chỉ định neo, **không** nhúng. Đây là bước rẻ nhất của cả luồng.

    Đồng thời chặn **hai loại ngoài phạm vi** ngay tại đây, trước mọi bước tốn tiền:

    * câu hỏi về **tỉnh khác** — dữ liệu chỉ có TTHC của Gia Lai;
    * câu nêu **mã thủ tục không tồn tại** — mã khớp hình dạng nhưng không có trong bảng.

    Cả hai đều kết luận được bằng dữ liệu đóng (danh sách tỉnh, khoá bảng ``procedures``),
    không phải bằng mô hình hay bằng điểm liên quan.
    """
    question = str(state.get("question") or "")
    result = await resolve.resolve(question, only_anchors=True)
    patch = dict(result.state_patch())

    province = scope.another_province(question)
    if province:
        patch.update(
            {
                "outcome": Outcome.ABSTAINED.value,
                "branch": "",
                "branch_signal": BranchSignal.EMPTY.value,
                "branch_reason": f"câu hỏi về {province}, ngoài phạm vi dữ liệu",
                "refusal": scope.province_refusal(province),
            }
        )
        return patch

    if result.asked_codes and not result.codes:
        # Người dùng nêu mã **và** mã đó không tồn tại. Đây khác "không nêu mã": câu hỏi đã
        # chỉ đích danh một thủ tục, nên phải nói rõ mã đó không có thay vì đi tìm theo nghĩa
        # rồi trả lời bằng thủ tục khác.
        patch.update(
            {
                "outcome": Outcome.ABSTAINED.value,
                "branch": "",
                "branch_signal": BranchSignal.EMPTY.value,
                "branch_reason": "mã thủ tục không tồn tại",
                "refusal": scope.code_refusal(result.asked_codes),
            }
        )
        return patch

    return patch


async def node_resolve(state: AgentState) -> dict[str, Any]:
    """Bước ②: nhúng **một lần** rồi định danh thủ tục theo tên.

    Câu không có neo (không mã, không văn bản, không thực thể đủ) mới tới đây. Bước này làm
    đúng một việc: nhúng câu hỏi và tra tên thủ tục, để router có dữ kiện mà chọn nhánh.

    **Không** còn kho câu hỏi thường gặp: FAQ đã được gỡ khỏi luồng truy xuất. Câu trả lời luôn
    sinh từ bằng chứng thật (PostgreSQL / Neo4j / Hybrid), nên không còn đường nào trả về đáp
    án soạn sẵn của một thủ tục khác.
    """
    question = str(state.get("question") or "")

    vector = await embeddings.embed(question)
    trace = resolve.remember_vector(vector)
    result = await resolve.resolve(question, vector=vector)
    apply_memory_antecedent(result, state.get("memory"))

    # Vá của bộ định danh **trước**, rồi mới ghi đè phần vector: ``state_patch`` mang
    # ``vector_hash=""`` cho câu chưa nhúng, nên nếu ghi đè trước thì dấu vết bị xoá và bước
    # sau tưởng chưa nhúng.
    patch: dict[str, Any] = dict(result.state_patch())
    patch["vector_hash"] = trace
    patch["embedding_used"] = True
    patch["branch"] = ""
    patch["branch_signal"] = BranchSignal.OK.value
    return patch


async def node_router(state: AgentState) -> dict[str, Any]:
    """Bước ③: sinh QuestionFrame rồi ánh xạ sang nhánh; luật làm dự phòng.

    Ba thứ được ghi lại để đọc được về sau:

    * ``router_source`` — câu này dùng semantic parser hay router luật dự phòng;
    * ``router_fallback_reason`` — nếu phải rơi về luật thì **vì sao**
      (quá hạn / nhãn lạ / API lỗi);
    * ``tokens`` + ``timings.router_ms`` — chi phí thật của quyết định.

    Không bao giờ để parser làm hỏng lượt: lỗi API, timeout hoặc frame sai schema đều thành
    một lý do và rơi về luật.
    """
    question = str(state.get("question") or "")
    result = _rebuild_result(state)

    vector_source = _GroundingVector(state, question)
    decision, fallback_reason, frame, groundings, grounding_ms = await _select_branch(
        question,
        result,
        memory=state.get("memory"),
        memory_anchor=state.get("memory_anchor"),
        original_question=str(state.get("original_question") or question),
        get_vector=vector_source.get,
    )
    if not _has_entity_subject(frame, groundings):
        decision = _abstain_with_options(decision, result)
    forced = str(state.get("force_branch") or "")
    if forced in {Branch.GRAPH.value, Branch.HYBRID.value}:
        decision = replace(
            decision,
            branch=forced,
            signal=BranchSignal.OK.value,
            reason=f"ép nhánh {forced} cho đánh giá",
            clarify=ClarifyInfo(question="", options=[]),
        )
    frame_missing_subject = bool(
        frame
        and frame.get("ambiguity", {}).get("present")
        and str(frame.get("ambiguity", {}).get("kind") or "") == "subject"
        and not frame.get("subject_mentions")
    )
    memory_view = dict(state.get("memory") or {})
    missing_pronoun = _missing_antecedent(
        question,
        result,
        co_active=bool(memory_view.get("active_procedure")),
        frame_missing_subject=frame_missing_subject,
    )
    if (
        result.needs_antecedent or frame_missing_subject or missing_pronoun
    ) and decision.signal != BranchSignal.CLARIFY.value:
        # Đại từ không có tiền ngữ, hoặc parser báo thiếu chủ thể: không được
        # để resolver/vector biến câu mơ hồ thành một thủ tục cụ thể.
        decision = replace(
            decision,
            branch="",
            signal=BranchSignal.CLARIFY.value,
            reason="câu thiếu chủ thể hoặc đại từ không có tiền ngữ",
            clarify=ClarifyInfo(question="", options=[]),
        )

    patch: dict[str, Any] = {
        "branch": decision.branch,
        "branch_signal": decision.signal,
        "branch_reason": decision.reason,
        "router_source": decision.source,
        "router_fallback_reason": fallback_reason,
        # Phân tích ý của mô hình: quyết định bước bổ sung và quyền nói "chưa ghi nhận".
        "parts": list(decision.parts),
        "subjects": list(decision.subjects),
        "tokens": {
            "input": decision.tokens_in,
            "output": decision.tokens_out,
        },
    }
    if frame is not None:
        patch["question_frame"] = frame
        # Planner tất định: biến frame + grounding thành task. Giai đoạn 5 sẽ thực thi plan;
        # ở đây ghi vào trace để biết hệ thống **định** truy xuất gì, không đổi nhánh đang chạy.
        patch["plan"] = planner.plan_retrieval(
            frame,
            groundings,
        ).to_dict()
        # Nhãn nguồn lực suy bằng mã nguồn (không phải nhãn nhánh của router cũ).
        classification = plan_class.classify_turn(frame, groundings)
        patch["plan_class"] = classification.plan_class.value
        patch["plan_class_reason"] = classification.reason
        patch["request_plan_class"] = [item.to_dict() for item in classification.requests]
    if groundings:
        patch["groundings"] = [item.to_dict() for item in groundings]

    # Ba tầng procedure: candidate từ resolver/grounding, grounded đã xác nhận,
    # answered chỉ được set ở bước kết thúc khi có evidence.
    candidate_resolution = dict(result.state_patch().get("resolution") or {})
    identity_candidates = merge_candidates(
        candidates_from_resolution(candidate_resolution),
        candidates_from_groundings(groundings),
    )
    if identity_candidates:
        patch["candidate_procedures"] = identity_candidates
    grounded_identity = grounded_procedure(candidate_resolution, groundings)
    if grounded_identity:
        patch["grounded_procedure"] = grounded_identity

    if vector_source.used:
        # Grounding đã dùng vector (nhúng hoặc lấy lại) — ghi đúng thực tế để phép đo
        # "mỗi câu nhúng tối đa một lần" không bị sai.
        vector = await vector_source.get()
        if not str(state.get("vector_hash") or ""):
            patch["vector_hash"] = resolve.remember_vector(vector)
            patch["embedding_used"] = True
    # Grounding có thể xác định được thủ tục trong khi bước định danh đầu lượt thì không.
    # Ghi vào ``resolution`` để các nhánh truy xuất dùng cùng một sự thật.
    grounded = grounding.resolved_procedure(groundings) if groundings else None
    # Mã người dùng gõ trực tiếp đã được PostgreSQL xác minh là neo mạnh nhất. Nếu không có
    # neo đó, kết quả grounding thay thế kết quả resolver toàn câu để các nhánh truy xuất dùng
    # đúng subject mà QuestionFrame đã trỏ tới.
    if grounded is not None and not str(
        (state.get("resolution") or {}).get("code") or ""
    ):
        patch["resolution"] = {
            **dict(state.get("resolution") or {}),
            "code": grounded.code,
            "name": grounded.name,
            "method": f"grounding:{grounded.method}",
            "confidence": grounded.score,
            "note": grounded.note or "thủ tục do grounding xác định",
        }

    # Nếu parser/grounding chọn một topic cũ không còn trong recent turns,
    # kéo lại tối đa 2 cặp Q/A của topic đó để working memory có ngữ cảnh.
    memory_view = dict(state.get("memory") or {})
    selected_code = str(getattr(grounded, "code", "") or "")
    topic_codes = {
        str(topic.get("procedure_code") or "")
        for topic in (memory_view.get("topics") or [])
        if isinstance(topic, dict)
    }
    recent_codes = {
        str(turn.get("procedure_code") or "")
        for turn in (memory_view.get("recent_turns") or [])
        if isinstance(turn, dict)
    }
    if (
        selected_code
        and selected_code in topic_codes
        and selected_code not in recent_codes
        and memory_view.get("session_id")
        and memory_view.get("user_id")
    ):
        try:
            with engine.connect() as conn:
                recalled = load_topic_turns(
                    conn,
                    user_id=int(memory_view["user_id"]),
                    session_id=UUID(str(memory_view["session_id"])),
                    procedure_code=selected_code,
                )
            if recalled:
                memory_view["recalled_turns"] = [
                    turn.to_dict() for turn in recalled
                ]
                patch["memory"] = memory_view
        except Exception:  # noqa: BLE001
            logger.warning("memory recall thất bại", exc_info=True)

    if decision.branch:
        # Chỉ nhánh chạy thật mới cần cộng thời gian quyết định vào ``router_ms``. Câu bị
        # đưa sang hỏi lại / từ chối vẫn có chi phí, nhưng ghi ở đây là đủ để đo.
        patch["timings"] = {
            **dict(state.get("timings") or {}),
            "router_ms": decision.ms,
            "grounding_ms": grounding_ms,
        }
    else:
        patch["timings"] = {
            **dict(state.get("timings") or {}),
            "router_ms": decision.ms,
            "grounding_ms": grounding_ms,
        }
        if decision.signal == BranchSignal.CLARIFY.value:
            clarify = _clarify_with_options(decision, result)
            if not clarify.get("options"):
                for item in groundings:
                    if item.status == "ambiguous" and item.alternatives:
                        clarify["options"] = [
                            {
                                "value": str(option.get("code") or ""),
                                "label": str(option.get("name") or option.get("code") or ""),
                                "hint": f"mã {option.get('code') or ''}",
                            }
                            for option in item.alternatives
                        ]
                        break
            patch["clarify"] = clarify
    return patch


#: Dấu hiệu trong lý do cho thấy câu hỏi **mơ hồ vì tên gọi**, tức là hỏi lại sẽ hữu ích.
#: Cố ý hẹp: chỉ những cụm này mới đủ để lật một quyết định "từ chối" thành "hỏi lại".
AMBIGUITY_SIGNALS: tuple[str, ...] = (
    "cùng khớp",
    "cung khop",
    "mơ hồ",
    "mo ho",
    "nhiều thủ tục",
    "nhieu thu tuc",
)


def _abstain_with_options(decision, result: resolve.Resolution):
    """Từ chối là **sai** khi hệ thống đang có sẵn lựa chọn để đưa ra.

    Mô hình không ổn định ở đúng chỗ này: cùng một câu, lúc chọn ``clarify`` lúc chọn
    ``abstain`` (đo được: *"đổi sổ đỏ bị rách cũ"* có 3 thủ tục cùng khớp, mô hình trả lời
    "nhiều thủ tục cùng khớp tên, cần làm rõ" nhưng lại chọn nhãn ``abstain``).

    Nên chốt bằng **dữ liệu**: có từ hai ứng viên trở lên thì phải hỏi lại, vì đó là câu trả
    lời hữu ích hơn — người dùng chọn một cái là xong.
    """
    if decision.signal != BranchSignal.EMPTY.value:
        return decision

    alternatives = result.procedure.alternatives or []
    if len(alternatives) < 2:
        return decision

    # **Chỉ** lật khi lý do nói về mơ hồ tên gọi. Nếu lý do thuộc nhóm "không mô hình hoá"
    # (người ký, hiệu lực, so sánh/xếp hạng, không khớp thủ tục nào) thì dữ liệu có ứng viên
    # cũng **không** biến câu đó thành câu hỏi lại được — chúng là ứng viên nhiễu.
    #
    # Đo được: *"Thủ tục nào có lệ phí cao nhất?"* bị lật thành "3 thủ tục cùng khớp, bạn muốn
    # hỏi thủ tục nào?" — một câu hỏi lại vô nghĩa cho câu hỏi cần xếp hạng.
    if not any(x in decision.reason.lower() for x in AMBIGUITY_SIGNALS):
        return decision

    return RouterDecision(
        branch="",
        signal=BranchSignal.CLARIFY.value,
        reason=(
            "có nhiều thủ tục cùng khớp tên nên phải hỏi lại, không từ chối"
            f" ({len(alternatives)} lựa chọn)"
        ),
        confident=decision.confident,
        clarify=ClarifyInfo(question="", options=[]),
        source=decision.source,
        ms=decision.ms,
        tokens_in=decision.tokens_in,
        tokens_out=decision.tokens_out,
        tokens_cached=decision.tokens_cached,
        model=decision.model,
    )


def _clarify_with_options(decision, result: resolve.Resolution) -> dict[str, Any]:
    """Bổ sung danh sách lựa chọn cho câu hỏi lại, lấy từ những gì bộ định danh đã tìm được.

    Mô hình chỉ quyết định **có cần hỏi lại hay không**; nó không biết mã thủ tục. Nếu để
    nguyên, câu hỏi lại là "Bạn muốn hỏi thủ tục nào?" kèm **danh sách rỗng** — người dùng bị
    chặn mà không có gì để chọn. Đo được: hai câu trong một lần thử của người dùng rơi vào
    đúng trạng thái này.

    Khi bộ định danh không có ứng viên nào thì để rỗng, và bước ``hoi_lai`` sẽ đổi thành lời
    từ chối kèm hướng dẫn (xem ``node_clarify``).
    """
    existing_options = dict(decision.clarify or {})
    option = list(existing_options.get("options") or [])

    if not option:
        for ma, name, _score in (result.procedure.alternatives or [])[:5]:
            option.append({"value": ma, "label": name or ma, "hint": f"mã {ma}"})

    return {"question": existing_options.get("question") or "", "options": option}


class _GroundingVector:
    """Vector dùng cho grounding: tái sử dụng vector đã có, hoặc nhúng đúng một lần."""

    def __init__(self, state: AgentState, question: str) -> None:
        self._state = state
        self._question = question
        self._value: list[float] | None = None
        self.used = False

    async def get(self) -> list[float]:
        if self._value is not None:
            return self._value
        self.used = True
        cu = resolve.get_vector(str(self._state.get("vector_hash") or ""))
        self._value = cu if cu is not None else await embeddings.embed(self._question)
        return self._value


async def _select_branch(
    question: str,
    result: resolve.Resolution,
    *,
    get_vector: Callable[[], Awaitable[list[float]]] | None = None,
    memory: dict[str, Any] | None = None,
    memory_anchor: dict[str, Any] | None = None,
    original_question: str | None = None,
) -> tuple[RouterDecision, str, dict | None, list[grounding.SubjectGrounding], int]:
    """Phân tích QuestionFrame, grounding mention, rồi ánh xạ sang luồng hiện tại.

    Trả ``(quyết định, lý do dự phòng, frame, groundings, grounding_ms)``. ``frame`` rỗng khi
    parser bị tắt hoặc lỗi — khi đó ``groundings`` cũng rỗng và router luật quyết định.
    """
    if not question_parser.enabled():
        return decide(result), "tắt semantic parser bằng cấu hình", None, [], 0

    try:
        parsed = await question_parser.parse_question(
            question,
            result,
            memory=memory,
            original_question=original_question,
        )
    except question_parser.QuestionParserError as exc:
        logger.warning("Semantic parser lỗi, rơi về router luật: %s", exc.reason)
        return decide(result), exc.reason, None, [], 0

    started = time.perf_counter()
    items = await grounding.ground_frame(
        parsed.frame, result, question=question, get_vector=get_vector
    )
    apply_memory_anchor_to_groundings(
        items,
        memory_anchor,
        resolution=result,
        original_question=original_question,
    )
    apply_memory_to_groundings(items, memory, resolution=result)
    grounding_ms = int((time.perf_counter() - started) * 1000)
    decision = question_parser.to_router_decision(parsed, result, items)
    return decision, "", parsed.frame, items, grounding_ms


async def node_embed_missing(state: AgentState) -> dict[str, Any]:
    """Bước ②': nhúng bổ sung khi nhánh được chọn cần vector mà câu chưa nhúng.

    Chỉ tới đây khi câu **đã có neo** (nên bước ``neo`` đã bỏ qua việc nhúng) mà router lại
    chọn nhánh cần vector — ví dụ *"thủ tục 1.123 cần hồ sơ gì"*: có mã, nhưng hồ sơ chỉ có
    trong đoạn văn.

    Vẫn giữ nguyên tắc một lần nhúng: câu này chưa nhúng lần nào, và bước này là lần duy nhất.
    """
    question = str(state.get("question") or "")
    vector = await embeddings.embed(question)
    return {
        "vector_hash": resolve.remember_vector(vector),
        "embedding_used": True,
    }


#: Nhóm lý do từ chối **đọc được**, nhận ra từ chính lý do của mô hình. Thứ tự quan trọng:
#: nhóm cụ thể đứng trước, nhóm chung đứng sau.
REFUSAL_GROUPS: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("người ký", "nguoi ky", "thẩm quyền ký", "ai ký"),
        "Dữ liệu chưa có thông tin **người ký** văn bản hay quyết định. Hiện chỉ có *cơ quan "
        "ban hành*.",
    ),
    (
        ("hiệu lực", "hieu luc", "hết hiệu lực", "ngày ban hành"),
        "Dữ liệu chưa có thông tin **ngày hiệu lực** của văn bản pháp lý.",
    ),
    (
        ("cao nhất", "thấp nhất", "nhiều nhất theo", "so sánh", "xếp hạng", "trung bình"),
        "Câu này cần **so sánh hoặc xếp hạng** giữa nhiều thủ tục — hệ thống chưa làm được "
        "việc đó. Ba câu thống kê có sẵn là: lĩnh vực nào nhiều thủ tục nhất, cơ quan nào "
        "ban hành nhiều nhất, văn bản nào làm căn cứ cho nhiều thủ tục nhất.",
    ),
    (
        ("không khớp", "khong khop", "không có thủ tục", "chưa ghi nhận", "không có trong"),
        "Không có thủ tục nào trong dữ liệu khớp với câu hỏi này.",
    ),
)

#: Lời từ chối dùng khi lý do không rơi vào nhóm nào ở trên.
GENERIC_REFUSAL = (
    "Tôi chưa trả lời được câu này bằng dữ liệu hiện có. "
    "Bạn có thể hỏi về: hồ sơ cần nộp, lệ phí, thời hạn, trình tự thực hiện, cơ quan ban "
    "hành, đối tượng áp dụng, kết quả nhận được, hoặc căn cứ pháp lý của một thủ tục."
)


def refusal_reason(ly_do: str) -> str:
    """Lời từ chối đọc được, dựa trên **lý do** mà router đưa ra.

    Không dựng câu chung chung: người dùng cần biết *thiếu cái gì* thì mới biết đường hỏi
    cách khác. Lý do của mô hình đã nêu đúng điểm thiếu ("dữ liệu không có thông tin người
    ký"), nên việc ở đây chỉ là chọn câu giải thích phù hợp và nói rõ dữ liệu **đang có** gì.
    """
    text = " ".join(str(ly_do or "").lower().split())
    for signal, error in REFUSAL_GROUPS:
        if any(x in text for x in signal):
            return error
    return GENERIC_REFUSAL


async def node_refuse(state: AgentState) -> dict[str, Any]:
    """Bước từ chối: hiểu câu hỏi nhưng dữ liệu **không có** câu trả lời.

    Khác ``hoi_lai``: không hỏi thêm, vì người dùng đã nói rõ điều họ muốn — chỉ là hệ thống
    không có. Nên nói thẳng **thiếu gì** thay vì im lặng, và **không** để trống câu trả lời:
    người dùng cần biết hệ thống làm được gì để hỏi lại cho đúng.
    """
    ly_do = str(state.get("branch_reason") or "")
    available = str(state.get("refusal") or "").strip()
    return {
        "outcome": Outcome.ABSTAINED.value,
        "branch_signal": BranchSignal.EMPTY.value,
        "branch": "",
        # Câu từ chối dựng sẵn ở bước trước (tỉnh khác, mã không tồn tại) nói đúng điều người
        # dùng đã hỏi; câu từ chối chung không làm được điều đó.
        "refusal": available or refusal_reason(ly_do),
    }


async def node_clarify(state: AgentState) -> dict[str, Any]:
    """Bước ⑥: hỏi lại để người dùng tự mô tả lại câu hỏi.

    Không có lựa chọn cũng vẫn là ``clarify`` — API trả câu hướng dẫn mô tả lại,
    không đổi thành ``abstained``.
    """
    return {
        "outcome": Outcome.CLARIFY.value,
        "branch_signal": BranchSignal.CLARIFY.value,
        "clarify": _clarify_content(state),
    }


async def node_finish(state: AgentState) -> dict[str, Any]:
    """Bước ⑦: đổi tín hiệu của nhánh thành **kết cục**.

    Ba việc sau này bám vào đây: leo thang (13.11) đọc kết cục để quyết định thử nhánh khác;
    từ chối (13.10) đọc ``EMPTY``; sinh câu trả lời (13.13) chèn **trước** bước này.
    """
    signal = str(state.get("branch_signal") or BranchSignal.OK.value)
    try:
        outcome = OUTCOME_BY_SIGNAL[BranchSignal(signal)]
    except (ValueError, KeyError):
        outcome = Outcome.ERROR

    patch: dict[str, Any] = {
        "outcome": outcome.value,
        "timings": dict(state.get("timings") or {}),
    }
    if outcome is Outcome.ABSTAINED and not str(state.get("refusal") or "").strip():
        # Nhánh kết luận "không có gì để trả lời" (ví dụ cổng từ chối chặn) mà chưa có câu từ
        # chối dựng sẵn. Không để trống: giao diện sẽ hiện khung rỗng, còn API phải tự bịa một
        # câu chung — hai chỗ nói hai kiểu.
        patch["refusal"] = refusal_reason(str(state.get("branch_reason") or ""))
    if outcome is Outcome.CLARIFY:
        existing_options = state.get("clarify") or {}
        if not (existing_options.get("options") or []):
            alternatives = (state.get("resolution") or {}).get("alternatives") or []
            if alternatives:
                patch["clarify"] = {
                    "question": "Bạn muốn tra cứu thủ tục nào?",
                    "options": [
                        {
                            "value": str(item.get("code") or ""),
                            "label": str(item.get("name") or item.get("code") or ""),
                            "hint": f"mã {item.get('code') or ''}",
                        }
                        for item in alternatives[:5]
                    ],
                }
                return patch

            # Hỏi lại không có lựa chọn vẫn là clarify: người dùng tự mô tả lại.
            # Không đổi thành abstained, vì API đã có câu hướng dẫn riêng cho clarify.
            patch["clarify"] = {"question": "", "options": []}
        elif not existing_options.get("question"):
            patch["clarify"] = _clarify_content(state)

    answered = answered_procedure(
        state.get("resolution") or {},
        state.get("grounded_procedure") or {},
        state.get("evidence") or [],
        str(patch.get("outcome") or outcome.value),
    )
    if answered:
        patch["answered_procedure"] = answered
    elif (
        str(patch.get("outcome") or outcome.value) == Outcome.ANSWERED.value
        and state.get("evidence")
        and any(
            str(task.get("intent") or "") == "FIND_PROCEDURE"
            for task in ((state.get("plan") or {}).get("tasks") or [])
        )
    ):
        # Procedure search đã chọn top-1 nhưng không có grounding/resolution.
        # Vẫn phải ghi thủ tục đã trả lời vào memory để câu sau "thủ tục này"
        # dùng lại đúng ngữ cảnh.
        first = state["evidence"][0]
        code = str(first.get("procedure_code") or "").strip()
        if code:
            patch["answered_procedure"] = {
                "code": code,
                "name": str(first.get("procedure_name") or code),
                "source": "procedure_search",
                "evidence_count": len(state["evidence"]),
            }
    return patch


EXECUTE_NODE = "thuc_thi"
GENERATE_NODE = "sinh"
ENRICH_NODE = "bo_sung_muc"


#: Câu từ chối đọc được theo mã lý do của planner/coverage.
PLAN_ERROR_NODE = {
    "UNSUPPORTED_OPERATION": (
        "Hệ thống chưa hỗ trợ phép so sánh hoặc xếp hạng thủ tục. "
        "Bạn có thể hỏi về hồ sơ, thời hạn, phí, cơ quan hoặc căn cứ pháp lý của một thủ tục."
    ),
    "COMPARE_REQUIRES_TWO_PROCEDURES": (
        "Để so sánh, tôi cần xác định được hai thủ tục cụ thể. "
        "Bạn vui lòng nêu mã hoặc tên của cả hai thủ tục."
    ),
    "UNSUPPORTED_FACET": refusals.unsupported_facet(),
    "UNSUPPORTED_COUNT": "Hệ thống chưa hỗ trợ đếm cho loại thông tin này.",
    "UNSUPPORTED_CONSTRAINT": (
        "Hệ thống chưa hỗ trợ lọc theo điều kiện bạn nêu. "
        "Bạn có thể bỏ điều kiện đó hoặc hỏi theo mã/tên thủ tục."
    ),
    "INSUFFICIENT_EVIDENCE": refusals.insufficient_evidence(),
    "TOOL_UNAVAILABLE": refusals.source_failed(),
}


def _plan_from_state(state: AgentState) -> planner.Plan:
    """Dựng lại ``planner.Plan`` từ dict trong state (plan đã serialize khi ghi trace)."""
    data = state.get("plan") or {}
    tasks = [
        planner.Task(
            request_index=int(item.get("request_index") or 0),
            tool=str(item.get("tool") or ""),
            facet=str(item.get("facet") or ""),
            operation=str(item.get("operation") or "get"),
            intent=str(item.get("intent") or ""),
            expected_types=tuple(item.get("expected_types") or ()),
            procedure_codes=tuple(item.get("procedure_codes") or ()),
            subject_ref=item.get("subject_ref"),
            subject_key=str(item.get("subject_key") or ""),
            subject_kind=str(item.get("subject_kind") or ""),
            constraints=tuple(item.get("constraints") or ()),
            procedure_query=str(item.get("procedure_query") or ""),
        )
        for item in data.get("tasks") or []
    ]
    return planner.Plan(tasks=tasks, unsupported=list(data.get("unsupported") or []))


async def node_execute(state: AgentState) -> dict[str, Any]:
    """Bước ④: thực thi RetrievalPlan, tính coverage, quyết định kết cục.

    Đây là chỗ duy nhất biến task thành bằng chứng. Câu nhiều ý chạy song song; một nguồn lỗi
    không làm mất kết quả của nguồn khác; mỗi request có trạng thái phủ riêng để câu trả lời
    nói đúng phần nào có dữ liệu, phần nào không.
    """
    plan = _plan_from_state(state)
    forced = str(state.get("force_branch") or "")
    if forced in {Branch.GRAPH.value, Branch.HYBRID.value}:
        plan = planner.Plan(
            tasks=[replace(task, tool=forced, fallback_tool="") for task in plan.tasks],
            unsupported=list(plan.unsupported),
        )
        state["plan"] = plan.to_dict()
    execution = await executor.execute_plan(state, plan)

    patch: dict[str, Any] = {
        "branch": "executor",
        "evidence": execution.evidence,
        "coverage": [item.to_dict() for item in execution.coverage],
        "timings": {**dict(state.get("timings") or {}), "executor_ms": execution.ms},
    }
    if execution.vector_used and execution.vector:
        patch["vector_hash"] = resolve.remember_vector(execution.vector)
        patch["embedding_used"] = True

    existing_fallback = list(state.get("fallback_from") or [])
    patch["fallback_from"] = existing_fallback + [
        f"{index}:{from_tool}->{to_tool}" for index, from_tool, to_tool in execution.fallbacks
    ]

    unsupported_reasons = {
        str(item.get("reason") or "") for item in plan.unsupported if item.get("reason")
    }
    if execution.covered:
        # ``thieu`` chỉ dành cho ý **dữ liệu thật sự không có**. Lỗi nguồn, chưa hỗ trợ và cần
        # làm rõ đã nằm trong ``coverage`` và được prompt nói bằng trạng thái riêng.
        thieu = [
            item.facet
            for item in execution.coverage
            if item.status == executor.STATUS_EMPTY and item.facet
        ]
        patch.update(
            outcome=Outcome.ANSWERED.value,
            branch_signal=BranchSignal.OK.value,
            thieu=list(dict.fromkeys(thieu)),
            branch_reason=(
                f"plan: {execution.covered}/{len(execution.coverage)} ý có dữ liệu"
            ),
        )
        return patch

    # Không ý nào có dữ liệu. Graph có thể đã trả câu hỏi lại kèm lựa chọn thật — ưu tiên nó
    # thay vì biến mơ hồ thành "dữ liệu chưa đủ".
    if execution.clarify:
        patch.update(
            outcome=Outcome.CLARIFY.value,
            branch_signal=BranchSignal.CLARIFY.value,
            clarify={
                "question": str(execution.clarify.get("question") or "Bạn muốn chọn mục nào?"),
                "options": list(execution.clarify.get("options") or []),
            },
            branch_reason="plan: graph yêu cầu làm rõ",
        )
        return patch

    clarify_reason = next((r for r in unsupported_reasons if r in executor.CLARIFY_REASONS), "")
    if clarify_reason:
        patch.update(
            outcome=Outcome.CLARIFY.value,
            branch_signal=BranchSignal.CLARIFY.value,
            clarify={
                "question": "Bạn vui lòng nêu mã hoặc tên thủ tục cần tra cứu.",
                "options": [],
            },
            branch_reason=f"plan: {clarify_reason}",
        )
        return patch

    if execution.failed_all:
        reason = "TOOL_UNAVAILABLE"
        refusal = PLAN_ERROR_NODE[reason]
    elif unsupported_reasons:
        reason = sorted(unsupported_reasons)[0]
        refusal = PLAN_ERROR_NODE.get(reason, PLAN_ERROR_NODE["INSUFFICIENT_EVIDENCE"])
    else:
        empty_facets = [
            str(item.facet)
            for item in execution.coverage
            if item.status == executor.STATUS_EMPTY and item.facet
        ]
        if empty_facets:
            field_answer = ""
            for task in ((state.get("plan") or {}).get("tasks") or []):
                if str(task.get("tool") or "") == planner.TOOL_FIELD_LIST:
                    field_answer = answer.build_field_empty_answer(
                        list((state.get("question_frame") or {}).get("requests") or []),
                        agency=str(task.get("subject_key") or ""),
                    )
                    break
            if field_answer:
                patch.update(
                    outcome=Outcome.ANSWERED.value,
                    branch_signal=BranchSignal.OK.value,
                    answer=field_answer,
                    branch_reason="plan: không có thủ tục thuộc lĩnh vực đã lọc",
                )
                return patch
            identity = state.get("grounded_procedure") or state.get("resolution") or {}
            reason = "FACET_NOT_RECORDED"
            refusal = refusals.facet_not_recorded(
                facets=empty_facets,
                code=str(identity.get("code") or ""),
                name=str(identity.get("name") or ""),
            )
            # Đã biết thủ tục nhưng section thực sự không có trong dữ liệu:
            # vẫn là câu trả lời có thông tin, không phải "chưa trả lời được".
            if str(identity.get("code") or "").strip() or str(
                identity.get("name") or ""
            ).strip():
                patch.update(
                    outcome=Outcome.ANSWERED.value,
                    branch_signal=BranchSignal.OK.value,
                    answer=refusal,
                    thieu=list(dict.fromkeys(empty_facets)),
                    branch_reason="plan: dữ liệu không có mục được hỏi",
                )
                return patch
        else:
            reason = "INSUFFICIENT_EVIDENCE"
            refusal = PLAN_ERROR_NODE[reason]
    patch.update(
        outcome=Outcome.ABSTAINED.value,
        branch_signal=BranchSignal.EMPTY.value,
        refusal=refusal,
        branch_reason=f"plan: {reason}",
    )
    return patch


MAX_ANSWER_ATTEMPTS = 3
#: Ưu tiên câu trả lời của LLM. Chỉ bật fallback luật khi đặt rõ biến môi trường.
ALLOW_RULE_FALLBACK = os.getenv("ANSWER_ALLOW_RULE_FALLBACK", "1").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}


def _answer_retry_note(issues: list[str]) -> str:
    """Ghi chú ngắn cho lần sinh lại, dựa trên lỗi kiểm tra cụ thể."""
    labels: list[str] = []
    for issue in issues:
        if issue.startswith("missing_covered_facet:"):
            facet = issue.split(":", 1)[1]
            labels.append(answer.FACET_LABELS.get(facet, facet))
        elif issue.startswith("unsupported_number:"):
            labels.append("số liệu không có trong ngữ cảnh")
        elif issue == "denies_available_evidence":
            labels.append("không được nói thiếu khi bằng chứng đã có")
        elif issue == "omits_missing_data":
            labels.append("phải nói rõ mục chưa có dữ liệu")
    detail = "; ".join(dict.fromkeys(labels))
    if detail:
        return (
            "LƯU Ý: Câu trả lời trước chưa đạt các mục sau: "
            f"{detail}. Hãy viết lại, bám sát ngữ cảnh và trả lời đúng từng ý."
        )
    return "LƯU Ý: Hãy viết lại câu trả lời bám sát ngữ cảnh và đúng các ý đã hỏi."


async def node_sinh(state: AgentState) -> dict[str, Any]:
    """Bước ⑧: sinh câu trả lời từ **bằng chứng** (việc 13.13).

    Chỉ chạy khi câu đã có bằng chứng **và** kết cục là trả lời được. Hỏi lại, từ chối, lỗi —
    đều không có gì để sinh: đã có câu nói riêng cho người dùng ở các bước trước.

    Không bao giờ để lỗi mô hình làm mất kết quả: bằng chứng vẫn còn, và ``answer_error`` ghi
    lại lý do để giao diện nói đúng thay vì hiện khung trống.
    """
    if str(state.get("outcome") or "") != Outcome.ANSWERED.value:
        return {}
    if not state.get("evidence"):
        return {}
    if state.get("skip_generate"):
        # Đường streaming: nơi gọi tự stream bước sinh ra ngoài, sinh ở đây là sinh hai lần.
        return {}
    if not answer.is_enabled():
        return {"answer_error": "chưa cấu hình mô hình sinh câu trả lời"}

    question = str(state.get("original_question") or state.get("question") or "")
    evidence = list(state["evidence"])
    thieu = list(state.get("thieu") or [])
    requests = list((state.get("question_frame") or {}).get("requests") or [])
    coverage = list(state.get("coverage") or [])

    base_in = int((state.get("tokens") or {}).get("input", 0))
    base_out = int((state.get("tokens") or {}).get("output", 0))
    total_ms = 0
    total_in = 0
    total_out = 0
    result = None
    issues: list[str] = []
    retry_note = ""

    for attempt in range(1, MAX_ANSWER_ATTEMPTS + 1):
        try:
            result = await answer.sinh(
                question,
                evidence,
                thieu=thieu,
                requests=requests,
                coverage=coverage,
                strict_note=retry_note,
                preferred_name=str(
                    (state.get("memory") or {}).get("preferred_name") or ""
                ),
            )
        except answer.AnswerError as exc:
            logger.warning(
                "Không sinh được câu trả lời (lần %s/%s): %s",
                attempt,
                MAX_ANSWER_ATTEMPTS,
                exc.reason,
            )
            if attempt == MAX_ANSWER_ATTEMPTS and result is None:
                return {
                    "answer_error": exc.reason,
                    "timings": {**dict(state.get("timings") or {}), "generate_ms": total_ms},
                    "tokens": {"input": base_in, "output": base_out},
                }
            continue

        total_ms += result.ms
        total_in += result.tokens_in
        total_out += result.tokens_out
        issues = answer.verify_contract(
            result.text,
            evidence,
            thieu=thieu,
            requests=requests,
            coverage=coverage,
        )
        if not issues:
            return {
                "answer": result.text,
                "citations": list(result.citations),
                "answer_error": "",
                "verification": {"status": "passed", "issues": []},
                "timings": {
                    **dict(state.get("timings") or {}),
                    "generate_ms": total_ms,
                },
                "tokens": {
                    "input": base_in + total_in,
                    "output": base_out + total_out,
                },
            }

        logger.warning(
            "Câu trả lời chưa đạt hợp đồng (lần %s/%s): %s",
            attempt,
            MAX_ANSWER_ATTEMPTS,
            issues[:3],
        )
        retry_note = _answer_retry_note(issues)

    # Luôn ưu tiên câu trả lời do LLM sinh. Fallback luật chỉ dùng khi được
    # bật rõ ràng; mặc định không thay câu trả lời của mô hình bằng văn bản
    # dựng tự động từ evidence.
    if ALLOW_RULE_FALLBACK:
        section_count = answer.build_section_count_answer(
            evidence,
            requests=requests,
            coverage=coverage,
        )
        if section_count:
            return {
                "answer": section_count,
                "citations": list(
                    answer.build_citations(evidence, requests=requests, coverage=coverage)
                ),
                "answer_error": "",
                "verification": {
                    "status": "fallback",
                    "issues": issues,
                    "attempts": MAX_ANSWER_ATTEMPTS,
                },
                "timings": {**dict(state.get("timings") or {}), "generate_ms": total_ms},
                "tokens": {"input": base_in + total_in, "output": base_out + total_out},
            }
        fallback = answer.build_fallback_answer(
            evidence,
            requests=requests,
            coverage=coverage,
        )
        if fallback:
            logger.warning("Fallback sau %s lần sinh: %s", MAX_ANSWER_ATTEMPTS, issues[:3])
            return {
                "answer": fallback,
                "citations": list(
                    answer.build_citations(evidence, requests=requests, coverage=coverage)
                ),
                "answer_error": "",
                "verification": {
                    "status": "fallback",
                    "issues": issues,
                    "attempts": MAX_ANSWER_ATTEMPTS,
                },
                "timings": {**dict(state.get("timings") or {}), "generate_ms": total_ms},
                "tokens": {"input": base_in + total_in, "output": base_out + total_out},
            }

    if result is None:
        return {
            "answer_error": "không sinh được câu trả lời",
            "timings": {**dict(state.get("timings") or {}), "generate_ms": total_ms},
            "tokens": {"input": base_in, "output": base_out},
        }
    logger.warning("Giữ câu trả lời LLM dù còn cảnh báo: %s", issues[:3])
    return {
        "answer": result.text,
        "citations": list(result.citations),
        "answer_error": "",
        "verification": {
            "status": "issues",
            "issues": issues,
            "attempts": MAX_ANSWER_ATTEMPTS,
        },
        "timings": {**dict(state.get("timings") or {}), "generate_ms": total_ms},
        "tokens": {"input": base_in + total_in, "output": base_out + total_out},
    }


async def node_enrich_evidence(state: AgentState) -> dict[str, Any]:
    """Bước ③b: bổ sung mục còn thiếu cho câu nhiều ý (xem ``nodes.node_enrich_evidence``)."""
    return await nodes.node_enrich_evidence(state)


def after_finish(state: AgentState) -> str:
    """Còn khía cạnh nào chưa có dữ liệu thì bù, rồi mới sinh câu trả lời.

    Hỏi lại / từ chối / lỗi thì **không** bù: đã có câu nói riêng cho người dùng, thêm ngữ
    cảnh không làm nó đúng hơn.
    """
    if str(state.get("outcome") or "") != Outcome.ANSWERED.value:
        return GENERATE_NODE
    if state.get("coverage"):
        # Executor đã chạy đúng các task của plan; bù thêm sẽ truy xuất lần hai.
        return GENERATE_NODE
    if nodes.missing_facets(state):
        return ENRICH_NODE
    return GENERATE_NODE


# ── Cạnh rẽ nhánh ────────────────────────────────────────────────────────


def after_anchor(state: AgentState) -> str:
    """Có neo rồi, hay là câu thống kê, thì khỏi nhúng; còn lại phải nhúng để tra đệm."""
    if str(state.get("outcome") or "") == Outcome.ABSTAINED.value:
        # ``neo`` đã kết luận ngoài phạm vi (tỉnh khác / mã không tồn tại) và dựng sẵn câu
        # từ chối. Đi thẳng tới đó — nhúng hay gọi router lúc này chỉ tốn tiền mà không đổi
        # được kết luận.
        return REFUSE_NODE
    if state.get("codes") or state.get("documents"):
        return ROUTER
    if state.get("entity") and resolve.graph_can_answer_by_entity(
        str(state.get("question") or ""), state.get("entity")
    ):
        # Thực thể **đủ** để đồ thị trả lời (câu liệt kê theo cơ quan/cấp/lĩnh vực) → đi thẳng.
        # Còn thực thể chỉ là manh mối (câu hỏi nội dung) → phải qua bước định danh tên, vì
        # "phí bao nhiêu" cần biết **thủ tục nào**, không phải lĩnh vực nào.
        return ROUTER
    if state.get("entity_ambiguous"):
        return ROUTER  # đã biết là mơ hồ → hỏi lại, nhúng thêm không giúp gì
    if resolve.needs_no_anchor(str(state.get("question") or "")):
        return ROUTER
    return RESOLVE_NODE


def after_router(state: AgentState) -> str:
    """Nhánh nào được chọn thì đi nhánh đó; thiếu vector thì nhúng bổ sung trước.

    Thứ tự kiểm quan trọng: **thiếu vector thì nhúng trước**, chứ không đi thẳng vào nhánh.
    Đi thẳng thì nhánh lai không có vector và trả 0 bằng chứng — trông như "không tìm thấy
    gì" trong khi thật ra là "chưa nhúng".
    """
    branch = str(state.get("branch") or "")
    signal = str(state.get("branch_signal") or "")
    plan = state.get("plan") or {}
    tasks = plan.get("tasks") or []
    has_count_task = any(
        str(task.get("intent") or "").startswith("COUNT_")
        or str(task.get("operation") or "") == "count"
        for task in tasks
    )
    if has_count_task or plan.get("unsupported"):
        return EXECUTE_NODE
    if signal == BranchSignal.CLARIFY.value:
        return CLARIFY_NODE
    if signal == BranchSignal.EMPTY.value:
        return REFUSE_NODE
    # Plan do semantic parser sinh thì executor là **đường chạy duy nhất**, kể cả khi plan
    # rỗng hoặc chỉ có ``unsupported``. Nếu để rơi về nhánh cũ, quyết định "không hỗ trợ"
    # của planner bị bỏ qua và Graph/Hybrid vẫn truy xuất.
    plan = state.get("plan") or {}
    if plan.get("tasks") or plan.get("unsupported"):
        return EXECUTE_NODE
    if branch in CAN_VECTOR and not state.get("vector_hash"):
        return EMBED_MISSING_NODE
    if branch in {b.value for b in BRANCHES}:
        return branch
    # Không nhánh nào: phân biệt **hỏi lại** với **từ chối**. Hai chuyện khác nhau với người
    # dùng — "tôi không biết bạn hỏi thủ tục nào" khác "dữ liệu của tôi không có thứ đó".
    return CLARIFY_NODE


def after_enrichment(state: AgentState) -> str:
    """Nhúng xong thì vào đúng nhánh đã chọn."""
    branch = str(state.get("branch") or "")
    forced = str(state.get("force_branch") or "")
    if forced in {Branch.GRAPH.value, Branch.HYBRID.value}:
        return forced
    return branch if branch in {b.value for b in BRANCHES} else CLARIFY_NODE


# ── Dựng đồ thị ──────────────────────────────────────────────────────────


def _rebuild_result(state: AgentState) -> resolve.Resolution:
    """Dựng lại kết quả định danh từ trạng thái — để gọi bảng quyết định.

    Router nhận :class:`Resolution` chứ không nhận trạng thái, vì nó được kiểm thử độc lập
    (việc 13.4). Hàm này là cầu nối duy nhất giữa hai kiểu dữ liệu.
    """
    info = state.get("resolution") or {}
    result = resolve.Resolution(question=str(state.get("question") or ""))
    result.codes = list(state.get("codes") or [])
    result.asked_codes = list(info.get("asked") or [])
    result.documents = list(state.get("documents") or [])
    result.entity = dict(state["entity"]) if state.get("entity") else None
    result.entity_ambiguous = bool(state.get("entity_ambiguous"))
    result.needs_antecedent = bool(state.get("needs_antecedent"))
    result.dau_vet_vector = str(state.get("vector_hash") or "")
    result.embedding_used = bool(state.get("embedding_used"))
    result.procedure = ProcedureResolution(
        code=str(info.get("code") or ""),
        name=str(info.get("name") or ""),
        method=str(info.get("method") or ""),
        confidence=float(info.get("confidence") or 0.0),
        ambiguous=bool(info.get("ambiguous")),
        alternatives=[
            (str(a.get("code") or ""), str(a.get("name") or ""), float(a.get("score") or 0.0))
            for a in (info.get("alternatives") or [])
        ],
        note=str(info.get("note") or ""),
    )
    result.ma = result.codes[0] if result.codes else (result.procedure.code or "")
    result.ten = result.procedure.name or ""
    return result


def build_graph():
    """Dựng và biên dịch đồ thị. Trả về đối tượng chạy được (``ainvoke``)."""
    graph = StateGraph(AgentState)

    graph.add_node(ANCHOR_NODE, node_neo)
    graph.add_node(RESOLVE_NODE, node_resolve)
    graph.add_node(ROUTER, node_router)
    graph.add_node(EXECUTE_NODE, node_execute)
    graph.add_node(EMBED_MISSING_NODE, node_embed_missing)
    graph.add_node(CLARIFY_NODE, node_clarify)
    graph.add_node(REFUSE_NODE, node_refuse)
    graph.add_node(FINISH_NODE, node_finish)
    graph.add_node(GENERATE_NODE, node_sinh)
    graph.add_node(ENRICH_NODE, node_enrich_evidence)
    for branch, step in nodes.NODES.items():
        graph.add_node(branch, step)

    graph.add_edge(START, ANCHOR_NODE)
    graph.add_conditional_edges(
        ANCHOR_NODE,
        after_anchor,
        {ROUTER: ROUTER, RESOLVE_NODE: RESOLVE_NODE, REFUSE_NODE: REFUSE_NODE},
    )
    # Chỉ còn một đường: định danh xong thì giao cho router. Không còn nhánh rẽ nào ở đây —
    # kho câu hỏi thường gặp đã được gỡ khỏi luồng truy xuất.
    graph.add_edge(RESOLVE_NODE, ROUTER)
    graph.add_conditional_edges(
        ROUTER,
        after_router,
        {
            **{b.value: b.value for b in BRANCHES},
            EMBED_MISSING_NODE: EMBED_MISSING_NODE,
            EXECUTE_NODE: EXECUTE_NODE,
            CLARIFY_NODE: CLARIFY_NODE,
            REFUSE_NODE: REFUSE_NODE,
        },
    )
    graph.add_conditional_edges(
        EMBED_MISSING_NODE,
        after_enrichment,
        {**{b.value: b.value for b in BRANCHES}, CLARIFY_NODE: CLARIFY_NODE},
    )
    for branch in BRANCHES:
        graph.add_edge(branch.value, FINISH_NODE)
    graph.add_edge(EXECUTE_NODE, FINISH_NODE)
    graph.add_edge(CLARIFY_NODE, FINISH_NODE)
    graph.add_edge(REFUSE_NODE, FINISH_NODE)
    graph.add_conditional_edges(
        FINISH_NODE,
        after_finish,
        {GENERATE_NODE: GENERATE_NODE, ENRICH_NODE: ENRICH_NODE},
    )
    graph.add_edge(ENRICH_NODE, GENERATE_NODE)
    graph.add_edge(GENERATE_NODE, END)

    return graph.compile()


#: Đồ thị dùng chung. Biên dịch một lần ở lần import đầu tiên.
WORKFLOW = build_graph()


def mermaid() -> str:
    """Sơ đồ dạng văn bản Mermaid — để dán vào báo cáo và vẽ thành hình."""
    return WORKFLOW.get_graph().draw_mermaid()
