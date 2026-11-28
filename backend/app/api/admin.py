"""Admin endpoints for the monitoring UI.

Hai loại endpoint:

* **Đọc** — số liệu hệ thống, danh sách thủ tục, FAQ, đồ thị Neo4j.
* **Kiểm thử** — ``POST /retrieval/test`` chạy một chiến lược truy xuất và trả về
  candidate kèm điểm, để tune ngưỡng trên giao diện `/admin/rag-playground`.

Ngoài ra có CRUD FAQ thủ công (không gắn thủ tục) dưới ``/faq``. Các endpoint
này chỉ ghi bảng ``faq``, không đụng dữ liệu thủ tục.
"""

import logging
import socket
import time
from datetime import datetime
from io import BytesIO
from typing import Any, Literal
from urllib.parse import urlparse
from uuid import UUID

from elasticsearch import Elasticsearch
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, Field, field_validator
from qdrant_client import QdrantClient
from sqlalchemy import text

from backend.app.api.faq import FAQ_INTENTS
from backend.app.auth.dependencies import AdminUser, require_admin
from backend.app.config import settings
from backend.app.db.neo4j import driver
from backend.app.db.postgres import engine
from backend.app.rag import embeddings, fact_lookup, graph_query, hybrid
from backend.app.rag.resolver import LazyQuestionVector
from backend.app.rate_limit import limiter

logger = logging.getLogger(__name__)

router = APIRouter(
    tags=["admin"],
    dependencies=[Depends(require_admin)],
)


def _ok(**extra: Any) -> dict[str, Any]:
    return {"ready": True, "error": "", **extra}


def _fail(exc: Exception, **extra: Any) -> dict[str, Any]:
    logger.exception("Admin service check failed: %s", type(exc).__name__)
    return {"ready": False, "error": "service_unavailable", **extra}


def _enforce_llm_rate(admin: dict[str, Any]) -> None:
    limit = settings.admin_llm_rate_limit_per_min
    if limit <= 0:
        return
    result = limiter.check(f"admin-llm:{admin['id']}", limit=limit)
    if not result.allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Bạn đã chạy thử quá nhiều lần. Vui lòng thử lại sau.",
            headers={"Retry-After": str(result.retry_after)},
        )


def _make_es_client() -> Elasticsearch:
    basic_auth = None
    if settings.elastic_user and settings.elastic_password:
        basic_auth = (settings.elastic_user, settings.elastic_password)
    return Elasticsearch(
        settings.elasticsearch_host,
        basic_auth=basic_auth,
        request_timeout=settings.elastic_request_timeout,
    )


def _check_seaweedfs() -> None:
    parsed = urlparse(settings.s3_endpoint.rstrip("/"))
    host = parsed.hostname
    if not host:
        raise ValueError("invalid s3 endpoint")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    with socket.create_connection((host, port), timeout=1):
        pass


def _make_qdrant_client() -> QdrantClient:
    return QdrantClient(url=settings.qdrant_host, api_key=settings.qdrant_api_key or None)


@router.get("/system/status")
def system_status() -> dict[str, Any]:
    services: dict[str, Any] = {"api": _ok()}

    try:
        with engine.connect() as conn:
            counts = (
                conn.execute(
                    text(
                        """
                    SELECT
                      (SELECT COUNT(*) FROM procedures)::int AS procedures,
                      (SELECT COUNT(*) FROM procedure_sections)::int AS sections,
                      (SELECT COUNT(*) FROM faq)::int AS faq,
                      (SELECT COUNT(*) FROM faq WHERE status = 'ready')::int AS faq_ready,
                      (SELECT COUNT(*) FROM users)::int AS users_total,
                      (SELECT COUNT(*) FROM users WHERE role = 'client')::int AS users_client,
                      (SELECT COUNT(*) FROM chat_sessions)::int AS sessions_total,
                      (
                        SELECT COUNT(*) FROM chat_sessions
                        WHERE (user_id IS NOT NULL AND updated_at >= NOW() - INTERVAL '10 minutes')
                           OR (user_id IS NULL AND expires_at > NOW())
                      )::int AS sessions_active,
                      (
                        SELECT COUNT(*) FROM chat_sessions
                        WHERE user_id IS NULL
                      )::int AS sessions_guest,
                      (SELECT COUNT(*) FROM chat_messages)::int AS messages_total,
                      (
                        SELECT COUNT(*) FROM chat_messages
                        WHERE role = 'user'
                      )::int AS questions_total,
                      (
                        SELECT COUNT(*) FROM chat_messages
                        WHERE role = 'user' AND created_at >= DATE_TRUNC('day', NOW())
                      )::int AS questions_today,
                      (
                        SELECT COUNT(*) FROM audit_logs
                        WHERE action = 'page_view'
                      )::int AS visits_total,
                      (
                        SELECT COUNT(*) FROM audit_logs
                        WHERE action = 'page_view'
                          AND created_at >= DATE_TRUNC('day', NOW())
                      )::int AS visits_today
                    """
                    )
                )
                .mappings()
                .one()
            )
        services["postgresql"] = _ok(counts=dict(counts))
    except Exception as exc:  # pragma: no cover - status endpoint must not crash UI
        services["postgresql"] = _fail(exc, counts={})

    try:
        with driver.session(database=settings.neo4j_database) as session:
            counts = session.run(
                """
                MATCH (n)
                WITH count(n) AS nodes
                MATCH ()-[r]->()
                RETURN nodes, count(r) AS relationships
                """
            ).single()
        services["neo4j"] = _ok(counts=dict(counts) if counts else {})
    except Exception as exc:  # pragma: no cover
        services["neo4j"] = _fail(exc, counts={})

    try:
        es = _make_es_client()
        index = settings.elasticsearch_index or "chatbot_tthc"
        exists = bool(es.indices.exists(index=index))
        documents = int(es.count(index=index)["count"]) if exists else 0
        services["elasticsearch"] = _ok(index=index, exists=exists, documents=documents)
    except Exception as exc:  # pragma: no cover
        services["elasticsearch"] = _fail(
            exc,
            index=settings.elasticsearch_index or "chatbot_tthc",
            exists=False,
            documents=0,
        )

    try:
        qdrant = _make_qdrant_client()
        names = {collection.name for collection in qdrant.get_collections().collections}
        semantic = settings.qdrant_collection_semantic or "semantic_search"
        faq = settings.qdrant_collection_faq or "faq_search"

        def collection_count(name: str) -> dict[str, Any]:
            if name not in names:
                return {"exists": False, "points": 0}
            return {"exists": True, "points": int(qdrant.count(name, exact=True).count)}

        services["qdrant"] = _ok(
            collections={
                "semantic": {"name": semantic, **collection_count(semantic)},
                "faq": {"name": faq, **collection_count(faq)},
            }
        )
    except Exception as exc:  # pragma: no cover
        services["qdrant"] = _fail(exc, collections={})

    try:
        _check_seaweedfs()
        services["seaweedfs"] = _ok()
    except Exception as exc:  # pragma: no cover
        services["seaweedfs"] = _fail(exc)

    return {"services": services}


