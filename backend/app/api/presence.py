"""Public presence heartbeat for dashboard active-visitor count."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field

from backend.app.services import dashboard_events

router = APIRouter(prefix="/presence", tags=["presence"])


class PresencePing(BaseModel):
    visitor_id: str = Field(min_length=8, max_length=128)
    tab_id: str = Field(min_length=8, max_length=128)


@router.post("/ping")
def presence_ping(payload: PresencePing) -> dict[str, int]:
    return {
        "active_visitors": dashboard_events.ping_presence(
            payload.visitor_id, payload.tab_id
        )
    }


@router.post("/leave")
def presence_leave(payload: PresencePing) -> dict[str, int]:
    return {
        "active_visitors": dashboard_events.leave_presence(
            payload.visitor_id, payload.tab_id
        )
    }
