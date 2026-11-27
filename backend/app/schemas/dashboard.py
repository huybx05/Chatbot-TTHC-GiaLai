"""Pydantic contracts for the admin dashboard overview."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class DashboardWindow(BaseModel):
    range: str
    from_: datetime = Field(alias="from")
    to: datetime

    model_config = {"populate_by_name": True}


class DashboardKpis(BaseModel):
    active_users: int = 0
    active_sessions: int = 0
    active_guests: int = 0
    active_visitors: int = 0
    questions_today: int = 0
    visits_today: int = 0
    answered_rate: float | None = None
    p50_latency_ms: float | None = None
    p95_latency_ms: float | None = None
    average_latency_ms: float | None = None
    cost_today_usd: float = 0.0
    input_tokens_today: int = 0
    output_tokens_today: int = 0


class DashboardStatusCounts(BaseModel):
    answered: int = 0
    clarify: int = 0
    abstained: int = 0
    error: int = 0
    total: int = 0


class ServiceHealth(BaseModel):
    status: Literal["ok", "warn", "down", "unknown"] = "unknown"
    latency_ms: float | None = None
    checked_at: datetime | None = None
    detail: str = ""


class DashboardAlert(BaseModel):
    level: Literal["info", "warn", "error"] = "info"
    service: str = ""
    message: str


class RecentActivity(BaseModel):
    occurred_at: datetime
    status: str = ""
    latency_ms: float | None = None
    source: str = ""
    procedure_code: str = ""


class DashboardOverviewResponse(BaseModel):
    generated_at: datetime
    status: Literal["ok", "partial"] = "ok"
    window: DashboardWindow
    kpis: DashboardKpis
    status_counts: DashboardStatusCounts
    services: dict[str, ServiceHealth] = Field(default_factory=dict)
    alerts: list[DashboardAlert] = Field(default_factory=list)
    recent_activity: list[RecentActivity] = Field(default_factory=list)


class DashboardSeriesPoint(BaseModel):
    bucket: datetime
    questions: int = 0
    questions_users: int = 0
    questions_guests: int = 0
    visits: int = 0
    visits_users: int = 0
    visits_guests: int = 0
    unique_visitors: int = 0
    unique_users: int = 0
    unique_guests: int = 0
    answered: int = 0
    total: int = 0
    p50_latency_ms: float | None = None
    p95_latency_ms: float | None = None
    ttft_p50_ms: float | None = None
    ttft_p95_ms: float | None = None


class DashboardSourcePoint(BaseModel):
    source: str
    count: int
    errors: int = 0
    error_rate: float | None = None
    p50_latency_ms: float | None = None
    p95_latency_ms: float | None = None


class DashboardTopProcedure(BaseModel):
    procedure_code: str
    procedure_name: str
    count: int


class DashboardTotals(BaseModel):
    unique_visitors: int = 0
    unique_users: int = 0
    unique_guests: int = 0
    visits: int = 0
    visits_users: int = 0
    visits_guests: int = 0
    questions: int = 0
    questions_users: int = 0
    questions_guests: int = 0
    sessions: int = 0
    assistant_total: int = 0
    answered: int = 0
    answered_rate: float | None = None
    p95_latency_ms: float | None = None
    ttft_p50_ms: float | None = None
    ttft_p95_ms: float | None = None
    cost_usd: float = 0.0


class DashboardComparison(BaseModel):
    current: DashboardTotals
    previous: DashboardTotals
    unique_visitors_delta: float | None = None
    unique_users_delta: float | None = None
    unique_guests_delta: float | None = None
    visits_delta: float | None = None
    questions_delta: float | None = None
    sessions_delta: float | None = None
    answered_rate_delta: float | None = None
    p95_latency_delta: float | None = None
    cost_delta: float | None = None


class DashboardCostPoint(BaseModel):
    bucket: datetime
    cost_usd: float
    input_tokens: int
    output_tokens: int


class DashboardCostStage(BaseModel):
    stage: str
    cost_usd: float
    calls: int
    tokens: int


class DashboardAnalyticsResponse(BaseModel):
    generated_at: datetime
    window: DashboardWindow
    bucket_unit: str
    series: list[DashboardSeriesPoint]
    unique_visitors: int = 0
    unique_users: int = 0
    unique_guests: int = 0
    visits_users: int = 0
    visits_guests: int = 0
    questions_users: int = 0
    questions_guests: int = 0
    questions_per_session: float | None = None
    ttft_p50_ms: float | None = None
    ttft_p95_ms: float | None = None
    sources: list[DashboardSourcePoint]
    top_procedures: list[DashboardTopProcedure] = Field(default_factory=list)
    cost_series: list[DashboardCostPoint]
    cost_by_stage: list[DashboardCostStage]
    comparison: DashboardComparison
