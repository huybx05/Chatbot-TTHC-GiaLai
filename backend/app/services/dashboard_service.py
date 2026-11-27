"""Build the admin dashboard overview snapshot."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, date, datetime
from typing import Any

from backend.app.schemas.dashboard import (
    DashboardAlert,
    DashboardAnalyticsResponse,
    DashboardComparison,
    DashboardCostPoint,
    DashboardCostStage,
    DashboardKpis,
    DashboardOverviewResponse,
    DashboardSeriesPoint,
    DashboardSourcePoint,
    DashboardStatusCounts,
    DashboardTopProcedure,
    DashboardTotals,
    DashboardWindow,
    RecentActivity,
    ServiceHealth,
)
from backend.app.services import dashboard_events, dashboard_queries

CACHE_TTL_S = 5.0
_CACHE: dict[str, tuple[float, DashboardOverviewResponse]] = {}
_ANALYTICS_CACHE: dict[str, tuple[float, DashboardAnalyticsResponse]] = {}


def invalidate_dashboard_caches() -> None:
    """Xóa cache ngay khi có message mới để dashboard không chờ TTL."""
    _CACHE.clear()
    _ANALYTICS_CACHE.clear()


def _cache_key(
    range_key: str,
    from_date: date | None,
    to_date: date | None,
) -> str:
    if range_key == "custom" and from_date and to_date:
        return f"custom:{from_date.isoformat()}:{to_date.isoformat()}"
    return range_key


def clear_cache() -> None:
    _CACHE.clear()
    _ANALYTICS_CACHE.clear()


def _float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _build_alerts(
    services: dict[str, dict[str, Any]],
    *,
    db_error: str = "",
) -> list[DashboardAlert]:
    alerts: list[DashboardAlert] = []
    if db_error:
        alerts.append(
            DashboardAlert(
                level="error",
                service="postgresql",
                message=f"Không đọc được snapshot PostgreSQL: {db_error}",
            )
        )
    for name, item in services.items():
        status = str(item.get("status") or "unknown")
        if status == "down":
            alerts.append(
                DashboardAlert(
                    level="error",
                    service=name,
                    message=f"{name} đang không phản hồi health check",
                )
            )
        elif status == "unknown":
            alerts.append(
                DashboardAlert(
                    level="info",
                    service=name,
                    message=str(item.get("detail") or f"{name} chưa kiểm tra"),
                )
            )
    return alerts


def build_response(
    *,
    range_key: str,
    start: datetime,
    end: datetime,
    metrics: dict[str, Any],
    services: dict[str, dict[str, Any]],
    db_error: str = "",
) -> DashboardOverviewResponse:
    counts = metrics.get("counts") or {}
    status_raw = metrics.get("status_counts") or {}
    latency = metrics.get("latency") or {}
    cost = metrics.get("cost") or {}

    total = int(status_raw.get("total") or 0)
    answered = int(status_raw.get("answered") or 0)
    status_counts = DashboardStatusCounts(
        answered=answered,
        clarify=int(status_raw.get("clarify") or 0),
        abstained=int(status_raw.get("abstained") or 0),
        error=int(status_raw.get("error") or 0),
        total=total,
    )
    answered_rate = round((answered / total) * 100, 2) if total else None
    cost_micro = int(cost.get("cost_micro_usd") or 0)

    kpis = DashboardKpis(
        active_users=int(counts.get("active_users") or 0),
        active_sessions=int(counts.get("active_sessions") or 0),
        active_guests=int(counts.get("active_guests") or 0),
        active_visitors=int(counts.get("active_visitors") or 0),
        questions_today=int(counts.get("questions_today") or 0),
        visits_today=int(counts.get("visits_today") or 0),
        answered_rate=answered_rate,
        p50_latency_ms=_float_or_none(latency.get("p50")),
        p95_latency_ms=_float_or_none(latency.get("p95")),
        average_latency_ms=_float_or_none(latency.get("average")),
        cost_today_usd=round(cost_micro / 1_000_000, 6),
        input_tokens_today=int(cost.get("input_tokens") or 0),
        output_tokens_today=int(cost.get("output_tokens") or 0),
    )

    service_items = {
        name: ServiceHealth(
            status=str(item.get("status") or "unknown"),
            latency_ms=_float_or_none(item.get("latency_ms")),
            checked_at=item.get("checked_at"),
            detail=str(item.get("detail") or ""),
        )
        for name, item in services.items()
    }
    partial = bool(db_error) or any(
        item.status == "down" for item in service_items.values()
    )

    recent = [
        RecentActivity(
            occurred_at=item["created_at"],
            status=str(item.get("status") or ""),
            latency_ms=_float_or_none(item.get("latency_ms")),
            source=str(item.get("source") or ""),
            procedure_code=str(item.get("procedure_code") or ""),
        )
        for item in (metrics.get("recent") or [])
        if item.get("created_at")
    ]

    return DashboardOverviewResponse(
        generated_at=datetime.now(UTC),
        status="partial" if partial else "ok",
        window=DashboardWindow(range=range_key, from_=start, to=end),
        kpis=kpis,
        status_counts=status_counts,
        services=service_items,
        alerts=_build_alerts(services, db_error=db_error),
        recent_activity=recent,
    )


async def get_overview(
    range_key: str = "24h",
    from_date: date | None = None,
    to_date: date | None = None,
) -> DashboardOverviewResponse:
    now_monotonic = time.monotonic()
    cache_key = _cache_key(range_key, from_date, to_date)
    cached = _CACHE.get(cache_key)
    if cached is not None and now_monotonic < cached[0]:
        return cached[1]

    start, end = dashboard_queries.resolve_window(range_key, from_date, to_date)
    metrics: dict[str, Any] = {}
    db_error = ""
    try:
        metrics = await asyncio.to_thread(
            dashboard_queries.fetch_postgres_metrics, start, end
        )
    except Exception as exc:  # noqa: BLE001
        db_error = type(exc).__name__
    services = await dashboard_queries.fetch_services()
    # Khi Redis presence đang bật, chỉ dùng heartbeat làm nguồn active visitor.
    # Không fallback page_view, vì page_view cũ có thể còn trong 5 phút và làm
    # admin vừa mở dashboard bị tính nhầm là người dùng chatbot.
    if dashboard_events.presence_enabled():
        presence = await asyncio.to_thread(dashboard_events.presence_count)
        metrics = {
            **metrics,
            "counts": {
                **(metrics.get("counts") or {}),
                "active_visitors": presence,
            },
        }
    result = build_response(
        range_key=range_key,
        start=start,
        end=end,
        metrics=metrics,
        services=services,
        db_error=db_error,
    )
    _CACHE[cache_key] = (now_monotonic + CACHE_TTL_S, result)
    return result


def _build_series(metrics: dict[str, Any]) -> list[DashboardSeriesPoint]:
    questions = {
        item["bucket"]: int(item["value"]) for item in metrics.get("questions", [])
    }
    questions_users = {
        item["bucket"]: int(item.get("users") or 0)
        for item in metrics.get("questions", [])
    }
    questions_guests = {
        item["bucket"]: int(item.get("guests") or 0)
        for item in metrics.get("questions", [])
    }
    visits = {item["bucket"]: int(item["value"]) for item in metrics.get("visits", [])}
    visits_users = {
        item["bucket"]: int(item.get("users") or 0)
        for item in metrics.get("visits", [])
    }
    visits_guests = {
        item["bucket"]: int(item.get("guests") or 0)
        for item in metrics.get("visits", [])
    }
    unique_visitors = {
        item["bucket"]: int(item["value"]) for item in metrics.get("unique_visitors", [])
    }
    unique_users = {
        item["bucket"]: int(item.get("users") or 0)
        for item in metrics.get("unique_visitors", [])
    }
    unique_guests = {
        item["bucket"]: int(item.get("guests") or 0)
        for item in metrics.get("unique_visitors", [])
    }
    assistant = {
        item["bucket"]: item
        for item in metrics.get("assistant", [])
    }
    buckets = list(metrics.get("buckets") or [])
    if not buckets:
        buckets = sorted(
            set(questions)
            | set(visits)
            | set(unique_visitors)
            | set(assistant)
        )
    result: list[DashboardSeriesPoint] = []
    for bucket in buckets:
        item = assistant.get(bucket, {})
        result.append(
            DashboardSeriesPoint(
                bucket=bucket,
                questions=questions.get(bucket, 0),
                questions_users=questions_users.get(bucket, 0),
                questions_guests=questions_guests.get(bucket, 0),
                visits=visits.get(bucket, 0),
                visits_users=visits_users.get(bucket, 0),
                visits_guests=visits_guests.get(bucket, 0),
                unique_visitors=unique_visitors.get(bucket, 0),
                unique_users=unique_users.get(bucket, 0),
                unique_guests=unique_guests.get(bucket, 0),
                answered=int(item.get("answered") or 0),
                total=int(item.get("total") or 0),
                p50_latency_ms=_float_or_none(item.get("p50")),
                p95_latency_ms=_float_or_none(item.get("p95")),
                ttft_p50_ms=_float_or_none(item.get("ttft_p50")),
                ttft_p95_ms=_float_or_none(item.get("ttft_p95")),
            )
        )
    return result


def _build_cost_series(metrics: dict[str, Any]) -> list[DashboardCostPoint]:
    buckets = list(metrics.get("buckets") or [])
    raw = {
        item["bucket"]: item
        for item in metrics.get("cost_series", [])
        if item.get("bucket")
    }
    if not buckets:
        buckets = sorted(raw)
    result: list[DashboardCostPoint] = []
    for bucket in buckets:
        item = raw.get(bucket, {})
        result.append(
            DashboardCostPoint(
                bucket=bucket,
                cost_usd=round(int(item.get("cost_micro_usd") or 0) / 1_000_000, 6),
                input_tokens=int(item.get("input_tokens") or 0),
                output_tokens=int(item.get("output_tokens") or 0),
            )
        )
    return result


def _delta(current: float | None, previous: float | None) -> float | None:
    if current is None or previous is None or previous == 0:
        return None
    return round((current - previous) / previous * 100, 1)


def _totals(raw: dict[str, Any]) -> DashboardTotals:
    answered = int(raw.get("answered") or 0)
    total = int(raw.get("assistant_total") or 0)
    return DashboardTotals(
        unique_visitors=int(raw.get("unique_visitors") or 0),
        unique_users=int(raw.get("unique_users") or 0),
        unique_guests=int(raw.get("unique_guests") or 0),
        visits=int(raw.get("visits") or 0),
        visits_users=int(raw.get("visits_users") or 0),
        visits_guests=int(raw.get("visits_guests") or 0),
        questions=int(raw.get("questions") or 0),
        questions_users=int(raw.get("questions_users") or 0),
        questions_guests=int(raw.get("questions_guests") or 0),
        sessions=int(raw.get("sessions") or 0),
        assistant_total=total,
        answered=answered,
        answered_rate=round(answered / total * 100, 2) if total else None,
        p95_latency_ms=_float_or_none(raw.get("p95")),
        ttft_p50_ms=_float_or_none(raw.get("ttft_p50")),
        ttft_p95_ms=_float_or_none(raw.get("ttft_p95")),
        cost_usd=round(int(raw.get("cost_micro_usd") or 0) / 1_000_000, 6),
    )


def build_analytics(
    *,
    range_key: str,
    start: datetime,
    end: datetime,
    metrics: dict[str, Any],
) -> DashboardAnalyticsResponse:
    sources = [
        DashboardSourcePoint(
            source=str(item.get("source") or "khác"),
            count=int(item.get("total") or 0),
            errors=int(item.get("errors") or 0),
            error_rate=round(
                int(item.get("errors") or 0) / int(item["total"]) * 100, 2
            ) if int(item.get("total") or 0) else None,
            p50_latency_ms=_float_or_none(item.get("p50")),
            p95_latency_ms=_float_or_none(item.get("p95")),
        )
        for item in metrics.get("sources", [])
    ]
    cost_series = _build_cost_series(metrics)
    cost_by_stage = [
        DashboardCostStage(
            stage=str(item.get("stage") or "khác"),
            cost_usd=round(int(item.get("cost_micro_usd") or 0) / 1_000_000, 6),
            calls=int(item.get("calls") or 0),
            tokens=int(item.get("tokens") or 0),
        )
        for item in metrics.get("cost_by_stage", [])
    ]
    current = _totals(metrics.get("current") or {})
    previous = _totals(metrics.get("previous") or {})
    questions_per_session = (
        round(current.questions / current.sessions, 2) if current.sessions else None
    )
    comparison = DashboardComparison(
        current=current,
        previous=previous,
        unique_visitors_delta=_delta(current.unique_visitors, previous.unique_visitors),
        unique_users_delta=_delta(current.unique_users, previous.unique_users),
        unique_guests_delta=_delta(current.unique_guests, previous.unique_guests),
        visits_delta=_delta(current.visits, previous.visits),
        questions_delta=_delta(current.questions, previous.questions),
        sessions_delta=_delta(current.sessions, previous.sessions),
        answered_rate_delta=(
            round(current.answered_rate - previous.answered_rate, 2)
            if current.answered_rate is not None and previous.answered_rate is not None
            else None
        ),
        p95_latency_delta=_delta(current.p95_latency_ms, previous.p95_latency_ms),
        cost_delta=_delta(current.cost_usd, previous.cost_usd),
    )
    return DashboardAnalyticsResponse(
        generated_at=datetime.now(UTC),
        window=DashboardWindow(range=range_key, from_=start, to=end),
        bucket_unit=str(metrics.get("bucket_unit") or "hour"),
        series=_build_series(metrics),
        unique_visitors=current.unique_visitors,
        unique_users=current.unique_users,
        unique_guests=current.unique_guests,
        visits_users=current.visits_users,
        visits_guests=current.visits_guests,
        questions_users=current.questions_users,
        questions_guests=current.questions_guests,
        questions_per_session=questions_per_session,
        ttft_p50_ms=current.ttft_p50_ms,
        ttft_p95_ms=current.ttft_p95_ms,
        sources=sources,
        top_procedures=[
            DashboardTopProcedure(
                procedure_code=str(item.get("procedure_code") or ""),
                procedure_name=str(item.get("procedure_name") or ""),
                count=int(item.get("total") or 0),
            )
            for item in metrics.get("top_procedures", [])
        ],
        cost_series=cost_series,
        cost_by_stage=cost_by_stage,
        comparison=comparison,
    )


async def get_analytics(
    range_key: str = "24h",
    from_date: date | None = None,
    to_date: date | None = None,
) -> DashboardAnalyticsResponse:
    now_monotonic = time.monotonic()
    cache_key = _cache_key(range_key, from_date, to_date)
    cached = _ANALYTICS_CACHE.get(cache_key)
    if cached is not None and now_monotonic < cached[0]:
        return cached[1]
    start, end = dashboard_queries.resolve_window(range_key, from_date, to_date)
    metrics = await asyncio.to_thread(
        dashboard_queries.fetch_dashboard_analytics, start, end, range_key
    )
    result = build_analytics(
        range_key=range_key,
        start=start,
        end=end,
        metrics=metrics,
    )
    _ANALYTICS_CACHE[cache_key] = (now_monotonic + CACHE_TTL_S, result)
    return result
