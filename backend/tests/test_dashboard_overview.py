"""Phase 1 dashboard snapshot tests."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from backend.app.api import admin_dashboard
from backend.app.auth.dependencies import require_admin
from backend.app.main import app
from backend.app.schemas.dashboard import DashboardOverviewResponse
from backend.app.services import dashboard_queries, dashboard_service
from fastapi.testclient import TestClient


def _services(status: str = "ok") -> dict:
    return {
        "postgresql": {"status": status, "latency_ms": 2.0, "checked_at": None, "detail": ""},
        "redis": {"status": "ok", "latency_ms": 1.0, "checked_at": None, "detail": ""},
        "neo4j": {"status": "ok", "latency_ms": 3.0, "checked_at": None, "detail": ""},
        "elasticsearch": {"status": "ok", "latency_ms": 4.0, "checked_at": None, "detail": ""},
        "qdrant": {"status": "ok", "latency_ms": 2.0, "checked_at": None, "detail": ""},
    }


def _metrics() -> dict:
    return {
        "counts": {
            "active_users": 3,
            "active_sessions": 4,
            "active_guests": 1,
            "active_visitors": 5,
            "questions_today": 12,
            "visits_today": 30,
        },
        "status_counts": {
            "answered": 8,
            "clarify": 1,
            "abstained": 1,
            "error": 0,
            "total": 10,
        },
        "latency": {"p50": 1200.0, "p95": 3200.0, "average": 1800.0},
        "cost": {"cost_micro_usd": 500000, "input_tokens": 1000, "output_tokens": 200},
        "recent": [],
    }


def test_invalidate_dashboard_caches_clears_both_caches() -> None:
    dashboard_service._CACHE["__test__"] = (float("inf"), object())
    dashboard_service._ANALYTICS_CACHE["__test__"] = (float("inf"), object())
    dashboard_service.invalidate_dashboard_caches()
    assert dashboard_service._CACHE == {}
    assert dashboard_service._ANALYTICS_CACHE == {}


def test_overview_no_data_returns_null_not_zero() -> None:
    now = datetime.now(UTC)
    result = dashboard_service.build_response(
        range_key="24h",
        start=now,
        end=now,
        metrics={},
        services=_services(),
    )
    assert isinstance(result, DashboardOverviewResponse)
    assert result.status == "ok"
    assert result.kpis.answered_rate is None
    assert result.kpis.p50_latency_ms is None
    assert result.kpis.cost_today_usd == 0.0


def test_overview_partial_when_service_down() -> None:
    now = datetime.now(UTC)
    result = dashboard_service.build_response(
        range_key="1h",
        start=now,
        end=now,
        metrics=_metrics(),
        services=_services("down"),
    )
    assert result.status == "partial"
    assert any(item.level == "error" for item in result.alerts)
    assert result.kpis.answered_rate == 80.0
    assert result.kpis.cost_today_usd == 0.5


def test_overview_uses_requested_range(monkeypatch) -> None:
    now = datetime.now(UTC)

    monkeypatch.setattr(
        dashboard_queries,
        "resolve_window",
        lambda value, *_: (now, now),
    )
    monkeypatch.setattr(
        dashboard_queries,
        "fetch_postgres_metrics",
        lambda start, end: _metrics(),
    )
    monkeypatch.setattr(dashboard_service.dashboard_events, "presence_enabled", lambda: False)

    async def fake_services():
        return _services()

    monkeypatch.setattr(dashboard_queries, "fetch_services", fake_services)

    result = asyncio.run(dashboard_service.get_overview("7d"))
    assert result.window.range == "7d"
    assert result.kpis.active_users == 3
    assert result.kpis.active_visitors == 5
    assert result.kpis.p95_latency_ms == 3200.0


def test_overview_endpoint_serializes_window_and_auth(monkeypatch) -> None:
    now = datetime.now(UTC)
    response = dashboard_service.build_response(
        range_key="1h",
        start=now,
        end=now,
        metrics=_metrics(),
        services=_services(),
    )

    async def fake_overview(
        range_key: str, from_date=None, to_date=None
    ):
        assert range_key == "1h"
        assert from_date is None
        assert to_date is None
        return response

    monkeypatch.setattr(admin_dashboard.dashboard_service, "get_overview", fake_overview)
    app.dependency_overrides[require_admin] = lambda: {"id": "test", "role": "admin"}
    try:
        with TestClient(app) as client:
            result = client.get("/api/admin/dashboard/overview?range=1h")
    finally:
        app.dependency_overrides.clear()

    assert result.status_code == 200
    body = result.json()
    assert body["window"]["range"] == "1h"
    assert body["kpis"]["active_users"] == 3
    assert body["services"]["postgresql"]["status"] == "ok"


def test_analytics_builds_series_and_cost() -> None:
    now = datetime.now(UTC)
    result = dashboard_service.build_analytics(
        range_key="24h",
        start=now,
        end=now,
        metrics={
            "bucket_unit": "hour",
            "questions": [{"bucket": now, "value": 7}],
            "visits": [{"bucket": now, "value": 3}],
            "assistant": [
                {
                    "bucket": now,
                    "total": 5,
                    "answered": 4,
                    "p50": 450.0,
                    "p95": 900.0,
                }
            ],
            "sources": [{"source": "graph", "total": 4}],
            "cost_series": [
                {
                    "bucket": now,
                    "cost_micro_usd": 1_500_000,
                    "input_tokens": 100,
                    "output_tokens": 20,
                }
            ],
            "cost_by_stage": [
                {
                    "stage": "answer",
                    "cost_micro_usd": 1_500_000,
                    "calls": 2,
                    "tokens": 120,
                }
            ],
        },
    )
    assert result.series[0].questions == 7
    assert result.series[0].visits == 3
    assert result.series[0].p95_latency_ms == 900.0
    assert result.sources[0].source == "graph"
    assert result.cost_series[0].cost_usd == 1.5
    assert result.cost_by_stage[0].calls == 2


def test_analytics_splits_users_and_guests() -> None:
    now = datetime.now(UTC)
    result = dashboard_service.build_analytics(
        range_key="24h",
        start=now,
        end=now,
        metrics={
            "bucket_unit": "hour",
            "series": [],
            "questions": [
                {"bucket": now, "value": 30, "users": 18, "guests": 12}
            ],
            "visits": [
                {"bucket": now, "value": 20, "users": 12, "guests": 8}
            ],
            "unique_visitors": [
                {"bucket": now, "value": 10, "users": 6, "guests": 4}
            ],
            "current": {
                "unique_visitors": 10,
                "unique_users": 6,
                "unique_guests": 4,
                "visits": 20,
                "visits_users": 12,
                "visits_guests": 8,
                "questions": 30,
                "questions_users": 18,
                "questions_guests": 12,
                "sessions": 6,
            },
            "previous": {
                "unique_visitors": 5,
                "unique_users": 3,
                "unique_guests": 2,
                "visits": 10,
                "visits_users": 6,
                "visits_guests": 4,
                "questions": 15,
                "questions_users": 9,
                "questions_guests": 6,
                "sessions": 3,
            },
        },
    )
    point = result.series[0]
    assert point.questions_users == 18
    assert point.questions_guests == 12
    assert point.visits_users == 12
    assert point.visits_guests == 8
    assert point.unique_users == 6
    assert point.unique_guests == 4
    assert result.unique_users == 6
    assert result.unique_guests == 4
    assert result.comparison.unique_users_delta == 100.0
    assert result.comparison.unique_guests_delta == 100.0


def test_analytics_builds_comparison_and_ttft() -> None:
    now = datetime.now(UTC)
    result = dashboard_service.build_analytics(
        range_key="7d",
        start=now,
        end=now,
        metrics={
            "bucket_unit": "day",
            "current": {
                "unique_visitors": 10,
                "visits": 20,
                "questions": 30,
                "sessions": 6,
                "assistant_total": 25,
                "answered": 20,
                "p95": 900,
                "ttft_p50": 100,
                "ttft_p95": 300,
                "cost_micro_usd": 2_000_000,
            },
            "previous": {
                "unique_visitors": 5,
                "visits": 10,
                "questions": 15,
                "sessions": 3,
                "assistant_total": 10,
                "answered": 5,
                "p95": 600,
                "ttft_p50": 50,
                "ttft_p95": 150,
                "cost_micro_usd": 1_000_000,
            },
        },
    )
    assert result.unique_visitors == 10
    assert result.questions_per_session == 5.0
    assert result.ttft_p95_ms == 300.0
    assert result.comparison.current.answered_rate == 80.0
    assert result.comparison.unique_visitors_delta == 100.0
    assert result.comparison.answered_rate_delta == 30.0


def test_custom_window_uses_vietnam_day_boundaries() -> None:
    today = datetime.now(UTC).date()
    from_date = today - timedelta(days=2)
    start, end = dashboard_queries.resolve_window("custom", from_date, today)
    assert start.utcoffset() == timedelta(0)
    assert end - start == timedelta(days=3)
    assert (start + timedelta(hours=7)).date() == from_date


def test_custom_window_validation() -> None:
    today = datetime.now(UTC).date()
    with pytest.raises(ValueError):
        dashboard_queries.resolve_window("custom", today, today - timedelta(days=1))
    with pytest.raises(ValueError):
        dashboard_queries.resolve_window("custom", None, today)
    with pytest.raises(ValueError):
        dashboard_queries.resolve_window("6h")


def test_bucket_units_for_ranges() -> None:
    now = datetime.now(UTC)
    assert dashboard_queries.choose_bucket("1h", now - timedelta(hours=1), now)[0] == "minute"
    assert dashboard_queries.choose_bucket("24h", now - timedelta(hours=24), now)[0] == "hour"
    assert dashboard_queries.choose_bucket("30d", now - timedelta(days=30), now)[0] == "day"
    assert dashboard_queries.choose_bucket("90d", now - timedelta(days=90), now)[0] == "week"