def _conversation_where(
    *,
    date_range: str = "",
    source: str = "",
    feedback: str = "",
    query: str = "",
) -> tuple[str, dict[str, Any]]:
    date_filter = {
        "today": "m.created_at >= DATE_TRUNC('day', NOW())",
        "7d": "m.created_at >= DATE_TRUNC('day', NOW()) - INTERVAL '6 days'",
        "30d": "m.created_at >= DATE_TRUNC('day', NOW()) - INTERVAL '29 days'",
    }.get(date_range, "TRUE")
    source_filter = {
        "": "TRUE",
        "faq": "COALESCE(m.metadata ->> 'source', '') = 'faq'",
        "faq_global": "COALESCE(m.metadata ->> 'source', '') = 'faq_global'",
        "hybrid": "COALESCE(m.metadata ->> 'source', '') = 'hybrid'",
        "fact_lookup": "COALESCE(m.metadata ->> 'source', '') = 'fact_lookup'",
        "graph": "COALESCE(m.metadata ->> 'source', '') = 'graph'",
        "none": "COALESCE(m.metadata ->> 'source', '') IN ('none', 'direct')",
    }.get(source, "FALSE")
    has_query = bool(query.strip())
    where = f"""
        m.role = 'assistant'
        AND {date_filter}
        AND {source_filter}
        AND (
            :feedback = ''
            OR COALESCE(m.metadata -> 'feedback' ->> 'value', 'none') = :feedback
        )
        AND (
            :has_query = FALSE
            OR COALESCE(q.content, '') ILIKE :search
            OR COALESCE(s.title, '') ILIKE :search
            OR COALESCE(u.username, '') ILIKE :search
        )
    """
    return where, {
        "feedback": feedback,
        "search": f"%{query.strip()}%",
        "has_query": has_query,
    }


