"""Đếm lượt mở trang người dân, lưu lịch sử trong audit_logs."""

from __future__ import annotations

import ipaddress
import json

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from backend.app.auth.dependencies import OptionalUser
from backend.app.db.postgres import engine
from backend.app.services import dashboard_events

router = APIRouter(prefix="/visits", tags=["visits"])


class VisitPayload(BaseModel):
    visitor_id: str | None = Field(default=None, max_length=128)


def _client_ip(request: Request) -> str | None:
    raw = request.client.host if request.client else None
    if not raw:
        return None
    try:
        return str(ipaddress.ip_address(raw))
    except ValueError:
        return None


@router.post("")
def record_page_visit(
    request: Request,
    user: OptionalUser,
    payload: VisitPayload | None = None,
) -> dict[str, bool]:
    """Ghi một lượt truy cập; gọi khi trang chat người dân được mở."""
    visitor_id = (payload.visitor_id if payload else None) or ""
    visitor_id = visitor_id.strip()[:128]
    detail = {"visitor_id": visitor_id} if visitor_id else {}
    user_id = int(user["id"]) if user else None
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO audit_logs (
                    user_id, action, entity, entity_id, ip_address, detail
                )
                VALUES (
                    :user_id, 'page_view', 'client_chat', 'chat_page',
                    :ip, CAST(:detail AS jsonb)
                )
                """
            ),
            {
                "user_id": user_id,
                "ip": _client_ip(request),
                "detail": json.dumps(detail),
            },
        )
        visits_today = int(
            conn.execute(
                text(
                    """
                    SELECT COUNT(*) FROM audit_logs
                    WHERE action = 'page_view'
                      AND created_at >= DATE_TRUNC('day', NOW())
                    """
                )
            ).scalar_one()
        )
    dashboard_events.publish_event(
        "visit.created",
        {"visits_today": visits_today},
    )
    return {"recorded": True}
