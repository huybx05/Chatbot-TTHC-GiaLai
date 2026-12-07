"""Phase 4 — deterministic retrieval planner.

The planner receives a ``QuestionFrame`` plus its groundings and produces concrete retrieval
tasks. It is **code only**: no LLM call, no database query, no SQL/Cypher text.

Capability is a closed matrix. A facet is planned only when a template exists and the evidence
returns a column that identifies the exact thing asked for:

```text
facet                 intent                     expected node types
issuing_agency        AGENCY                     BAN_HANH_BOI
implementing_agency   AGENCY                     CO_THAM_QUYEN
coordinating_agency   AGENCY                     PHOI_HOP
authorized_agency     AGENCY                     DUOC_UY_QUYEN
administrative_level  CLASSIFY                   CAP_THUC_HIEN
field                 CLASSIFY                   LINH_VUC
domain_group          CLASSIFY                   DOMAIN_GROUP
status                CLASSIFY                   TRANG_THAI
target_audience       AUDIENCE                   (one relation, no filter needed)
legal_basis           LEGAL_BASIS_OF_PROCEDURE   (document rows)
```

For list/count without a procedure code the planner selects the reverse templates
(``PROCEDURES_BY_AGENCY/FIELD/LEVEL/GROUP``). Anything outside the matrix is ``unsupported``;
the planner never falls back to keyword classification.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from backend.app.rag.graph_capabilities import (
    ENTITY_TO_FACET,
    FORWARD_CAPABILITY,
    REVERSE_CAPABILITY,
    Capability,
)
from backend.app.rag.grounding import SubjectGrounding
from backend.app.text_norm import strip_accents
from backend.app.workflow.question_frame import Facet, QuestionScope, RequestOperation

if TYPE_CHECKING:  # pragma: no cover - typing only
    from backend.app.workflow.question_frame import QuestionFrame

logger = logging.getLogger(__name__)

TOOL_SECTION = "section_lookup"
TOOL_GRAPH = "graph"
TOOL_HYBRID = "hybrid"
TOOL_FACT = "fact_lookup"
TOOL_PROCEDURE_SEARCH = "procedure_search"
TOOL_FIELD_LIST = "field_list"

SECTION_FACETS = frozenset(
    {
        Facet.REQUIRED_DOCUMENTS.value,
        Facet.NOTES.value,
        Facet.STEPS.value,
        Facet.SUBMISSION_METHOD.value,
        Facet.RECEIVING_AGENCY.value,
        Facet.PROCESSING_TIME.value,
        Facet.FEE.value,
        Facet.RESULT.value,
        Facet.RESULT_DELIVERY.value,
        Facet.REQUIREMENTS.value,
    }
)

AGGREGATE_OPERATIONS = frozenset({RequestOperation.LIST.value, RequestOperation.COUNT.value})
UNSUPPORTED_OPERATIONS = frozenset({RequestOperation.RANK.value})
UNSUPPORTED_FACETS = frozenset({Facet.UNKNOWN.value})

#: Facet của yêu cầu đầu có thể mở đường cho yêu cầu sau hỏi số lượng của chính
#: cơ quan vừa xác định ("thủ tục X do cơ quan nào ban hành và cơ quan đó có bao
#: nhiêu thủ tục"). Đây là quan hệ giữa hai facet, không phải danh sách từ khoá.
AGENCY_FACETS = frozenset(
    {
        Facet.ISSUING_AGENCY.value,
        Facet.IMPLEMENTING_AGENCY.value,
        Facet.COORDINATING_AGENCY.value,
        Facet.AUTHORIZED_AGENCY.value,
    }
)

#: Facets whose subject is the child and whose useful traversal is child → parent.
#: A procedure code is still present (the child code), but the forward template would
#: answer the wrong question, so the planner must choose the reverse capability.
REVERSE_ONLY_FACETS = frozenset({Facet.PARENT_INTERLINKED.value})

#: Các facet đơn giản đã có trong chunk/section của thủ tục. Khi đã biết mã
#: thủ tục, Hybrid trả lời được và không cần duyệt đồ thị. Graph chỉ giữ các
#: facet quan hệ/tổng hợp thật sự cần duyệt cạnh hoặc đếm.
FACT_FIRST_FACETS = frozenset(
    {
        Facet.ISSUING_AGENCY.value,
        Facet.IMPLEMENTING_AGENCY.value,
        Facet.COORDINATING_AGENCY.value,
        Facet.AUTHORIZED_AGENCY.value,
        Facet.ADMINISTRATIVE_LEVEL.value,
    }
)

HYBRID_FIRST_FACETS = frozenset(
    {
        Facet.FIELD.value,
        Facet.DOMAIN_GROUP.value,
        Facet.STATUS.value,
        Facet.TARGET_AUDIENCE.value,
        Facet.RESULT.value,
        Facet.LEGAL_BASIS.value,
    }
)

#: Facet chỉ Graph xử lý: cấu trúc thành phần/cha-con/quan hệ.
GRAPH_ONLY_FACETS = frozenset(
    {
        Facet.COMPONENTS.value,
        Facet.PROCEDURE_RELATIONS.value,
        Facet.RELATED_PROCEDURES.value,
        Facet.PARENT_INTERLINKED.value,
    }
)

#: Các facet metadata không có ``section_type`` riêng trong bảng chunk. Khi dùng
#: Hybrid, không lọc theo section_type vì dữ liệu nằm trong GENERAL_INFO/METADATA;
#: vẫn neo theo mã thủ tục đã xác thực.
HYBRID_METADATA_FACETS = frozenset(
    {
        Facet.ISSUING_AGENCY.value,
        Facet.IMPLEMENTING_AGENCY.value,
        Facet.COORDINATING_AGENCY.value,
        Facet.AUTHORIZED_AGENCY.value,
        Facet.ADMINISTRATIVE_LEVEL.value,
        Facet.FIELD.value,
        Facet.DOMAIN_GROUP.value,
        Facet.STATUS.value,
        Facet.TARGET_AUDIENCE.value,
    }
)

#: Constraints the reverse Graph templates can filter on (``Shape.filter_param``).
REVERSE_CONSTRAINTS = frozenset({"agency", "field", "administrative_level", "domain_group"})
PROCEDURE_SEARCH_CONSTRAINTS = frozenset({"agency"})

REASON_UNSUPPORTED_OPERATION = "UNSUPPORTED_OPERATION"
REASON_UNSUPPORTED_FACET = "UNSUPPORTED_FACET"
REASON_UNSUPPORTED_COUNT = "UNSUPPORTED_COUNT"
REASON_UNSUPPORTED_CONSTRAINT = "UNSUPPORTED_CONSTRAINT"
REASON_MISSING_SUBJECT = "MISSING_SUBJECT"
REASON_AMBIGUOUS_SUBJECT = "AMBIGUOUS_SUBJECT"
REASON_UNRESOLVED_SUBJECT = "UNRESOLVED_SUBJECT"
REASON_CONTEXT_REQUIRED = "CONTEXT_REQUIRED"
REASON_COMPARE_REQUIRES_TWO_PROCEDURES = "COMPARE_REQUIRES_TWO_PROCEDURES"


@dataclass(slots=True)
class Task:
    """One retrieval action for one request."""

    request_index: int
    tool: str
    facet: str
    operation: str
    intent: str = ""
    expected_types: tuple[str, ...] = ()
    procedure_codes: tuple[str, ...] = ()
    subject_ref: int | None = None
    #: Văn bản/quyết định đã grounding, dùng cho template ngược không phải thủ tục.
    subject_key: str = ""
    subject_kind: str = ""
    constraints: tuple[dict[str, str], ...] = ()
    #: Mô tả nghiệp vụ cần tìm thủ tục (không phải tên/mã đã biết).
    procedure_query: str = ""
    #: Tool chạy một lần nếu tool chính trả rỗng. Rỗng = không fallback.
    fallback_tool: str = ""
    reason: str = ""
    merged_from: list[int] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "request_index": self.request_index,
            "tool": self.tool,
            "facet": self.facet,
            "operation": self.operation,
            "procedure_codes": list(self.procedure_codes),
        }
        if self.intent:
            data["intent"] = self.intent
        if self.expected_types:
            data["expected_types"] = list(self.expected_types)
        if self.subject_ref is not None:
            data["subject_ref"] = self.subject_ref
        if self.subject_key:
            data["subject_key"] = self.subject_key
        if self.subject_kind:
            data["subject_kind"] = self.subject_kind
        if self.constraints:
            data["constraints"] = list(self.constraints)
        if self.procedure_query:
            data["procedure_query"] = self.procedure_query
        if self.reason:
            data["reason"] = self.reason
        if self.merged_from:
            data["merged_from"] = list(self.merged_from)
        return data


@dataclass(slots=True)
class Plan:
    tasks: list[Task] = field(default_factory=list)
    unsupported: list[dict[str, Any]] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not self.tasks

    def to_dict(self) -> dict[str, Any]:
        return {
            "tasks": [task.to_dict() for task in self.tasks],
            "unsupported": list(self.unsupported),
        }


def _blocked_reason(status: str) -> str:
    if status == "ambiguous":
        return REASON_AMBIGUOUS_SUBJECT
    if status == "context_required":
        return REASON_CONTEXT_REQUIRED
    return REASON_UNRESOLVED_SUBJECT


def _subject_for(
    request: dict[str, Any], by_index: dict[int, SubjectGrounding]
) -> tuple[tuple[str, ...], str, str, str]:
    """Return ``(codes, blocked_reason, subject_key, subject_kind)``."""
    ref = request.get("subject_ref")
    if ref is None:
        return (), "", "", ""
    item = by_index.get(int(ref))
    if item is None:
        return (), REASON_MISSING_SUBJECT, "", ""
    if item.status != "resolved":
        return (), _blocked_reason(item.status), "", ""
    if item.type == "procedure":
        return ((item.code,) if item.code else ()), "", "", ""
    if item.type in {"document", "decision"} and item.code:
        kind = "decision" if item.type == "decision" else str(item.method or "vocabulary")
        return (), "", str(item.code), kind
    return (), "", "", ""


def _normalize_constraints(request: dict[str, Any]) -> tuple[dict[str, str], ...]:
    rows: list[dict[str, str]] = []
    for item in request.get("constraints") or []:
        kind = str(item.get("type") or "").strip()
        text = " ".join(str(item.get("text") or "").split())
        if kind or text:
            rows.append({"type": kind, "text": text})
    return tuple(rows)


def _constraints_allowed(
    constraints: tuple[dict[str, str], ...], *, tool: str, intent: str
) -> bool:
    """Only reverse graph templates can filter, and only on known parameters."""
    if not constraints:
        return True
    if tool == TOOL_PROCEDURE_SEARCH:
        return all(item["type"] in PROCEDURE_SEARCH_CONSTRAINTS for item in constraints)
    if tool == TOOL_FIELD_LIST:
        return all(item["type"] == "field" for item in constraints)
    if tool != TOOL_GRAPH or not intent.startswith("PROCEDURES_BY_"):
        return False
    return all(item["type"] in REVERSE_CONSTRAINTS for item in constraints)


def _choose_tool(
    facet: str,
    operation: str,
    codes: tuple[str, ...],
    subject_key: str = "",
    subject_kind: str = "",
) -> tuple[str, str, tuple[str, ...], str]:
    """Return ``(tool, intent, expected_types, reason)``. Non-empty reason = unsupported."""
    if operation in UNSUPPORTED_OPERATIONS:
        return "", "", (), REASON_UNSUPPORTED_OPERATION

    if facet == Facet.RELATED_PROCEDURES.value and subject_key:
        if subject_kind == "decision":
            return TOOL_GRAPH, "PROCEDURES_BY_DECISION", (), ""
        if subject_kind == "vocabulary":
            return TOOL_GRAPH, "PROCEDURES_BY_DOCUMENT", (), ""

    if facet in UNSUPPORTED_FACETS:
        return "", "", (), REASON_UNSUPPORTED_FACET

    # Metadata có sẵn trong PostgreSQL: tra đúng cột, không cần Graph/Hybrid.
    if (
        codes
        and facet in FACT_FIRST_FACETS
        and operation not in AGGREGATE_OPERATIONS
    ):
        return TOOL_FACT, "", (), ""

    # Câu hỏi một trường đơn giản của một thủ tục đã có mã: chunk/section có
    # dữ liệu, nên ưu tiên Hybrid. Đếm/liệt kê ngược vẫn đi Graph bên dưới.
    if (
        codes
        and facet in HYBRID_FIRST_FACETS
        and operation not in AGGREGATE_OPERATIONS
    ):
        return TOOL_HYBRID, "", (), ""

    if facet in FORWARD_CAPABILITY or facet in REVERSE_CAPABILITY:
        if (
            operation == RequestOperation.COUNT.value
            and not codes
            and facet in {
                Facet.ISSUING_AGENCY.value,
                Facet.IMPLEMENTING_AGENCY.value,
                Facet.COORDINATING_AGENCY.value,
                Facet.AUTHORIZED_AGENCY.value,
                Facet.ADMINISTRATIVE_LEVEL.value,
                Facet.FIELD.value,
            }
        ):
            count_intent = {
                Facet.ISSUING_AGENCY.value: "COUNT_BY_AGENCY",
                Facet.IMPLEMENTING_AGENCY.value: "COUNT_BY_AGENCY",
                Facet.COORDINATING_AGENCY.value: "COUNT_BY_AGENCY",
                Facet.AUTHORIZED_AGENCY.value: "COUNT_BY_AGENCY",
                Facet.ADMINISTRATIVE_LEVEL.value: "COUNT_BY_LEVEL",
                Facet.FIELD.value: "COUNT_BY_FIELD",
            }[facet]
            return TOOL_GRAPH, count_intent, (), ""
        if facet in REVERSE_ONLY_FACETS:
            level = REVERSE_CAPABILITY.get(facet)
        else:
            # With a code the forward template answers "what is X of this procedure";
            # without one the reverse template starts from an entity.
            level = FORWARD_CAPABILITY.get(facet) if codes else REVERSE_CAPABILITY.get(facet)
        if level is None:
            return "", "", (), REASON_UNSUPPORTED_FACET
        return TOOL_GRAPH, level.intent, level.expected_types, ""

    if facet == Facet.DECISION_NUMBER.value:
        return (TOOL_FACT, "", (), "") if codes else (TOOL_HYBRID, "", (), "")

    if facet == Facet.GENERAL_INFO.value:
        if operation in AGGREGATE_OPERATIONS:
            return "", "", (), REASON_UNSUPPORTED_OPERATION
        return (TOOL_FACT, "", (), "") if codes else (TOOL_HYBRID, "", (), "")

    if facet in SECTION_FACETS:
        # Section có dữ liệu vẫn trả lời được câu đếm/liệt kê (ví dụ số hình
        # thức nộp). Không chặn theo operation; để bước trả lời đếm từ evidence.
        return (TOOL_SECTION, "", (), "") if codes else (TOOL_HYBRID, "", (), "")

    return "", "", (), REASON_UNSUPPORTED_FACET


def plan_retrieval(
    frame: QuestionFrame,
    groundings: list[SubjectGrounding],
) -> Plan:
    """Build a plan from a validated frame and its groundings. Never raises."""
    by_index = {item.index: item for item in groundings}
    plan = Plan()

    if frame.get("scope") in {QuestionScope.OUT_OF_SCOPE, QuestionScope.SMALLTALK}:
        return plan

    seen: dict[tuple[Any, ...], Task] = {}

    for index, request in enumerate(frame.get("requests") or []):
        facet = str(request.get("facet") or Facet.UNKNOWN.value)
        lookup_facet = facet
        operation = str(request.get("operation") or RequestOperation.GET.value)
        text = " ".join(str(request.get("text") or "").split())

        codes, blocked, subject_key, subject_kind = _subject_for(request, by_index)
        procedure_query = " ".join(
            str(request.get("procedure_query") or "").split()
        )
        # Mô tả nghiệp vụ có thể có subject chưa resolve; vẫn phải search.
        # Không để UNRESOLVED_SUBJECT chặn trước khi tìm.
        if blocked and not procedure_query:
            plan.unsupported.append(
                {"request_index": index, "reason": blocked, "text": text}
            )
            continue
        if blocked and procedure_query:
            blocked = ""

        # Câu liệt kê theo thực thể (cơ quan/cấp/lĩnh vực/nhóm) không có subject_ref
        # nhưng grounding đã xác định thực thể. Dùng thực thể đó để chọn template ngược.
        if operation in AGGREGATE_OPERATIONS and not codes and not subject_key:
            ref = request.get("subject_ref")
            candidates = (
                [by_index[int(ref)]]
                if ref is not None and int(ref) in by_index
                else groundings
            )
            for item in candidates:
                if (
                    item.status == "resolved"
                    and item.type in ENTITY_TO_FACET
                    and (item.code or item.name)
                ):
                    subject_key = str(item.code or item.name)
                    subject_kind = item.type
                    lookup_facet = ENTITY_TO_FACET[item.type]
                    break

        if operation == RequestOperation.COMPARE.value:
            compare_codes = tuple(
                dict.fromkeys(
                    str(item.code)
                    for item in groundings
                    if item.type == "procedure"
                    and item.status == "resolved"
                    and str(item.code or "").strip()
                )
            )
            if len(compare_codes) < 2:
                plan.unsupported.append(
                    {
                        "request_index": index,
                        "reason": REASON_COMPARE_REQUIRES_TWO_PROCEDURES,
                        "text": text,
                    }
                )
                continue
            codes, blocked = compare_codes, ""

        # Câu hai bước: "thủ tục X do cơ quan nào ban hành và cơ quan đó ban
        # hành bao nhiêu thủ tục?". Yêu cầu 2 không có subject_ref vì cơ quan
        # chưa được xác định ở thời điểm lập kế hoạch. Nó kế thừa mã thủ tục của
        # yêu cầu 1; template COUNT_AFTER_AGENCY tự đi tiếp từ mã → cơ quan → đếm.
        composite_count = False
        if (
            operation == RequestOperation.COUNT.value
            and not codes
            and not subject_key
            and index > 0
        ):
            previous = frame.get("requests") or []
            prior_agency = any(
                str(item.get("facet") or "") in AGENCY_FACETS
                for item in previous[:index]
            )
            prior_codes = next(
                (
                    pc
                    for prev in previous[:index]
                    if (pc := _subject_for(prev, by_index)[0])
                ),
                (),
            )
            # Chỉ ghép khi yêu cầu hiện tại thực sự tham chiếu lại cơ quan
            # vừa nêu ("cơ quan đó", "cơ quan này"...). Nếu người dùng nêu
            # một cơ quan mới, phải đếm độc lập để không kéo theo thủ tục cũ.
            current_text = strip_accents(text).lower()
            refers_to_prior_agency = any(
                phrase in current_text
                for phrase in (
                    "co quan do",
                    "co quan nay",
                    "co quan đo",
                    "co quan vua neu",
                    "cua no",
                    "no ban hanh",
                )
            )
            if prior_agency and prior_codes and refers_to_prior_agency:
                codes = prior_codes
                lookup_facet = Facet.ISSUING_AGENCY.value
                composite_count = True

        field_constraint = next(
            (
                item
                for item in _normalize_constraints(request)
                if str(item.get("type") or "") == "field"
            ),
            None,
        )
        if field_constraint and operation in {"list", "count"} and not codes:
            for item in (
                [by_index[int(request["subject_ref"])]]
                if request.get("subject_ref") is not None
                and int(request["subject_ref"]) in by_index
                else groundings
            ):
                if item.status == "resolved" and item.type in {"agency", "field"}:
                    subject_key = str(item.code or item.name)
                    subject_kind = item.type
                    break
            tool, intent, expected_types, reason = (
                TOOL_FIELD_LIST,
                "PROCEDURES_BY_FIELD",
                (),
                "",
            )
        elif procedure_query and not codes:
            # Tìm theo mô tả nghiệp vụ, không phải liệt kê toàn bộ thực thể.
            # Giữ cơ quan/cấp đã grounding làm bộ lọc sau khi tìm.
            for item in (
                [by_index[int(request["subject_ref"])]]
                if request.get("subject_ref") is not None
                and int(request["subject_ref"]) in by_index
                else groundings
            ):
                if item.status == "resolved" and item.type in ENTITY_TO_FACET:
                    subject_key = str(item.code or item.name)
                    subject_kind = item.type
                    break
            tool, intent, expected_types, reason = (
                TOOL_PROCEDURE_SEARCH,
                "FIND_PROCEDURE",
                (),
                "",
            )
        elif composite_count:
            tool, intent, expected_types, reason = (
                TOOL_GRAPH,
                "COUNT_AFTER_AGENCY",
                (),
                "",
            )
        else:
            tool, intent, expected_types, reason = _choose_tool(
                lookup_facet, operation, codes, subject_key, subject_kind
            )
        if reason:
            plan.unsupported.append(
                {"request_index": index, "reason": reason, "text": text}
            )
            continue

        constraints = _normalize_constraints(request)
        if not _constraints_allowed(constraints, tool=tool, intent=intent):
            plan.unsupported.append(
                {
                    "request_index": index,
                    "reason": REASON_UNSUPPORTED_CONSTRAINT,
                    "text": text,
                    "constraints": list(constraints),
                }
            )
            continue

        # Structural key: two phrasings of the same need must merge; different constraints
        # must not.
        key = (
            tool,
            intent,
            expected_types,
            facet,
            operation,
            codes,
            subject_key,
            subject_kind,
            tuple((item["type"], item["text"]) for item in constraints),
            procedure_query,
        )
        if key in seen:
            seen[key].merged_from.append(index)
            continue

        fallback_tool = ""
        if tool == TOOL_GRAPH:
            # Câu đếm/liệt kê và các template ngược chỉ Graph trả lời đúng.
            # Fallback sang Hybrid sẽ biến "316 thủ tục" thành vài đoạn văn,
            # đúng lỗi mà Graph được giữ lại để tránh.
            if intent.startswith("COUNT_") or (
                operation in AGGREGATE_OPERATIONS
                and facet in set(ENTITY_TO_FACET.values())
            ):
                fallback_tool = ""
            else:
                fallback_tool = (
                    TOOL_SECTION if facet == Facet.LEGAL_BASIS.value else TOOL_HYBRID
                )
        elif tool == TOOL_SECTION:
            fallback_tool = TOOL_HYBRID

        task = Task(
            request_index=index,
            tool=tool,
            facet=facet,
            operation=operation,
            intent=intent,
            expected_types=expected_types,
            procedure_codes=codes,
            subject_ref=request.get("subject_ref"),
            subject_key=subject_key,
            subject_kind=subject_kind,
            constraints=constraints,
            procedure_query=procedure_query,
            fallback_tool=fallback_tool,
        )
        seen[key] = task
        plan.tasks.append(task)

    plan.tasks.sort(key=lambda task: task.request_index)
    plan.unsupported.sort(key=lambda item: int(item["request_index"]))
    return plan


__all__ = [
    "AGGREGATE_OPERATIONS",
    "Capability",
    "FORWARD_CAPABILITY",
    "Plan",
    "REASON_AMBIGUOUS_SUBJECT",
    "REASON_CONTEXT_REQUIRED",
    "REASON_MISSING_SUBJECT",
    "REASON_UNRESOLVED_SUBJECT",
    "REASON_UNSUPPORTED_CONSTRAINT",
    "REASON_UNSUPPORTED_COUNT",
    "REASON_UNSUPPORTED_FACET",
    "REASON_UNSUPPORTED_OPERATION",
    "REVERSE_CAPABILITY",
    "REVERSE_CONSTRAINTS",
    "REVERSE_ONLY_FACETS",
    "SECTION_FACETS",
    "TOOL_FACT",
    "TOOL_FIELD_LIST",
    "TOOL_GRAPH",
    "TOOL_HYBRID",
    "TOOL_PROCEDURE_SEARCH",
    "TOOL_SECTION",
    "Task",
    "UNSUPPORTED_FACETS",
    "UNSUPPORTED_OPERATIONS",
    "plan_retrieval",
]