def _conversation_rows(
    *,
    date_range: str = "",
    source: str = "",
    feedback: str = "",
    query: str = "",
    limit: int | None = None,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Đọc các lượt hỏi–đáp theo cùng điều kiện của bảng lịch sử."""
    where, params = _conversation_where(
        date_range=date_range,
        source=source,
        feedback=feedback,
        query=query,
    )
    limit_clause = "LIMIT :limit OFFSET :offset" if limit is not None else ""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                f"""
                SELECT
                    m.id::text AS id,
                    m.session_id::text AS session_id,
                    m.created_at,
                    m.content AS answer,
                    m.metadata,
                    s.title AS session_title,
                    u.username,
                    q.content AS question
                  FROM chat_messages m
                  JOIN chat_sessions s ON s.id = m.session_id
                  LEFT JOIN users u ON u.id = s.user_id
                  LEFT JOIN LATERAL (
                      SELECT content
                        FROM chat_messages
                       WHERE session_id = m.session_id
                         AND role = 'user'
                         AND created_at <= m.created_at
                       ORDER BY created_at DESC
                       LIMIT 1
                  ) q ON true
                 WHERE {where}
                 ORDER BY m.created_at DESC
                 {limit_clause}
                """
            ),
            {**params, **({"limit": limit, "offset": offset} if limit is not None else {})},
        ).mappings().all()
    return [dict(row) for row in rows]


def _conversation_total(
    *,
    date_range: str = "",
    source: str = "",
    feedback: str = "",
    query: str = "",
) -> int:
    """Tổng số lượt khớp bộ lọc, dùng cho phân trang."""
    where, params = _conversation_where(
        date_range=date_range,
        source=source,
        feedback=feedback,
        query=query,
    )
    with engine.connect() as conn:
        value = conn.execute(
            text(
                f"""
                SELECT COUNT(*)
                  FROM chat_messages m
                  JOIN chat_sessions s ON s.id = m.session_id
                  LEFT JOIN users u ON u.id = s.user_id
                  LEFT JOIN LATERAL (
                      SELECT content
                        FROM chat_messages
                       WHERE session_id = m.session_id
                         AND role = 'user'
                         AND created_at <= m.created_at
                       ORDER BY created_at DESC
                       LIMIT 1
                  ) q ON true
                 WHERE {where}
                """
            ),
            params,
        ).scalar_one()
    return int(value)


def _conversation_ids(
    *,
    date_range: str = "",
    source: str = "",
    feedback: str = "",
    query: str = "",
) -> list[str]:
    """Lấy toàn bộ ID assistant message khớp bộ lọc, cho Chọn tất cả."""
    where, params = _conversation_where(
        date_range=date_range,
        source=source,
        feedback=feedback,
        query=query,
    )
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                f"""
                SELECT m.id::text AS id
                  FROM chat_messages m
                  JOIN chat_sessions s ON s.id = m.session_id
                  LEFT JOIN users u ON u.id = s.user_id
                  LEFT JOIN LATERAL (
                      SELECT content
                        FROM chat_messages
                       WHERE session_id = m.session_id
                         AND role = 'user'
                         AND created_at <= m.created_at
                       ORDER BY created_at DESC
                       LIMIT 1
                  ) q ON true
                 WHERE {where}
                 ORDER BY m.created_at DESC
                """
            ),
            params,
        ).mappings().all()
    return [str(row["id"]) for row in rows]


def _conversation_item(row: dict[str, Any]) -> dict[str, Any]:
    metadata = row["metadata"] or {}
    feedback = metadata.get("feedback") if isinstance(metadata, dict) else None
    return {
        "id": row["id"],
        "session_id": row["session_id"],
        "session_title": row["session_title"] or "Cuộc trò chuyện",
        "user_name": row["username"] or "Khách",
        "user_type": "auth" if row["username"] else "guest",
        "question": row["question"] or "",
        "answer": row["answer"] or "",
        "created_at": row["created_at"].isoformat() if row["created_at"] else "",
        "status": str(metadata.get("status") or ""),
        "source": str(metadata.get("source") or ""),
        "social_intent": str(metadata.get("social_intent") or ""),
        "ttft_ms": metadata.get("ttft_ms"),
        "total_ms": metadata.get("total_ms"),
        "streamed": bool(metadata.get("streamed") or False),
        "feedback": feedback if isinstance(feedback, dict) else None,
    }


@router.get("/conversations")
def list_conversations(
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    date_range: Literal["", "today", "7d", "30d"] = "",
    source: str = "",
    feedback: Literal["", "like", "dislike", "none"] = "",
    q: str = "",
) -> dict[str, Any]:
    """Log các cặp hỏi–đáp gần nhất cho tab Log hội thoại, có phân trang."""
    filters = {
        "date_range": date_range,
        "source": source,
        "feedback": feedback,
        "query": q,
    }
    rows = _conversation_rows(limit=limit, offset=offset, **filters)
    return {
        "items": [_conversation_item(row) for row in rows],
        "total": _conversation_total(**filters),
        "limit": limit,
        "offset": offset,
    }




class BulkConversationDeleteRequest(BaseModel):
    ids: list[UUID] = Field(min_length=1, max_length=20_000)


@router.get("/conversations/ids")
def list_conversation_ids(
    date_range: Literal["", "today", "7d", "30d"] = "",
    source: str = "",
    feedback: Literal["", "like", "dislike", "none"] = "",
    q: str = "",
) -> dict[str, Any]:
    """Lấy toàn bộ ID khớp bộ lọc để Chọn tất cả xuyên trang."""
    filters = {
        "date_range": date_range,
        "source": source,
        "feedback": feedback,
        "query": q,
    }
    ids = _conversation_ids(**filters)
    return {"ids": ids, "total": len(ids)}


@router.post("/conversations/bulk-delete")
def bulk_delete_conversations(
    payload: BulkConversationDeleteRequest,
    _admin: AdminUser,
) -> dict[str, Any]:
    """Xoá nhiều lượt hỏi–đáp trong một giao dịch."""
    with engine.begin() as conn:
        deleted = conn.execute(
            text(
                """
                WITH target AS (
                    SELECT m.id AS assistant_id,
                           (
                               SELECT q.id
                                 FROM chat_messages q
                                WHERE q.session_id = m.session_id
                                  AND q.role = 'user'
                                  AND q.created_at <= m.created_at
                                ORDER BY q.created_at DESC
                                LIMIT 1
                           ) AS question_id
                      FROM chat_messages m
                     WHERE m.role = 'assistant'
                       AND m.id = ANY(:ids)
                )
                DELETE FROM chat_messages
                 WHERE id IN (
                     SELECT assistant_id FROM target
                     UNION
                     SELECT question_id FROM target WHERE question_id IS NOT NULL
                 )
                 RETURNING id
                """
            ),
            {"ids": payload.ids},
        ).all()
    return {"deleted": len(deleted)}


def _source_label(value: object) -> str:
    return {
        "faq": "FAQ",
        "faq_global": "FAQ toàn cục",
        "hybrid": "Hybrid",
        "fact_lookup": "Fact lookup",
        "graph": "Graph",
        "direct": "Không truy xuất",
        "none": "Không truy xuất",
    }.get(str(value or ""), "Chưa xác định")


def _citations_text(items: object) -> str:
    if not isinstance(items, list):
        return ""
    rows: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        section = str(item.get("section") or "").strip()
        url = str(item.get("url") or "").strip()
        rows.append(" · ".join(value for value in (title, section, url) if value))
    return "\n".join(value for value in rows if value)


def _duration_seconds(value: object) -> str:
    return f"{float(value) / 1000:.2f}" if isinstance(value, (int, float)) else ""


@router.get("/conversations/export")
def export_conversations(
    date_range: Literal["today", "7d", "30d"] = "today",
    source: str = "",
    feedback: Literal["", "like", "dislike", "none"] = "",
    q: str = "",
) -> StreamingResponse:
    """Xuất Excel lịch sử hội thoại theo đúng bộ lọc đang chọn trên giao diện."""
    rows = _conversation_rows(
        date_range=date_range,
        source=source,
        feedback=feedback,
        query=q,
    )
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Lịch sử hội thoại"
    headers = [
        "STT",
        "Mã hội thoại",
        "Thời gian",
        "Người dùng",
        "Câu hỏi",
        "Câu trả lời",
        "Trạng thái xử lý",
        "Lý do hỏi lại/từ chối",
        "Nguồn truy xuất",
        "Mã thủ tục",
        "Tên thủ tục",
        "Loại thông tin hỏi",
        "Nguồn tham khảo",
        "TTFT (giây)",
        "Thời gian phản hồi (giây)",
        "Đánh giá người dùng",
        "Phản hồi người dùng",
        "Mã trace (nếu có)",
    ]
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="B4532A")

    feedback_labels = {"like": "Hữu ích", "dislike": "Không hữu ích", "none": "Chưa đánh giá"}
    for index, row in enumerate(rows, start=1):
        metadata = row["metadata"] if isinstance(row["metadata"], dict) else {}
        procedure = metadata.get("procedure") if isinstance(metadata.get("procedure"), dict) else {}
        feedback_data = (
            metadata.get("feedback")
            if isinstance(metadata.get("feedback"), dict)
            else {}
        )
        status = str(metadata.get("status") or "")
        sheet.append(
            [
                index,
                row["session_id"],
                row["created_at"].strftime("%d/%m/%Y %H:%M:%S") if row["created_at"] else "",
                row["username"] or "Khách",
                row["question"] or "",
                row["answer"] or "",
                status,
                (row["answer"] or "") if status in {"clarify", "abstained"} else "",
                _source_label(metadata.get("source")),
                str(procedure.get("procedure_code") or ""),
                str(procedure.get("procedure_name") or ""),
                "\n".join(
                    str(item.get("section") or "").strip()
                    for item in (metadata.get("citations") or [])
                    if isinstance(item, dict) and str(item.get("section") or "").strip()
                ),
                _citations_text(metadata.get("citations")),
                _duration_seconds(metadata.get("ttft_ms")),
                _duration_seconds(metadata.get("total_ms")),
                feedback_labels.get(str(feedback_data.get("value") or ""), "Chưa đánh giá"),
                str(feedback_data.get("comment") or ""),
                str(metadata.get("trace_id") or ""),
            ]
        )

    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    widths = [8, 36, 22, 20, 42, 55, 18, 40, 18, 16, 42, 28, 55, 14, 20, 20, 35, 38]
    for column, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(column)].width = width
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    filename = f"conversation_logs_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/conversations/{message_id}")
def get_conversation(message_id: UUID) -> dict[str, Any]:
    """Chi tiết một assistant message và các message cùng session."""
    with engine.connect() as conn:
        head = conn.execute(
            text(
                """
                SELECT m.id::text AS id, m.session_id::text AS session_id,
                       s.title AS session_title, u.username, m.created_at
                  FROM chat_messages m
                  JOIN chat_sessions s ON s.id = m.session_id
                  LEFT JOIN users u ON u.id = s.user_id
                 WHERE m.id = :message_id AND m.role = 'assistant'
                """
            ),
            {"message_id": message_id},
        ).mappings().first()
        if head is None:
            raise HTTPException(status_code=404, detail="Không tìm thấy hội thoại.")
        messages = conn.execute(
            text(
                """
                SELECT id::text, role, content, metadata, created_at
                  FROM chat_messages
                 WHERE session_id = :session_id
                 ORDER BY created_at, id
                """
            ),
            {"session_id": head["session_id"]},
        ).mappings().all()

    return {
        "id": head["id"],
        "session_id": head["session_id"],
        "session_title": head["session_title"] or "Cuộc trò chuyện",
        "user_name": head["username"] or "Khách",
        "user_type": "auth" if head["username"] else "guest",
        "created_at": head["created_at"].isoformat() if head["created_at"] else "",
        "messages": [
            {
                "id": row["id"],
                "role": row["role"],
                "content": row["content"],
                "metadata": row["metadata"] or {},
                "created_at": row["created_at"].isoformat() if row["created_at"] else "",
            }
            for row in messages
        ],
    }


@router.delete("/conversations/{message_id}")
def delete_conversation(message_id: UUID, _admin: AdminUser) -> dict[str, Any]:
    """Xoá cặp hỏi–đáp của một assistant message.

    Chỉ xoá đúng một lượt: câu hỏi user gần nhất trước câu trả lời và câu trả lời đó.
    Không xoá các lượt khác trong cùng phiên.
    """
    with engine.begin() as conn:
        row = conn.execute(
            text(
                """
                SELECT assistant_id, question_id
                  FROM (
                      SELECT m.id AS assistant_id,
                             (
                                 SELECT q.id
                                   FROM chat_messages q
                                  WHERE q.session_id = m.session_id
                                    AND q.role = 'user'
                                    AND q.created_at <= m.created_at
                                  ORDER BY q.created_at DESC
                                  LIMIT 1
                             ) AS question_id
                        FROM chat_messages m
                       WHERE m.id = :message_id
                         AND m.role = 'assistant'
                  ) target
                """
            ),
            {"message_id": message_id},
        ).mappings().first()
        if row is None:
            raise HTTPException(status_code=404, detail="Không tìm thấy câu trả lời.")
        ids = [row["assistant_id"]]
        if row["question_id"] is not None:
            ids.append(row["question_id"])
        deleted = conn.execute(
            text("DELETE FROM chat_messages WHERE id = ANY(:ids) RETURNING id"),
            {"ids": ids},
        ).all()
    return {"deleted": len(deleted)}


@router.get("/procedures")
def list_procedures(q: str = "") -> dict[str, Any]:
    sql = text(
        """
        SELECT
            p.procedure_code AS code,
            p.procedure_name AS name,
            p.domain_group,
            p.source_field,
            p.canonical_field,
            p.administrative_levels,
            p.issuing_agency,
            p.status,
            p.detail_url,
            p.updated_at,
            COUNT(s.section_id)::int AS section_count
        FROM procedures p
        LEFT JOIN procedure_sections s ON s.procedure_code = p.procedure_code
        WHERE (:q = '' OR p.procedure_code ILIKE :pattern OR p.procedure_name ILIKE :pattern)
        GROUP BY p.procedure_code
        ORDER BY p.procedure_code

        """
    )
    with engine.connect() as conn:
        rows = conn.execute(sql, {"q": q, "pattern": f"%{q}%"}).mappings().all()
    return {"items": [dict(row) for row in rows]}


@router.get("/procedures/{code}")
def get_procedure(code: str) -> dict[str, Any]:
    sql = text(
        """
        SELECT
            p.*,
            COALESCE(a.agencies, '[]'::json) AS agencies
        FROM procedures p
        LEFT JOIN LATERAL (
            SELECT json_agg(
                json_build_object(
                    'agency_name', agency_name,
                    'role', role,
                    'is_inferred', is_inferred
                )
                ORDER BY role, agency_name
            ) AS agencies
            FROM procedure_agencies
            WHERE procedure_code = p.procedure_code
        ) a ON TRUE
        WHERE p.procedure_code = :code
        LIMIT 1
        """
    )
    with engine.connect() as conn:
        row = conn.execute(sql, {"code": code}).mappings().first()
    return {"item": dict(row) if row else None}


@router.get("/procedures/{code}/sections")
def list_sections(code: str) -> dict[str, Any]:
    sql = text(
        """
        SELECT
            section_id,
            section_id AS chunk_id,
            section_type,
            title,
            content,
            chunk_order,
            detail_url,
            created_at
        FROM procedure_sections
        WHERE procedure_code = :code
        ORDER BY chunk_order, section_type
        """
    )
    with engine.connect() as conn:
        rows = conn.execute(sql, {"code": code}).mappings().all()
    return {"items": [dict(row) for row in rows]}


class FaqPayload(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    answer: str = Field(min_length=1, max_length=20000)
    intent: str = "general_info"
    status: Literal["ready", "draft"] = "ready"
    #: Không bắt buộc: FAQ chung có thể không gắn thủ tục.
    procedure_code: str | None = Field(default=None, max_length=50)

    @field_validator("question", "answer")
    @classmethod
    def clean_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Không được để trống.")
        return cleaned

    @field_validator("procedure_code")
    @classmethod
    def clean_procedure_code(cls, value: str | None) -> str | None:
        cleaned = (value or "").strip()
        return cleaned or None

    @field_validator("intent")
    @classmethod
    def valid_intent(cls, value: str) -> str:
        if value not in FAQ_INTENTS:
            raise ValueError("Intent không hợp lệ.")
        return value


class FaqAdminResponse(BaseModel):
    id: str
    procedure_code: str | None = None
    question: str
    answer: str
    intent: str
    status: str
    priority: int
    created_at: str | None = None
    updated_at: str | None = None


class FaqStatusPayload(BaseModel):
    status: Literal["ready", "draft"]


@router.get("/faq/intents")
def admin_faq_intents() -> list[dict[str, str]]:
    return [
        {"value": value, "label": label}
        for value, label in FAQ_INTENTS.items()
    ]


@router.get("/faq")
def list_admin_faqs(
    q: str = "",
    intent: str = "",
) -> dict[str, list[dict[str, Any]]]:
    sql = text(
        """
        SELECT
            faq_id::text AS id,
            procedure_code,
            question,
            answer,
            intent,
            status,
            priority,
            created_at::text AS created_at,
            updated_at::text AS updated_at
        FROM faq
        WHERE (:intent = '' OR intent = :intent)
          AND (:q = '' OR question ILIKE '%' || :q || '%')
        ORDER BY updated_at DESC
        """
    )

    with engine.connect() as conn:
        rows = conn.execute(
            sql,
            {"q": q.strip(), "intent": intent.strip()},
        ).mappings().all()

    return {"items": [dict(row) for row in rows]}


@router.post("/faq", response_model=FaqAdminResponse)
def create_admin_faq(payload: FaqPayload) -> dict[str, Any]:
    sql = text(
        """
        INSERT INTO faq (
            procedure_code,
            question,
            answer,
            intent,
            status,
            priority,
            confidence,
            created_by
        ) VALUES (
            :procedure_code,
            :question,
            :answer,
            :intent,
            :status,
            0,
            1.0,
            'manual'
        )
        RETURNING
            faq_id::text AS id,
            procedure_code,
            question,
            answer,
            intent,
            status,
            priority,
            created_at::text AS created_at,
            updated_at::text AS updated_at
        """
    )

    with engine.begin() as conn:
        row = conn.execute(sql, payload.model_dump()).mappings().one()

    return dict(row)


@router.patch("/faq/{faq_id}", response_model=FaqAdminResponse)
def update_admin_faq(faq_id: UUID, payload: FaqPayload) -> dict[str, Any]:
    sql = text(
        """
        UPDATE faq
        SET
            procedure_code = :procedure_code,
            question = :question,
            answer = :answer,
            intent = :intent,
            status = :status,
            updated_at = NOW()
        WHERE faq_id = :faq_id
        RETURNING
            faq_id::text AS id,
            procedure_code,
            question,
            answer,
            intent,
            status,
            priority,
            created_at::text AS created_at,
            updated_at::text AS updated_at
        """
    )

    with engine.begin() as conn:
        row = conn.execute(
            sql,
            {"faq_id": faq_id, **payload.model_dump()},
        ).mappings().first()

    if row is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy FAQ.")

    return dict(row)


@router.patch("/faq/{faq_id}/status", response_model=FaqAdminResponse)
def update_admin_faq_status(
    faq_id: UUID,
    payload: FaqStatusPayload,
) -> dict[str, Any]:
    sql = text(
        """
        UPDATE faq
        SET
            status = :status,
            updated_at = NOW()
        WHERE faq_id = :faq_id
        RETURNING
            faq_id::text AS id,
            procedure_code,
            question,
            answer,
            intent,
            status,
            priority,
            created_at::text AS created_at,
            updated_at::text AS updated_at
        """
    )

    with engine.begin() as conn:
        row = conn.execute(
            sql,
            {"faq_id": faq_id, "status": payload.status},
        ).mappings().first()

    if row is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy FAQ.")

    return dict(row)


@router.delete("/faq/{faq_id}")
def delete_admin_faq(faq_id: UUID) -> dict[str, int]:
    with engine.begin() as conn:
        result = conn.execute(
            text("DELETE FROM faq WHERE faq_id = :faq_id"),
            {"faq_id": faq_id},
        )

    if not result.rowcount:
        raise HTTPException(status_code=404, detail="Không tìm thấy FAQ.")

    return {"deleted": result.rowcount}


@router.get("/graph/stats")
def graph_stats() -> dict[str, Any]:
    query = """
    MATCH (n)
    WITH labels(n)[0] AS label, count(n) AS count
    RETURN label, count
    ORDER BY count DESC
    """
    rel_query = """
    MATCH ()-[r]->()
    WITH type(r) AS type, count(r) AS count
    RETURN type, count
    ORDER BY count DESC
    """
    with driver.session(database=settings.neo4j_database) as session:
        nodes = session.run(query).data()
        relationships = session.run(rel_query).data()
    return {"nodes": nodes, "relationships": relationships}


def _rows_to_graph(rows: list[dict[str, Any]]) -> dict[str, Any]:
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []

    for row in rows:
        source_id = row["source_id"]
        if not source_id:
            continue
        source = str(source_id)
        nodes[source] = {
            "id": source,
            "label": row["source_label"],
            "name": row["source_name"],
            "properties": row.get("source_properties") or {},
        }

        target_id = row["target_id"]
        if not target_id:
            continue
        target = str(target_id)
        nodes[target] = {
            "id": target,
            "label": row["target_label"],
            "name": row["target_name"],
            "properties": row.get("target_properties") or {},
        }
        edges.append({"source": source, "target": target, "type": row["relationship"]})

    return {"nodes": list(nodes.values()), "edges": edges}


@router.get("/graph")
def full_graph(limit: int = Query(default=300, le=1000)) -> dict[str, Any]:
    """Graph mặc định lấy **cạnh gắn với thủ tục**, không lấy 1000 cạnh bất kỳ.

    Một mẫu ngẫu nhiên 1000 cạnh có thể chỉ chứa vài node ThuTuc, khiến trang
    trông như mạng lưới cơ quan/văn bản và thủ tục bị chìm. Ưu tiên cạnh có ít
    nhất một đầu là ThuTuc giữ thủ tục làm trung tâm mà vẫn giới hạn số cạnh
    để graph đọc được.
    """
    query = """
    MATCH (p:ThuTuc)
    WITH p
    ORDER BY p.key
    LIMIT 80

    MATCH (p)-[r]-(n)
    RETURN
    elementId(p) AS source_id,
    labels(p)[0] AS source_label,
    coalesce(p.ten, p.name, p.ma, p.key) AS source_name,
    properties(p) AS source_properties,
    type(r) AS relationship,
    elementId(n) AS target_id,
    labels(n)[0] AS target_label,
    coalesce(n.name, n.ten, n.ma, n.key) AS target_name,
    properties(n) AS target_properties
    LIMIT 300
    """
    with driver.session(database=settings.neo4j_database) as session:
        rows = session.run(query, limit=limit).data()
    return _rows_to_graph(rows)


@router.get("/graph/procedures/{code}")
def procedure_graph(code: str) -> dict[str, Any]:
    query = """
    MATCH (p:ThuTuc)
    WHERE p.key = $code OR p.ma = $code
    OPTIONAL MATCH (p)-[r]-(n)
    RETURN
      elementId(p) AS source_id,
      labels(p)[0] AS source_label,
      coalesce(p.ten, p.name, p.ma, p.key) AS source_name,
      properties(p) AS source_properties,
      type(r) AS relationship,
      elementId(n) AS target_id,
      labels(n)[0] AS target_label,
      coalesce(n.name, n.ten, n.ma, n.key) AS target_name,
      properties(n) AS target_properties
    LIMIT 120
    """
    with driver.session(database=settings.neo4j_database) as session:
        rows = session.run(query, code=code).data()

    return _rows_to_graph(rows)


# ---------------------------------------------------------------------------
# Kiểm thử truy xuất — dùng cho trang /admin/rag-playground
# ---------------------------------------------------------------------------

RetrievalMode = Literal["keyword", "vector", "hybrid", "fact_lookup", "graph"]

#: Chế độ ĐÃ triển khai. Chế độ khác trả 503 kèm thông báo rõ, **không** trả số liệu
#: giả. Trang UI trước đây sinh dữ liệu mô phỏng cho cả 5 chế độ — rất dễ nhầm là kết
#: quả thật khi chụp màn hình đưa vào báo cáo.
IMPLEMENTED_MODES: frozenset[str] = frozenset(
    {"keyword", "vector", "hybrid", "fact_lookup", "graph"}
)


class RetrievalTestRequest(BaseModel):
    """Tham số một lần kiểm thử truy xuất."""

    question: str = Field(min_length=1, max_length=1000)
    mode: RetrievalMode = "hybrid"
    top_k: int = Field(default=5, ge=1, le=20)
    #: Rerank **đầy đủ** cho mode ``hybrid`` (xếp lại TOÀN BỘ danh sách). Mặc định
    #: **TẮT**: đo trên 7 câu, rerank đầy đủ làm giảm độ chính xác mục từ 7/7 xuống 4/7
    #: (xem ``hybrid.hybrid``).
    #:
    #: **Tắt ở đây KHÔNG có nghĩa là không dùng reranker.** Cổng từ chối vẫn gọi rerank
    #: cho ``GATE_SCORE_N`` tài liệu đầu (mặc định 3) để biết câu hỏi có trong phạm vi
    #: không — rẻ hơn ~5 lần và **không xếp lại** danh sách.
    use_rerank: bool = False
    #: Bật **cổng từ chối** cho mode ``hybrid``: chấm vài tài liệu đầu để biết câu hỏi
    #: có trong phạm vi không. Mặc định **BẬT** — cosine không tách được câu ngoài phạm vi
    #: (dải điểm chồng nhau: hợp lệ thấp nhất 0,5250 < rác cao nhất 0,5837).
    use_refusal_gate: bool = True
    #: Dành cho FAQ tương lai (người dùng tự soạn cặp hỏi–đáp). Hiện **không** dùng:
    #: FAQ đã được gỡ khỏi luồng truy xuất.
    generate_answer: bool = False


def _build_context(candidates: list[dict[str, Any]]) -> str:
    """Ghép context theo đúng định dạng Phase 14 sẽ đưa vào prompt.

    Giữ một định dạng duy nhất để khi làm generation không phải viết lại — và để
    admin thấy trước chính xác model sẽ đọc gì.
    """
    blocks: list[str] = []
    for index, candidate in enumerate(candidates, start=1):
        blocks.append(
            "\n".join(
                [
                    f"[Nguồn {index}]",
                    f"Mã thủ tục: {candidate['procedure_code']}",
                    f"Tên thủ tục: {candidate['procedure_name']}",
                    f"Mục: {candidate['title']}",
                    f"Nội dung: {candidate['content']}",
                    f"URL: {candidate['detail_url']}",
                ]
            )
        )
    return "\n\n".join(blocks)


async def _coverage(
    codes: list[str],
    candidates: list[Any],
) -> tuple[list[str], list[str]]:
    """Ngữ cảnh đang có **mục nào** của thủ tục, và **thiếu mục nào**.

    Trả ``(sections_present, sections_absent)``.

    Vì sao cần: câu hỏi nhiều ý (*"cần giấy tờ gì **và** kết quả nhận được là gì"*) cần
    hai mục khác nhau; ``top_k`` không đảm bảo có đủ cả hai. Nếu mục bị thiếu mà không
    nói ra, tầng sinh câu trả lời (Giai đoạn 14) sẽ tự nghĩ ra phần còn thiếu — đúng
    loại ảo giác nguy hiểm nhất.

    Đây là bản **chưa cần phát hiện ý**: nó chỉ so ngữ cảnh với **toàn bộ** mục mà thủ
    tục có, không phán đoán người dùng hỏi mục nào. Danh sách ``absent`` vì vậy thường
    dài — dùng để hiển thị, không phải để cảnh báo. Bản theo từng ý sẽ làm khi có router.

    Trả ``([], [])`` khi không xác định được mã thủ tục.
    """
    if not codes:
        return [], []

    facts = await fact_lookup.get_facts(codes)
    if not facts:
        return [], []

    all_facets: set[str] = set()
    for f in facts:
        all_facets.update(f.muc_co)

    co: set[str] = set()
    for c in candidates:
        ma = getattr(c, "procedure_code", None)
        item = getattr(c, "section_type", None)
        if item and ma in codes:
            co.add(str(item))

    # Giữ thứ tự ổn định để UI không nhảy giữa các lần bấm.
    return sorted(co), sorted(all_facets - co)


async def _retrieval_response(
    payload: RetrievalTestRequest,
    candidates: list[Any],
    started: float,
    *,
    threshold: float | None,
    rerank_used: bool | None = None,
    warning: str = "",
    refused: bool = False,
    gate_score: float | None = None,
    gate_skipped: bool = False,
    sections_present: list[str] | None = None,
    sections_absent: list[str] | None = None,
) -> dict[str, Any]:
    """Đóng gói ``list[Candidate]`` thành response của trang kiểm thử.

    Với chế độ **không có ngưỡng** (keyword, vector, hybrid): ``threshold = None`` và
    ``passed = True`` cho mọi candidate. UI dựa vào ``threshold === null`` để hiện điểm
    thay vì nhãn "đạt/trượt" — ba chế độ này không có ngưỡng chấp nhận nào để so.

    ``answer`` để **rỗng**: chưa có tầng sinh câu trả lời (Giai đoạn 14). Trả rỗng
    trung thực hơn là trả nội dung chunk như thể đó là câu trả lời.

    ``rerank_used``: ``None`` = chế độ không dùng rerank (keyword/vector/faq);
    ``True`` = rerank đã chạy; ``False`` = **rerank lỗi**, kết quả chỉ là thứ tự trước
    rerank. Trường này phải hiện lên UI — khi rerank lỗi, điểm đổi hẳn
    (``0,4493 → 0,0317``) nên nhìn số rất dễ tưởng là đã qua rerank.

    ``gate_skipped`` / ``sections_present`` / ``sections_absent``: xem ``_coverage`` và
    ``hybrid.hybrid``.
    """
    rows = [c.as_dict() for c in candidates]
    answer, citations, generation_error = await _generate_if_requested(payload, rows)
    return {
        "mode": payload.mode,
        "top_k": payload.top_k,
        "threshold": threshold,
        "passed": bool(rows),
        "candidate_count": len(rows),
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
        "answer": answer,
        "answer_error": generation_error,
        "citations": citations,
        "context": _build_context(rows),
        "candidates": rows,
        "rerank_used": rerank_used,
        "warning": warning,
        # ``refused=True``: hệ thống **chủ động không trả lời** vì điểm liên quan của
        # kết quả tốt nhất dưới ngưỡng. ``gate_score`` là con số dẫn đến quyết định đó,
        # hiện lên UI để thấy ngưỡng đang chặn ở đâu.
        "refused": refused,
        "gate_score": None if gate_score is None else round(gate_score, 4),
        "gate_skipped": gate_skipped,
        # Mục nào của thủ tục đang có trong ngữ cảnh / còn thiếu. Rỗng khi không có mã.
        "sections_present": sections_present or [],
        "sections_absent": sections_absent or [],
    }


async def _generate_if_requested(
    payload: RetrievalTestRequest, rows: list[dict[str, Any]]
) -> tuple[str, list[dict[str, str]], str]:
    """Sinh câu trả lời cho một chế độ truy xuất, nếu người kiểm thử bật ô đó.

    Trả ``(câu trả lời, trích dẫn, lỗi)``. Không ném lỗi: đây là trang kiểm thử, một lần sinh
    hỏng không được làm hỏng kết quả truy xuất đã có.
    """
    if not payload.generate_answer or not rows:
        return "", [], ""

    from backend.app.workflow import answer as sinh

    if not sinh.is_enabled():
        return "", [], "chưa cấu hình mô hình sinh câu trả lời"

    # Đổi candidate sang cùng kiểu dict mà luồng chính dùng, để **một** bộ dựng ngữ cảnh phục
    # vụ cả hai đường — nếu mỗi bên tự dựng, hai chỗ sẽ trích số hiệu khác nhau.
    evidence = [
        {
            "kind": "faq" if item.get("intent") else "chunk",
            "procedure_code": item.get("procedure_code") or "",
            "procedure_name": item.get("procedure_name") or "",
            "detail_url": item.get("detail_url") or "",
            "title": item.get("title") or item.get("section_type") or "",
            "content": item.get("content") or "",
        }
        for item in rows[:8]
    ]

    try:
        result = await sinh.sinh(payload.question, evidence)
    except sinh.AnswerError as exc:
        return "", [], exc.reason
    return result.text, list(result.citations), ""


def _graph_response(
    payload: "RetrievalTestRequest",
    evidence: "graph_query.GraphEvidence",
    started: float,
) -> dict[str, Any]:
    """Đóng gói ``GraphEvidence`` thành response của trang kiểm thử.

    **Một hàm chung cho mọi template** — không có nhánh riêng theo intent. Cột hiển thị
    lấy từ chính ``evidence.rows`` do nhánh graph đã chuẩn hoá, nên thêm template mới
    là trang kiểm thử tự hiện đúng mà không phải sửa file này.

    Mỗi dòng bằng chứng thành một "candidate" để dùng lại đúng thẻ hiển thị sẵn có
    (mã thủ tục, tên, URL, nội dung).
    """
    candidates: list[dict[str, Any]] = []

    # Câu hỏi nhiều ý → evidence có nhiều **phần** (mỗi phần một hình dạng). Trải phẳng
    # để UI và `candidate_count` vẫn đọc được như cũ, nhưng mỗi candidate gắn nhãn phần
    # của nó để người kiểm thử biết dòng nào thuộc ý nào.
    for part in evidence.parts:
        columns = part.columns
        for row in part.rows:
            title = next((row.get(k) for k, _n, _s in columns if row.get(k)), "")
            candidates.append(
                {
                    "id": f"graph-{len(candidates) + 1}",
                    "source": "graph",
                    "score": 0.0,
                    "passed": True,
                    "intent": part.intent,
                    "section_type": "GRAPH",
                    "title": str(title),
                    "content": "\n".join(
                        f"{column_label}: {row[key]}"
                        for key, column_label, _split in columns
                        if row.get(key)
                    ),
                    "procedure_code": str(row.get("ma_thu_tuc") or ""),
                    "procedure_name": str(row.get("ten") or ""),
                    "detail_url": str(row.get("detail_url") or ""),
                    "by_keyword": False,
                    "by_vector": False,
                    "keyword_rank": None,
                    "vector_rank": None,
                }
            )

    for index, row in enumerate(evidence.rows, start=1):
        columns = graph_query.COLUMNS.get(evidence.template, ())
        title = next((row.get(k) for k, _n, _s in columns if row.get(k)), "")
        candidates.append(
            {
                "id": f"graph-{len(candidates) + 1}",
                "source": "graph",
                "score": 0.0,
                "passed": True,
                "intent": evidence.intent,
                "section_type": "GRAPH",
                "title": str(title),
                "content": "\n".join(
                    f"{column_label}: {row[key]}"
                    for key, column_label, _split in columns
                    if row.get(key)
                ),
                "procedure_code": str(row.get("ma_thu_tuc") or ""),
                "procedure_name": str(row.get("ten") or ""),
                "detail_url": str(row.get("detail_url") or ""),
                # Nhánh graph không đi qua BM25/vector.
                "by_keyword": False,
                "by_vector": False,
                "keyword_rank": None,
                "vector_rank": None,
            }
        )
        del index

    return {
        "mode": payload.mode,
        "top_k": payload.top_k,
        "threshold": None,
        "passed": evidence.found,
        "candidate_count": len(candidates),
        "elapsed_ms": evidence.latency_ms or int((time.perf_counter() - started) * 1000),
        "answer": graph_query.render(evidence),
        "context": graph_query.render(evidence),
        "candidates": candidates,
        "rerank_used": None,
        "warning": evidence.note,
        "refused": False,
        "gate_score": None,
        # Nhánh graph không dùng cổng và không lọc theo mã thủ tục. **Ba trường này phải
        # có mặt** dù giá trị rỗng: frontend đọc thẳng `sections_present` và
        # `gate_score`, thiếu một trường là React ném lỗi và cả trang trắng.
        "gate_skipped": False,
        "sections_present": [],
        "sections_absent": [],
        # Hai trường riêng của nhánh graph, để UI hiện được template/intent đã chọn.
        "graph_template": evidence.template,
        "graph_intent": evidence.intent,
        # Hỏi lại khi mơ hồ: không trả lời, không từ chối — mời người dùng chọn.
        "clarify": evidence.clarify,
        "clarify_question": evidence.clarify_question,
        "clarify_options": evidence.options,
    }


class WorkflowAskRequest(BaseModel):
    """Yêu cầu chạy **trọn luồng** cho một câu hỏi.

    Khác ``RetrievalTestRequest``: yêu cầu này không có ``mode`` — người dùng **không** chọn
    nhánh, luồng tự chọn. Đó chính là thứ cần kiểm: quyết định định tuyến có đúng không.
    """

    question: str = Field(min_length=1, max_length=1000)


@router.post("/workflow/ask")
async def workflow_ask(payload: WorkflowAskRequest, admin: AdminUser) -> dict[str, Any]:
    """Chạy một câu hỏi qua **cả đồ thị** và trả bằng chứng tìm được.

    Đây là lối vào dùng chung với ``api/chat.py`` (cùng một hàm), nhờ vậy trang kiểm thử
    không thể lệch với luồng thật.

    ⚠️ Mốc 1 **chưa sinh câu trả lời**: ``has_answer`` luôn là ``false``, ``outcome`` là
    *"tìm được bằng chứng"* chứ không phải *"đã trả lời"*.
    """
    _enforce_llm_rate(admin)
    # Nạp trong hàm: ``workflow`` kéo theo ``langgraph`` và cả bốn động cơ truy xuất; trang
    # admin không cần chúng ở mọi lần gọi khác.
    from backend.app.rag import retrieval

    result = await retrieval.retrieve_full(payload.question)
    data = result.to_dict()
    data["summary"] = retrieval.summarize(result)
    return data


@router.post("/retrieval/test")
async def retrieval_test(
    payload: RetrievalTestRequest,
    admin: AdminUser,
) -> dict[str, Any]:
    """Chạy **một** chiến lược truy xuất trên câu hỏi admin nhập.

    Mỗi lần gọi chỉ chạy đúng chế độ trong ``payload.mode`` — không chạy lẫn các chế
    độ khác, để so sánh được từng tín hiệu một cách độc lập.

    Trả **top-K kèm điểm** chứ không chỉ top-1: người tune ngưỡng cần thấy cả candidate
    dưới ngưỡng, để phân biệt "trượt vì 0,74" với "trượt vì 0,50".
    """
    _enforce_llm_rate(admin)
    if payload.mode not in IMPLEMENTED_MODES:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                f"Chế độ {payload.mode!r} chưa triển khai. Hiện có: "
                f"{', '.join(sorted(IMPLEMENTED_MODES))}."
            ),
        )

    started = time.perf_counter()

    # ── ĐỊNH DANH: tra mã thủ tục trong câu hỏi (kể cả mã thiếu dấu chấm) ──
    # Làm **một lần** rồi dùng cho mọi mode. Đây là bước *định danh*, không phải tìm
    # kiếm: người dùng nêu mã thì hoặc mã tồn tại, hoặc báo không có — không đoán.
    lookup = await fact_lookup.resolve_codes(payload.question)

    if lookup.not_found:
        # Gõ thiếu/thừa chữ số → báo thẳng, KHÔNG tìm bằng từ khoá. Đo trên 1.909 mã:
        # không có hai mã nào trùng khi bỏ dấu chấm, nên không có chuyện "gần đúng".
        ma = ", ".join(lookup.asked)
        return await _retrieval_response(
            payload,
            [],
            started,
            threshold=None,
            warning=(
                f"Không có thủ tục nào mang mã {ma}. "
                "Kiểm tra lại số trong mã (mã có dạng 1.001699)."
            ),
        )

    # Mã đã xác nhận dạng chuẩn; nếu PG lỗi thì dùng regex dự phòng (chỉ bắt được mã
    # có dấu chấm) để câu hỏi vẫn chạy thay vì hỏng hoàn toàn.
    codes = list(lookup.matched) or hybrid.extract_codes(payload.question)

    # ── GRAPH QUERY — Cypher Template, KHÔNG qua LLM ──────────────────────
    # Nhánh này tự định danh mã/số hiệu văn bản nên không cần ``codes`` ở trên, nhưng
    # truyền vào để khỏi tra PostgreSQL hai lần.
    #
    # ``LazyQuestionVector``: câu hỏi chỉ được **nhúng khi thật sự cần** (khi không có
    # mã, không có số hiệu văn bản, không khớp tên chính xác, không neo được vào thực
    # thể đóng). Nhờ vậy đường nhanh của Graph giữ nguyên ~12 ms thay vì ~370 ms; và
    # cả request vẫn chỉ có **một** lần nhúng, dùng lại được nếu chuyển sang hybrid.
    if payload.mode == "graph":
        evidence = await graph_query.answer(
            payload.question,
            codes=codes,
            limit=max(payload.top_k, 1),
            get_vector=LazyQuestionVector(payload.question).get,
        )
        return _graph_response(payload, evidence, started)

    # ── FACT LOOKUP — metadata từ PostgreSQL, KHÔNG qua LLM ──────────────
    if payload.mode == "fact_lookup":
        if not codes:
            # Tra metadata cần biết **thủ tục nào**. Không có mã thì phải khớp tên
            # (pg_trgm) — đó là việc của router ở Giai đoạn 13, không phải nhánh này.
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Chế độ Fact lookup cần mã thủ tục trong câu hỏi "
                    "(ví dụ: 1.115374 hoặc 1115374). "
                    "Tra theo tên thủ tục sẽ làm ở Giai đoạn 13."
                ),
            )

        facts = await fact_lookup.get_facts(codes)
        if not facts:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Không đọc được metadata cho mã: {', '.join(codes)}.",
            )

        answer = fact_lookup.render_answer(facts)
        rows = [f.as_dict() for f in facts]
        return {
            "mode": payload.mode,
            "top_k": payload.top_k,
            "threshold": None,
            "passed": True,
            "candidate_count": len(rows),
            # Câu trả lời ghép từ template, **mọi chi tiết đều từ 6 trường whitelist**.
            "answer": answer,
            "context": answer,
            # Mỗi thủ tục là một "candidate" để UI hiện bảng trường có cấu trúc.
            "candidates": [
                {
                    "id": f["ma_thu_tuc"],
                    "source": "fact_lookup",
                    "score": 0.0,
                    "passed": True,
                    "intent": "metadata",
                    "section_type": "METADATA",
                    "title": f["ten_thu_tuc"],
                    "content": "\n".join(f"{k}: {v}" for k, v in f.items() if k != "ten_thu_tuc"),
                    "procedure_code": f["ma_thu_tuc"],
                    "procedure_name": f["ten_thu_tuc"],
                    "detail_url": f["detail_url"],
                    # Fact lookup đọc thẳng PostgreSQL — không qua BM25/vector.
                    "by_keyword": False,
                    "by_vector": False,
                    "keyword_rank": None,
                    "vector_rank": None,
                }
                for f in rows
            ],
            "rerank_used": None,
            "warning": "",
            "refused": False,
            "gate_score": None,
            # Fact lookup không dùng cổng và không lọc theo mã thủ tục. Ba trường này
            # **phải có mặt** dù rỗng — frontend đọc thẳng, thiếu là cả trang trắng.
            "gate_skipped": False,
            "sections_present": [],
            "sections_absent": [],
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
        }

    # ── KEYWORD — chỉ BM25, KHÔNG cần embedding ──────────────────────────
    if payload.mode == "keyword":
        result = await hybrid.keyword_only(
            payload.question, top_k=payload.top_k, codes=codes or None
        )
        present_facets, missing_facets = await _coverage(codes, result)
        return await _retrieval_response(
            payload,
            result,
            started,
            threshold=None,
            sections_present=present_facets,
            sections_absent=missing_facets,
        )

    # ── VECTOR và HYBRID — cần embedding ─────────────────────────────────
    if not embeddings.enabled():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Chưa cấu hình QWEN_API_KEY nên không nhúng được câu hỏi.",
        )
    try:
        vector = await embeddings.embed(payload.question)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Embedding failed during admin retrieval test")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Dịch vụ embedding tạm thời không khả dụng.",
        ) from exc

    if payload.mode == "vector":
        # Lọc theo mã thủ tục nếu câu hỏi có mã — cùng lý do như nhánh BM25: cosine
        # không "đọc" được chuỗi mã, nên không lọc thì trả thủ tục khác hẳn.
        result = await hybrid.vector_only(
            vector,
            top_k=payload.top_k,
            codes=codes or None,
        )
        present_facets, missing_facets = await _coverage(codes, result)
        return await _retrieval_response(
            payload,
            result,
            started,
            threshold=None,
            sections_present=present_facets,
            sections_absent=missing_facets,
        )

    # ── HYBRID — BM25 + vector → RRF (→ rerank nếu bật) ──────────────────
    # Mỗi nhánh lấy rộng hơn ``top_k`` để RRF có nguyên liệu trộn; sau rerank
    # mới cắt về ``top_k``.
    result = await hybrid.hybrid(
        payload.question,
        vector=vector,
        top_k=max(payload.top_k * 3, hybrid.DEFAULT_BRANCH_K),
        codes=codes or None,
        use_rerank=payload.use_rerank,
        use_gate=payload.use_refusal_gate,
        # Phải >= top_k, nếu không thì đặt top_k=20 sẽ chỉ nhận được 15 candidate
        # (rerank trả tối đa rerank_top_n) và UI hiện "15/20".
        rerank_top_n=max(payload.top_k, settings.reranker_top_n),
        # 0.0 = KHÔNG lọc chunk: trang kiểm thử phải thấy TOÀN BỘ dải điểm rerank để
        # dựng bảng "ngưỡng nào giữ đúng / loại sai". Đây là ngưỡng **lọc chunk**,
        # hoàn toàn khác ngưỡng **cổng vào** (``RERANKER_GATE_MIN_SCORE``).
        chunk_filter_min_score=0.0,
    )

    # ── Phủ mục: ngữ cảnh có những mục nào của thủ tục, thiếu mục nào ──────
    available_facets = [c for c in result.candidates[: payload.top_k]]
    present_facets, missing_facets = await _coverage(codes, available_facets)

    warnings = ""
    if result.refused:
        warnings = (
            f"Không tìm thấy thông tin phù hợp trong dữ liệu: điểm liên quan của kết quả "
            f"tốt nhất chỉ {result.gate_score:.4f} "
            f"(ngưỡng cổng {settings.reranker_gate_min_score:.2f}). "
            "Hệ thống từ chối trả lời thay vì đưa ngữ cảnh không liên quan vào câu trả lời."
        )
    elif payload.use_rerank and not result.rerank_used:
        warnings = (
            "Rerank KHÔNG chạy được nên kết quả dưới đây chỉ là thứ tự RRF, "
            f"chưa qua chấm lại: {result.rerank_error or 'không rõ nguyên nhân'}. "
            "Đừng dùng số liệu này để so sánh với lần có rerank."
        )
    elif result.gate_skipped:
        # Cổng bị bỏ qua **có chủ ý** — không phải lỗi. Không cảnh báo, chỉ ghi nhận.
        warnings = (
            "Cổng từ chối được BỎ QUA vì câu hỏi đã nêu mã thủ tục tồn tại — câu hỏi "
            "mặc nhiên trong phạm vi. Tiết kiệm một lượt rerank; không phải lỗi."
        )
    elif payload.use_refusal_gate and result.gate_score is None:
        warnings = (
            "Cổng từ chối KHÔNG chấm được (rerank lỗi) nên câu hỏi này **chưa được "
            f"kiểm tra phạm vi**: {result.rerank_error or 'không rõ nguyên nhân'}. "
            "Kết quả vẫn hiện nhưng có thể là ngữ liệu ngoài phạm vi."
        )

    if not result.refused and codes and not present_facets:
        # Có mã thủ tục nhưng không lấy được đoạn nào của chính thủ tục đó — dấu hiệu
        # chỉ mục lệch, không phải câu hỏi khó. Phải nói rõ, không để người dùng
        # tưởng đó là câu trả lời.
        warnings = (
            (warnings + " " if warnings else "")
            + f"Không lấy được đoạn văn nào thuộc thủ tục {', '.join(codes)}. "
            "Kết quả dưới đây là từ thủ tục khác nên KHÔNG dùng để trả lời câu hỏi này."
        )

    return await _retrieval_response(
        payload,
        result.candidates[: payload.top_k],
        started,
        threshold=None,
        # None khi không bật: UI chỉ hiện nhãn "Đã rerank"/"CHƯA rerank" ở lần có bật,
        # để không gây hiểu nhầm là mode này luôn đi qua rerank.
        rerank_used=result.rerank_used if payload.use_rerank else None,
        warning=warnings,
        refused=result.refused,
        gate_score=result.gate_score,
        gate_skipped=result.gate_skipped,
        sections_present=present_facets,
        sections_absent=missing_facets,
    )
