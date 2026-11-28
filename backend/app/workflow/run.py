"""**Lối vào duy nhất** của luồng trả lời — mọi thứ bên ngoài chỉ gọi hàm ở đây.

## Vì sao phải có đúng một lối vào

Trước việc này, ba nơi cùng dựng câu trả lời: trang admin gọi lẻ từng động cơ, ``api/chat.py``
chưa có gì, và bảng thử truy xuất có thứ tự tầng riêng. Ba nơi dựng ba kiểu kết quả là nguồn
gốc của loại lỗi đã gặp ba lần ở giao diện: *backend trả thiếu trường, React vỡ trang trắng*.

Từ nay: ``ask()`` gọi đồ thị, trả **một** kiểu kết quả, và ghi **một** dòng vết.

## Mốc 1 trả về cái gì

Mốc này **chưa có bước sinh câu trả lời** (việc 13.13) và **chưa có bước kiểm chứng**
(việc 13.14). Nên kết quả là **bằng chứng đã tìm được**, không phải câu văn trả lời người dân:

* ``outcome = answered`` nghĩa là *"tìm được bằng chứng"*, **không** phải *"đã có câu trả lời"*;
* ``evidence`` là danh sách mục đã textẩn hoá, mỗi mục có ``kind`` cho biết nó thuộc loại gì;
* ``clarify`` có nội dung khi phải hỏi lại;
* ``timings`` cho biết thời gian từng chặng.

``summarize()`` in ra bản đọc được, và nói rõ **chưa sinh câu trả lời** — để không ai đọc nhầm
bằng chứng thành câu trả lời.

## Ghi vết một dòng

Mỗi câu đúng một dòng, đủ để trả lời "câu này đi nhánh nào, vì sao, mất bao lâu, tốn bao nhiêu
lần nhúng" mà không cần mở trình gỡ lỗi. Đây cũng là dữ liệu thô cho báo cáo ở việc 13.18.
"""

from __future__ import annotations

import logging
import time
import traceback
from dataclasses import dataclass
from typing import Any

from backend.app.memory.types import SessionMemory
from backend.app.workflow import trace_log
from backend.app.workflow.graph import WORKFLOW
from backend.app.workflow.state import AgentState, Outcome, new_state

logger = logging.getLogger("backend.app.workflow")

#: Độ dài tối đa của phần câu hỏi và lý do trong dòng vết. Dòng vết phải **một dòng**;
#: câu hỏi dài 800 ký tự sẽ làm dòng vết thành một khối không đọc được.
MAX_LOG_CHARS = 80


