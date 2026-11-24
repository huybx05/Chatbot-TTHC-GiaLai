"""Admin dashboard API: snapshot, analytics and SSE."""

from __future__ import annotations

import asyncio
import json
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse

from backend.app.auth.dependencies import require_admin
from backend.app.schemas.dashboard import (
    DashboardAnalyticsResponse,
    DashboardOverviewResponse,
)
from backend.app.services import dashboard_events, dashboard_queries, dashboard_service

router = APIRouter(
    tags=["admin-dashboard"],
    dependencies=[Depends(require_admin)],
)

RangeKey = Literal["1h", "24h", "7d", "30d", "90d", "custom"]


def _validate_window(
    range_key: RangeKey,
    from_date: date | None,
    to_date: date | None,
) -> None:
    try:
        dashboard_queries.resolve_window(range_key, from_date, to_date)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.get("/dashboard/overview", response_model=DashboardOverviewResponse)
async def dashboard_overview(
    range_key: Annotated[RangeKey, Query(alias="range")] = "24h",
    from_date: Annotated[date | None, Query(alias="from")] = None,
    to_date: Annotated[date | None, Query(alias="to")] = None,
) -> DashboardOverviewResponse:
    _validate_window(range_key, from_date, to_date)
    return await dashboard_service.get_overview(range_key, from_date, to_date)


def _sse(event: str, payload: dict) -> str:
    return (
        f"event: {event}\n"
        f"data: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"
    )


@router.get("/dashboard/events")
async def dashboard_event_stream(
    request: Request,
    range_key: Annotated[RangeKey, Query(alias="range")] = "24h",
    from_date: Annotated[date | None, Query(alias="from")] = None,
    to_date: Annotated[date | None, Query(alias="to")] = None,
) -> StreamingResponse:
    _validate_window(range_key, from_date, to_date)

    async def generate():
        snapshot = await dashboard_service.get_overview(
            range_key, from_date, to_date
        )
        yield _sse(
            "dashboard.snapshot",
            snapshot.model_dump(mode="json", by_alias=True),
        )

        queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=100)

        async def pump_events() -> None:
            try:
                async for event in dashboard_events.subscribe_events():
                    if queue.full():
                        try:
                            queue.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                    await queue.put(event)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                return

        task = asyncio.create_task(pump_events())
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=5)
                except TimeoutError:
                    snapshot = await dashboard_service.get_overview(
                        range_key, from_date, to_date
                    )
                    yield _sse(
                        "dashboard.snapshot",
                        snapshot.model_dump(mode="json", by_alias=True),
                    )
                    continue
                yield _sse(str(event.get("event") or "message"), event)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/dashboard/analytics", response_model=DashboardAnalyticsResponse)
async def dashboard_analytics(
    range_key: Annotated[RangeKey, Query(alias="range")] = "24h",
    from_date: Annotated[date | None, Query(alias="from")] = None,
    to_date: Annotated[date | None, Query(alias="to")] = None,
) -> DashboardAnalyticsResponse:
    _validate_window(range_key, from_date, to_date)
    return await dashboard_service.get_analytics(range_key, from_date, to_date)