@dataclass(slots=True)
class RunResult:
    """Kết quả một lượt hỏi, kèm trạng thái đầy đủ để gỡ lỗi."""

    question: str
    state: AgentState
    #: Tổng thời gian của cả lượt (không chỉ phần truy xuất).
    ms: int = 0
    #: Trạng thái có đi qua đồ thị hay không. ``False`` = lỗi trước khi chạy.
    ran: bool = True

    # ── đọc nhanh, không phải chọc vào ``state`` ────────────────────────

    @property
    def branch(self) -> str:
        return str(self.state.get("branch") or "")

    @property
    def signal(self) -> str:
        return str(self.state.get("branch_signal") or "")

    @property
    def outcome(self) -> str:
        return str(self.state.get("outcome") or "")

    @property
    def reason(self) -> str:
        return str(self.state.get("branch_reason") or "")

    @property
    def evidence(self) -> list[dict[str, Any]]:
        return list(self.state.get("evidence") or [])

    @property
    def citations(self) -> list[dict[str, str]]:
        """Nguồn của câu trả lời.

        Lấy từ trạng thái khi bước sinh đã dựng; nếu **chưa sinh** (đường streaming chạy đồ thị
        với ``generate=False``) thì dựng từ **bằng chứng** — nguồn là thứ thuộc về bằng chứng,
        không phải thứ chỉ tồn tại sau khi sinh.
        """
        available = list(self.state.get("citations") or [])
        if available:
            return available
        evidence = list(self.state.get("evidence") or [])
        if not evidence:
            return []
        from backend.app.workflow import answer as sinh

        frame = dict(self.state.get("question_frame") or {})
        return [
            dict(item)
            for item in sinh.build_citations(
                evidence,
                requests=list(frame.get("requests") or []),
                coverage=list(self.state.get("coverage") or []),
            )
        ]

    @property
    def answer(self) -> str:
        """Câu trả lời đã sinh (rỗng nếu chưa)."""
        return str(self.state.get("answer") or "")

    @property
    def clarify(self) -> dict[str, Any]:
        return dict(self.state.get("clarify") or {})

    @property
    def timings(self) -> dict[str, int]:
        return dict(self.state.get("timings") or {})

    @property
    def answerable(self) -> bool:
        """Có bằng chứng để bước sinh câu trả lời dùng được hay không."""
        return self.outcome == Outcome.ANSWERED.value and bool(self.evidence)

    def to_dict(self) -> dict[str, Any]:
        """Dạng gửi ra ngoài (API, CLI, trang kiểm thử).

        Chỉ gồm thứ người đọc cần; **không** đổ toàn bộ trạng thái ra — trạng thái có những
        trường chỉ dùng nội bộ và sẽ đổi khi làm mốc 2.
        """
        return {
            "question": self.question,
            "branch": self.branch,
            "branch_signal": self.signal,
            "outcome": self.outcome,
            "branch_reason": self.reason,
            "router_source": str(self.state.get("router_source") or ""),
            #: Nếu phải rơi về luật thì vì sao. ``""`` = mô hình tự quyết định.
            "router_fallback_reason": str(self.state.get("router_fallback_reason") or ""),
            "question_frame": dict(self.state.get("question_frame") or {}),
            #: Grounding từng mention + plan tất định: cần để giải thích **vì sao** một task
            #: tồn tại, và để chẩn đoán khi coverage thiếu ở giai đoạn 5.
            "groundings": list(self.state.get("groundings") or []),
            "plan": dict(self.state.get("plan") or {}),
            "coverage": list(self.state.get("coverage") or []),
            "plan_class": str(self.state.get("plan_class") or ""),
            "plan_class_reason": str(self.state.get("plan_class_reason") or ""),
            "request_plan_class": list(self.state.get("request_plan_class") or []),
            "verification": dict(self.state.get("verification") or {}),
            "tokens": dict(self.state.get("tokens") or {}),
            "embedding_used": bool(self.state.get("embedding_used")),
            "evidence": self.evidence,
            "clarify": self.clarify,
            #: Lời từ chối đọc được, chỉ có khi kết cục là "không trả lời được".
            "refusal": str(self.state.get("refusal") or ""),
            "gate": dict(self.state.get("gate") or {}),
            "codes": list(self.state.get("codes") or []),
            #: Câu hỏi tách thành các ý (router trả), và các ý **không có dữ liệu** (mã tính).
            "parts": list(self.state.get("parts") or []),
            "subjects": list(self.state.get("subjects") or []),
            "thieu": list(self.state.get("thieu") or []),
            "documents": list(self.state.get("documents") or []),
            "entity": self.state.get("entity"),
            "resolution": dict(self.state.get("resolution") or {}),
            "candidate_procedures": list(
                self.state.get("candidate_procedures") or []
            ),
            "grounded_procedure": dict(
                self.state.get("grounded_procedure") or {}
            ),
            "answered_procedure": dict(
                self.state.get("answered_procedure") or {}
            ),
            "grounding_ms": int((self.state.get("timings") or {}).get("grounding_ms") or 0),
            "error": str(self.state.get("error") or ""),
            "timings": self.timings,
            "ms": self.ms,
            "answerable": self.answerable,
            #: Câu trả lời cho người dân, sinh từ bằng chứng (13.13). Rỗng = chưa sinh được.
            "answer": str(self.state.get("answer") or ""),
            #: Vì sao không sinh được câu trả lời — chỉ có khi ``answer`` rỗng mà vẫn có bằng chứng.
            "answer_error": str(self.state.get("answer_error") or ""),
            #: Nguồn ứng với ``[1]``, ``[2]``… **trong** câu trả lời, cùng thứ tự.
            "citations": self.citations,
            #: Có câu trả lời thật hay chưa. Giao diện dựa vào cờ này, không đoán theo độ dài.
            "has_answer": bool(str(self.state.get("answer") or "").strip()),
            #: Snapshot gọn cho trace_log; API không dùng các trường này để hiển thị.
            "trace": {
                "original_question": str(
                    self.state.get("original_question") or self.question
                ),
                "retrieval_question": str(
                    self.state.get("retrieval_question") or self.question
                ),
                "rewrite": dict(self.state.get("rewrite") or {}),
                "memory": dict(self.state.get("memory") or {}),
                "candidate_procedures": list(
                    self.state.get("candidate_procedures") or []
                ),
                "grounded_procedure": dict(
                    self.state.get("grounded_procedure") or {}
                ),
                "answered_procedure": dict(
                    self.state.get("answered_procedure") or {}
                ),
            },
        }


async def ask(
    question: str,
    *,
    original_question: str | None = None,
    memory_anchor: dict[str, Any] | None = None,
    rewrite: dict[str, Any] | None = None,
    turn_index: int = 1,
    generate: bool = True,
    log_trace: bool = True,
    source: str = "api",
    memory: SessionMemory | None = None,
    force_branch: str = "",
) -> RunResult:
    """Chạy một câu hỏi trọn luồng. Đây là hàm **duy nhất** bên ngoài được gọi.

    Không nuốt lỗi: đồ thị đã được thiết kế để mọi bước tự bắt lỗi và báo tín hiệu, nên lỗi
    thoát ra tới đây là lỗi **của chính đồ thị** — cần thấy, không cần giấu.
    """
    started_at = time.perf_counter()
    state = new_state(question, turn_index=turn_index)
    state["original_question"] = original_question or question
    state["retrieval_question"] = question
    state["memory_anchor"] = dict(memory_anchor or {})
    state["rewrite"] = dict(rewrite or {})
    state["memory"] = memory.to_dict() if memory is not None else {}
    state["skip_generate"] = not generate
    state["force_branch"] = force_branch

    try:
        workflow_result = await WORKFLOW.ainvoke(state)
    except Exception:
        logger.exception("Luồng xử lý ném ngoại lệ: %s", _shorten(question))
        details = traceback.format_exc()
        result = RunResult(
            question=question,
            state={**state, "outcome": Outcome.ERROR.value},
            ms=int((time.perf_counter() - started_at) * 1000),
            ran=False,
        )
        logger.info(_trace(result))
        if log_trace:
            trace_log.append(
                result, source=source, phase="error", error_detail=details
            )
        return result

    result = RunResult(
        question=question,
        state=workflow_result,  # type: ignore[arg-type]
        ms=int((time.perf_counter() - started_at) * 1000),
    )
    logger.info(_trace(result))
    if log_trace:
        trace_log.append(result, source=source)
    return result


def _shorten(text: str, limit: int = MAX_LOG_CHARS) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _trace(result: RunResult) -> str:
    """Một dòng, dạng ``khoá=giá_trị`` — đọc bằng mắt và bằng máy đều được.

    Không có lý do chọn nhánh ở đây. Người đọc cần biết **câu này đi đâu, ra gì, mất bao
    lâu**; còn "vì sao" là chuyện của người gỡ lỗi, ghi riêng ở mức ``DEBUG`` để không làm
    nhiễu dòng vết của mỗi câu.
    """
    if result.reason:
        logger.debug("Lý do định tuyến: %s", result.reason)
    return (
        f'workflow q="{_shorten(result.question)}" '
        f"branch={result.branch or '-'} "
        f"signal={result.signal or '-'} "
        f"outcome={result.outcome or '-'} "
        f"ev={len(result.evidence)} "
        f"nhung={int(bool(result.state.get('embedding_used')))} "
        f"total_ms={result.ms} "
        f"branch_ms={result.timings.get('branch_ms', 0)}"
    )


# ── Bản đọc được cho người dùng CLI ──────────────────────────────────────

#: Nhãn loại bằng chứng — dùng **tên nguồn dữ liệu** để đồng nhất với nhánh.
BRANCH_LABELS = {
    "fact": "PostgreSQL",
    "graph": "Neo4j",
    "chunk": "Hybrid",
    "section": "PostgreSQL",
}

#: Nhãn nhánh — cũng dùng tên nguồn để người đọc không phải nhớ hai bộ tên.
ROUTE_LABELS = {
    "fact_lookup": "PostgreSQL",
    "graph": "Neo4j",
    "hybrid": "Hybrid",
    "": "Không có nguồn truy xuất",
}

#: Nhãn kết cục.
OUTCOME_LABELS = {
    "answered": "Tìm được bằng chứng",
    "clarify": "Cần hỏi lại",
    "need_identity": "Cần biết thủ tục nào",
    "abstained": "Không trả lời được",
    "error": "Lỗi",
}


def summarize(result: RunResult, *, evidence_limit: int = 3) -> str:
    """Bản đọc được của một lượt — dùng cho CLI và cho trang kiểm thử.

    Cố ý **ngắn**: chỉ câu hỏi, nguồn đã trả lời, kết cục, thời gian, và ngữ cảnh tìm được.
    Lý do chọn nhánh và mã tín hiệu nội bộ **không** in ở đây — chúng nằm trong dòng vết
    ``workflow q=... why="..."``, là chỗ để gỡ lỗi. Bản in cho người đọc không phải bản gỡ lỗi.
    """
    item_count = len(result.evidence)
    lines: list[str] = [
        f"Câu hỏi : {result.question}",
        f"Nguồn   : {ROUTE_LABELS.get(result.branch, result.branch)}",
        f"Kết cục : {OUTCOME_LABELS.get(result.outcome, result.outcome)}",
        f"Thời gian: {result.ms} ms  ·  ngữ cảnh: {item_count} mục",
    ]

    procedure_code = (result.state.get("resolution") or {}).get("code") or ""
    if result.state.get("codes"):
        lines.append(f"Mã thủ tục: {', '.join(result.state['codes'])}")
    elif procedure_code:
        name = (result.state.get("resolution") or {}).get("name") or ""
        lines.append(f"Thủ tục  : {procedure_code}" + (f" — {name}" if name else ""))

    if result.answer:
        lines.append("")
        lines.append("Trả lời:")
        lines.extend(f"  {sentence}" for sentence in result.answer.splitlines())
    elif result.state.get("answer_error"):
        lines.append("")
        lines.append(f"(chưa sinh được câu trả lời: {result.state['answer_error']})")

    if result.state.get("refusal"):
        lines.append("")
        lines.append(f"🚫 {result.state['refusal']}")

    if result.clarify.get("question"):
        lines.append("")
        lines.append(f"❓ {result.clarify['question']}")
        for option in result.clarify.get("options") or []:
            lines.append(f"   · {option.get('label')} ({option.get('value')})")

    if result.state.get("error"):
        lines.append(f"⚠️  {result.state['error']}")

    if not result.evidence:
        lines.append("")
        lines.append("(không có bằng chứng nào)")
        return "\n".join(lines)

    lines.append("")
    visible_count = min(evidence_limit, len(result.evidence))
    lines.append(f"Bằng chứng ({len(result.evidence)} mục, hiện {visible_count}):")
    for index, item in enumerate(result.evidence[:evidence_limit], start=1):
        kind = BRANCH_LABELS.get(str(item.get("kind")), str(item.get("kind")))
        part = (
            f" [phần {item['part_index']}: {item.get('part_title')}]"
            if item.get("part_index")
            else ""
        )
        title = item.get("title") or ""
        lines.append(f"  {index}. ({kind}){part} {title}")
        content = " ".join(str(item.get("content") or "").split())
        if content:
            lines.append(f"     {content[:220]}{'…' if len(content) > 220 else ''}")
    if len(result.evidence) > evidence_limit:
        lines.append(f"  … còn {len(result.evidence) - evidence_limit} mục nữa")

    lines.append("")
    if not result.answer:
        lines.append("— Phần trên là BẰNG CHỨNG tìm được.")
    return "\n".join(lines)


__all__ = ["RunResult", "ask", "summarize", "ROUTE_LABELS", "OUTCOME_LABELS", "BRANCH_LABELS"]
