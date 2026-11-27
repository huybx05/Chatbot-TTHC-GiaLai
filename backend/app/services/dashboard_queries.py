"""Read-only queries and health checks for the admin dashboard."""

from __future__ import annotations

import asyncio
import socket
import time
from datetime import UTC, date, datetime, timedelta
from datetime import time as dt_time
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import redis
from elasticsearch import Elasticsearch
from qdrant_client import QdrantClient
from sqlalchemy import text

from backend.app.config import settings
from backend.app.db.neo4j import driver
from backend.app.db.postgres import engine

LOCAL_TIMEZONE = ZoneInfo("Asia/Ho_Chi_Minh")
MAX_CUSTOM_DAYS = 365
RANGE_DELTAS = {
    "1h": timedelta(hours=1),
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
    "90d": timedelta(days=90),
}


def resolve_window(
    range_key: str,
    from_date: date | None = None,
    to_date: date | None = None,
) -> tuple[datetime, datetime]:
    """Trả khoảng UTC; custom dùng ngày trọn vẹn theo giờ Việt Nam."""
    now = datetime.now(UTC)
    if range_key != "custom":
        delta = RANGE_DELTAS.get(range_key)
        if delta is None:
            raise ValueError("Khoảng thời gian không hợp lệ.")
        return now - delta, now

    if from_date is None or to_date is None:
        raise ValueError("Khoảng thời gian tùy chỉnh cần ngày bắt đầu và kết thúc.")
    if from_date > to_date:
        raise ValueError("Ngày bắt đầu phải nhỏ hơn hoặc bằng ngày kết thúc.")
    if (to_date - from_date).days + 1 > MAX_CUSTOM_DAYS:
        raise ValueError(f"Khoảng tùy chỉnh tối đa {MAX_CUSTOM_DAYS} ngày.")
    today_local = now.astimezone(LOCAL_TIMEZONE).date()
    if to_date > today_local:
        raise ValueError("Không được chọn ngày trong tương lai.")
    start = datetime.combine(from_date, dt_time.min, tzinfo=LOCAL_TIMEZONE).astimezone(UTC)
    end = datetime.combine(
        to_date + timedelta(days=1), dt_time.min, tzinfo=LOCAL_TIMEZONE
    ).astimezone(UTC)
    return start, end


def choose_bucket(range_key: str, start: datetime, end: datetime) -> tuple[str, str]:
    if range_key == "1h":
        return "minute", "1 minute"
    if range_key == "24h":
        return "hour", "1 hour"
    if range_key == "7d":
        return "day", "1 day"
    if range_key == "30d":
        return "day", "1 day"
    if range_key == "90d":
        return "week", "1 week"
    span = end - start
    if span <= timedelta(hours=2):
        return "minute", "1 minute"
    if span <= timedelta(hours=48):
        return "hour", "1 hour"
    if span <= timedelta(days=90):
        return "day", "1 day"
    return "week", "1 week"


def fetch_buckets(start: datetime, end: datetime, unit: str, interval: str) -> list[datetime]:
    """Sinh đủ bucket, kể cả khoảng không có hoạt động."""
    bucket_end = end - timedelta(microseconds=1)
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT generate_series(
                  date_trunc(:unit, :start),
                  date_trunc(:unit, :end),
                  CAST(:interval AS interval)
                ) AS bucket
                """
            ),
            {"unit": unit, "start": start, "end": bucket_end, "interval": interval},
        ).scalars().all()
    return [item for item in rows if isinstance(item, datetime)]


def _row_to_dict(row: Any) -> dict[str, Any]:
    return dict(row) if row is not None else {}


def fetch_postgres_metrics(start: datetime, end: datetime) -> dict[str, Any]:
    """Snapshot business metrics in one connection."""
    with engine.connect() as conn:
        counts = conn.execute(
            text(
                """
                SELECT
                  (SELECT COUNT(*) FROM procedures)::int AS procedures,
                  (SELECT COUNT(*) FROM procedure_sections)::int AS sections,
                  (SELECT COUNT(*) FROM faq)::int AS faq,
                  (SELECT COUNT(*) FROM faq WHERE status = 'ready')::int AS faq_ready,
                  (SELECT COUNT(*) FROM users)::int AS users_total,
                  (SELECT COUNT(*) FROM users WHERE role = 'client')::int AS users_client,
                  (
                    SELECT COUNT(*) FROM chat_sessions
                    WHERE deleted_at IS NULL
                  )::int AS sessions_total,
                  (
                    SELECT COUNT(*) FROM chat_sessions
                    WHERE deleted_at IS NULL
                      AND (
                        (user_id IS NOT NULL AND updated_at >= NOW() - INTERVAL '5 minutes')
                        OR (user_id IS NULL AND expires_at > NOW())
                      )
                  )::int AS active_sessions,
                  (
                    SELECT COUNT(DISTINCT user_id) FROM chat_sessions
                    WHERE deleted_at IS NULL
                      AND user_id IS NOT NULL
                      AND updated_at >= NOW() - INTERVAL '5 minutes'
                  )::int AS active_users,
                  (
                    SELECT COUNT(*) FROM chat_sessions
                    WHERE deleted_at IS NULL
                      AND user_id IS NULL AND expires_at > NOW()
                  )::int AS active_guests,
                  (
                    SELECT COUNT(DISTINCT COALESCE(
                      NULLIF(detail ->> 'visitor_id', ''),
                      NULLIF(host(ip_address), ''),
                      id::text
                    ))
                    FROM audit_logs
                    WHERE action = 'page_view'
                      AND created_at >= NOW() - INTERVAL '5 minutes'
                  )::int AS active_visitors,
                  (
                    SELECT COUNT(*) FROM chat_messages m
                    JOIN chat_sessions s ON s.id = m.session_id
                    WHERE s.deleted_at IS NULL
                      AND m.role = 'user'
                      AND m.created_at >= DATE_TRUNC('day', NOW())
                  )::int AS questions_today,
                  (
                    SELECT COUNT(*) FROM chat_messages m
                    JOIN chat_sessions s ON s.id = m.session_id
                    WHERE s.deleted_at IS NULL
                      AND m.role = 'user'
                      AND m.created_at >= :start
                  )::int AS questions_window,
                  (
                    SELECT COUNT(*) FROM audit_logs
                    WHERE action = 'page_view' AND created_at >= DATE_TRUNC('day', NOW())
                  )::int AS visits_today,
                  (
                    SELECT COUNT(*) FROM audit_logs
                    WHERE action = 'page_view'
                  )::int AS visits_total
                """
            ),
            {"start": start},
        ).mappings().one()

        status_counts = conn.execute(
            text(
                """
                SELECT
                  COUNT(*) FILTER (
                    WHERE COALESCE(m.metadata ->> 'status', '') = 'answered'
                  )::int AS answered,
                  COUNT(*) FILTER (
                    WHERE COALESCE(m.metadata ->> 'status', '') = 'clarify'
                  )::int AS clarify,
                  COUNT(*) FILTER (
                    WHERE COALESCE(m.metadata ->> 'status', '') = 'abstained'
                  )::int AS abstained,
                  COUNT(*) FILTER (
                    WHERE COALESCE(m.metadata ->> 'status', '') = 'error'
                  )::int AS error,
                  COUNT(*)::int AS total
                FROM chat_messages m
                JOIN chat_sessions s ON s.id = m.session_id
                WHERE s.deleted_at IS NULL
                  AND m.role = 'assistant'
                  AND m.created_at >= :start
                """
            ),
            {"start": start},
        ).mappings().one()

        latency = conn.execute(
            text(
                r"""
                WITH measured AS (
                  SELECT (m.metadata ->> 'total_ms')::float AS ms
                  FROM chat_messages m
                  JOIN chat_sessions s ON s.id = m.session_id
                  WHERE s.deleted_at IS NULL
                    AND m.role = 'assistant'
                    AND m.created_at >= :start
                    AND m.metadata ->> 'total_ms' ~ '^[0-9]+(\.[0-9]+)?$'
                )
                SELECT
                  percentile_cont(0.5) WITHIN GROUP (ORDER BY ms) AS p50,
                  percentile_cont(0.95) WITHIN GROUP (ORDER BY ms) AS p95,
                  AVG(ms) AS average
                FROM measured
                """
            ),
            {"start": start},
        ).mappings().one()

        cost = conn.execute(
            text(
                """
                SELECT
                  COALESCE(SUM(cost_micro_usd), 0)::bigint AS cost_micro_usd,
                  COALESCE(SUM(input_tokens), 0)::bigint AS input_tokens,
                  COALESCE(SUM(output_tokens), 0)::bigint AS output_tokens,
                  COUNT(*)::int AS calls
                FROM ai_usage_events
                WHERE occurred_at >= DATE_TRUNC('day', NOW())
                """
            )
        ).mappings().one()

        recent = conn.execute(
            text(
                r"""
                SELECT
                  m.created_at,
                  COALESCE(m.metadata ->> 'status', '') AS status,
                  CASE
                    WHEN m.metadata ->> 'total_ms' ~ '^[0-9]+(\.[0-9]+)?$'
                    THEN (m.metadata ->> 'total_ms')::float
                    ELSE NULL
                  END AS latency_ms,
                  COALESCE(m.metadata ->> 'source', '') AS source,
                  COALESCE(m.metadata -> 'procedure' ->> 'procedure_code', '') AS procedure_code
                FROM chat_messages m
                JOIN chat_sessions s ON s.id = m.session_id
                WHERE s.deleted_at IS NULL
                  AND m.role = 'assistant'
                  AND m.created_at >= :start
                ORDER BY m.created_at DESC
                LIMIT 10
                """
            ),
            {"start": start},
        ).mappings().all()

    return {
        "counts": _row_to_dict(counts),
        "status_counts": _row_to_dict(status_counts),
        "latency": _row_to_dict(latency),
        "cost": _row_to_dict(cost),
        "recent": [dict(item) for item in recent],
    }


def _health(
    status: str,
    started: float,
    *,
    detail: str = "",
) -> dict[str, Any]:
    return {
        "status": status,
        "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        "checked_at": datetime.now(UTC),
        "detail": detail,
    }


def _check_postgres() -> dict[str, Any]:
    started = time.perf_counter()
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return _health("ok", started)
    except Exception as exc:  # noqa: BLE001
        return _health("down", started, detail=type(exc).__name__)


def _check_redis() -> dict[str, Any]:
    started = time.perf_counter()
    if not settings.redis_url:
        return {
            "status": "unknown",
            "latency_ms": None,
            "checked_at": datetime.now(UTC),
            "detail": "REDIS_URL chưa cấu hình",
        }
    try:
        client = redis.Redis.from_url(
            settings.redis_url,
            socket_connect_timeout=1.5,
            socket_timeout=1.5,
        )
        client.ping()
        return _health("ok", started)
    except Exception as exc:  # noqa: BLE001
        return _health("down", started, detail=type(exc).__name__)


def _check_neo4j() -> dict[str, Any]:
    started = time.perf_counter()
    try:
        with driver.session(database=settings.neo4j_database) as session:
            session.run("RETURN 1").consume()
        return _health("ok", started)
    except Exception as exc:  # noqa: BLE001
        return _health("down", started, detail=type(exc).__name__)


def _check_elasticsearch() -> dict[str, Any]:
    started = time.perf_counter()
    try:
        basic_auth = None
        if settings.elastic_user and settings.elastic_password:
            basic_auth = (settings.elastic_user, settings.elastic_password)
        client = Elasticsearch(
            settings.elasticsearch_host,
            basic_auth=basic_auth,
            request_timeout=2,
        )
        index = settings.elasticsearch_index or "chatbot_tthc"
        exists = bool(client.indices.exists(index=index))
        detail = f"{index}: {int(client.count(index=index)['count']) if exists else 0} docs"
        client.close()
        return _health("ok", started, detail=detail)
    except Exception as exc:  # noqa: BLE001
        return _health("down", started, detail=type(exc).__name__)


def _check_qdrant() -> dict[str, Any]:
    started = time.perf_counter()
    try:
        client = QdrantClient(
            url=settings.qdrant_host,
            api_key=settings.qdrant_api_key or None,
            timeout=2,
        )
        names = {item.name for item in client.get_collections().collections}
        client.close()
        return _health("ok", started, detail=f"{len(names)} collections")
    except Exception as exc:  # noqa: BLE001
        return _health("down", started, detail=type(exc).__name__)


def _check_seaweedfs() -> dict[str, Any]:
    started = time.perf_counter()
    url = settings.s3_endpoint.rstrip("/")
    if not url:
        return {
            "status": "unknown",
            "latency_ms": None,
            "checked_at": datetime.now(UTC),
            "detail": "S3_ENDPOINT chưa cấu hình",
        }
    try:
        parsed = urlparse(url)
        host = parsed.hostname
        if not host:
            raise ValueError("invalid s3 endpoint")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        with socket.create_connection((host, port), timeout=1):
            pass
        return _health("ok", started)
    except Exception as exc:  # noqa: BLE001
        return _health("down", started, detail=type(exc).__name__)


async def _run_check(fn: Any) -> dict[str, Any]:
    try:
        return await asyncio.wait_for(asyncio.to_thread(fn), timeout=4)
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "down",
            "latency_ms": None,
            "checked_at": datetime.now(UTC),
            "detail": type(exc).__name__,
        }


async def fetch_services() -> dict[str, dict[str, Any]]:
    names = ("postgresql", "redis", "neo4j", "elasticsearch", "qdrant", "seaweedfs")
    checks = (
        _check_postgres,
        _check_redis,
        _check_neo4j,
        _check_elasticsearch,
        _check_qdrant,
        _check_seaweedfs,
    )
    results = await asyncio.gather(*(_run_check(fn) for fn in checks))
    return dict(zip(names, results, strict=True))


def fetch_window_totals(start: datetime, end: datetime) -> dict[str, Any]:
    """Tổng hợp một cửa sổ để so sánh kỳ trước."""
    visitor = (
        "CASE WHEN user_id IS NOT NULL THEN 'user:' || user_id::text "
        "ELSE COALESCE(NULLIF(detail ->> 'visitor_id', ''), "
        "NULLIF(host(ip_address), ''), id::text) END"
    )
    with engine.connect() as conn:
        row = conn.execute(
            text(
                rf"""
                SELECT
                  (SELECT COUNT(*) FROM audit_logs
                   WHERE action = 'page_view'
                     AND created_at >= :start AND created_at < :end)::int AS visits,
                  (SELECT COUNT(*) FROM audit_logs
                   WHERE action = 'page_view'
                     AND user_id IS NOT NULL
                     AND created_at >= :start AND created_at < :end)::int AS visits_users,
                  (SELECT COUNT(*) FROM audit_logs
                   WHERE action = 'page_view'
                     AND user_id IS NULL
                     AND created_at >= :start AND created_at < :end)::int AS visits_guests,
                  (SELECT COUNT(DISTINCT {visitor}) FROM audit_logs
                   WHERE action = 'page_view'
                     AND created_at >= :start AND created_at < :end)::int AS unique_visitors,
                  (SELECT COUNT(DISTINCT user_id) FROM audit_logs
                   WHERE action = 'page_view'
                     AND user_id IS NOT NULL
                     AND created_at >= :start AND created_at < :end)::int AS unique_users,
                  (SELECT COUNT(DISTINCT {visitor}) FROM audit_logs
                   WHERE action = 'page_view'
                     AND user_id IS NULL
                     AND created_at >= :start AND created_at < :end)::int AS unique_guests,
                  (SELECT COUNT(*) FROM chat_messages m
                   JOIN chat_sessions s ON s.id = m.session_id
                   WHERE s.deleted_at IS NULL
                     AND m.role = 'user'
                     AND m.created_at >= :start AND m.created_at < :end)::int AS questions,
                  (SELECT COUNT(*) FROM chat_messages m
                   JOIN chat_sessions s ON s.id = m.session_id
                   WHERE s.deleted_at IS NULL
                     AND m.role = 'user'
                     AND s.user_id IS NOT NULL
                     AND m.created_at >= :start AND m.created_at < :end)::int AS questions_users,
                  (SELECT COUNT(*) FROM chat_messages m
                   JOIN chat_sessions s ON s.id = m.session_id
                   WHERE s.deleted_at IS NULL
                     AND m.role = 'user'
                     AND s.user_id IS NULL
                     AND m.created_at >= :start AND m.created_at < :end)::int AS questions_guests,
                  (SELECT COUNT(DISTINCT m.session_id) FROM chat_messages m
                   JOIN chat_sessions s ON s.id = m.session_id
                   WHERE s.deleted_at IS NULL
                     AND m.role = 'user'
                     AND m.created_at >= :start AND m.created_at < :end)::int AS sessions,
                  (SELECT COUNT(*) FROM chat_messages m
                   JOIN chat_sessions s ON s.id = m.session_id
                   WHERE s.deleted_at IS NULL
                     AND m.role = 'assistant'
                     AND m.created_at >= :start AND m.created_at < :end)::int AS assistant_total,
                  (SELECT COUNT(*) FROM chat_messages m
                   JOIN chat_sessions s ON s.id = m.session_id
                   WHERE s.deleted_at IS NULL
                     AND m.role = 'assistant'
                     AND m.metadata ->> 'status' = 'answered'
                     AND m.created_at >= :start AND m.created_at < :end)::int AS answered,
                  (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY ms)
                   FROM (
                     SELECT (m.metadata ->> 'total_ms')::float AS ms
                     FROM chat_messages m
                     JOIN chat_sessions s ON s.id = m.session_id
                     WHERE s.deleted_at IS NULL
                       AND m.role = 'assistant'
                       AND m.created_at >= :start AND m.created_at < :end
                       AND m.metadata ->> 'total_ms' ~ '^[0-9]+(\.[0-9]+)?$'
                   ) measured) AS p95,
                  (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY ttft)
                   FROM (
                     SELECT (m.metadata ->> 'ttft_ms')::float AS ttft
                     FROM chat_messages m
                     JOIN chat_sessions s ON s.id = m.session_id
                     WHERE s.deleted_at IS NULL
                       AND m.role = 'assistant'
                       AND m.created_at >= :start AND m.created_at < :end
                       AND m.metadata ->> 'ttft_ms' ~ '^[0-9]+(\.[0-9]+)?$'
                   ) measured_ttft) AS ttft_p50,
                  (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY ttft)
                   FROM (
                     SELECT (m.metadata ->> 'ttft_ms')::float AS ttft
                     FROM chat_messages m
                     JOIN chat_sessions s ON s.id = m.session_id
                     WHERE s.deleted_at IS NULL
                       AND m.role = 'assistant'
                       AND m.created_at >= :start AND m.created_at < :end
                       AND m.metadata ->> 'ttft_ms' ~ '^[0-9]+(\.[0-9]+)?$'
                   ) measured_ttft) AS ttft_p95,
                  (SELECT COALESCE(SUM(cost_micro_usd), 0) FROM ai_usage_events
                   WHERE occurred_at >= :start AND occurred_at < :end)::bigint AS cost_micro_usd
                """
            ),
            {"start": start, "end": end},
        ).mappings().one()
    return dict(row)


def fetch_dashboard_analytics(start: datetime, end: datetime, range_key: str) -> dict[str, Any]:
    """Chuỗi thời gian, phân bố nguồn và chi phí cho dashboard một trang."""
    unit, interval = choose_bucket(range_key, start, end)
    buckets = fetch_buckets(start, end, unit, interval)
    visitor = (
        "CASE WHEN user_id IS NOT NULL THEN 'user:' || user_id::text "
        "ELSE COALESCE(NULLIF(detail ->> 'visitor_id', ''), "
        "NULLIF(host(ip_address), ''), id::text) END"
    )
    with engine.connect() as conn:
        questions = conn.execute(
            text(
                """
                SELECT date_trunc(:unit, m.created_at) AS bucket,
                       COUNT(*)::int AS value,
                       COUNT(*) FILTER (
                         WHERE s.user_id IS NOT NULL
                       )::int AS users,
                       COUNT(*) FILTER (
                         WHERE s.user_id IS NULL
                       )::int AS guests
                FROM chat_messages m
                JOIN chat_sessions s ON s.id = m.session_id
                WHERE s.deleted_at IS NULL
                  AND m.role = 'user'
                  AND m.created_at >= :start AND m.created_at < :end
                GROUP BY 1 ORDER BY 1
                """
            ),
            {"unit": unit, "start": start, "end": end},
        ).mappings().all()

        visits = conn.execute(
            text(
                """
                SELECT date_trunc(:unit, created_at) AS bucket,
                       COUNT(*)::int AS value,
                       COUNT(*) FILTER (
                         WHERE user_id IS NOT NULL
                       )::int AS users,
                       COUNT(*) FILTER (
                         WHERE user_id IS NULL
                       )::int AS guests
                FROM audit_logs
                WHERE action = 'page_view' AND created_at >= :start AND created_at < :end
                GROUP BY 1 ORDER BY 1
                """
            ),
            {"unit": unit, "start": start, "end": end},
        ).mappings().all()

        unique_visitors = conn.execute(
            text(
                f"""
                SELECT date_trunc(:unit, created_at) AS bucket,
                       COUNT(DISTINCT {visitor})::int AS value,
                       COUNT(DISTINCT user_id) FILTER (
                         WHERE user_id IS NOT NULL
                       )::int AS users,
                       COUNT(DISTINCT {visitor}) FILTER (
                         WHERE user_id IS NULL
                       )::int AS guests
                FROM audit_logs
                WHERE action = 'page_view' AND created_at >= :start AND created_at < :end
                GROUP BY 1 ORDER BY 1
                """
            ),
            {"unit": unit, "start": start, "end": end},
        ).mappings().all()

        assistant = conn.execute(
            text(
                r"""
                WITH rows AS (
                  SELECT
                    date_trunc(:unit, m.created_at) AS bucket,
                    (m.metadata ->> 'status') AS status,
                    CASE
                      WHEN m.metadata ->> 'total_ms' ~ '^[0-9]+(\.[0-9]+)?$'
                      THEN (m.metadata ->> 'total_ms')::float
                      ELSE NULL
                    END AS ms,
                    CASE
                      WHEN m.metadata ->> 'ttft_ms' ~ '^[0-9]+(\.[0-9]+)?$'
                      THEN (m.metadata ->> 'ttft_ms')::float
                      ELSE NULL
                    END AS ttft
                  FROM chat_messages m
                  JOIN chat_sessions s ON s.id = m.session_id
                  WHERE s.deleted_at IS NULL
                    AND m.role = 'assistant'
                    AND m.created_at >= :start
                    AND m.created_at < :end
                )
                SELECT
                  bucket,
                  COUNT(*)::int AS total,
                  COUNT(*) FILTER (WHERE status = 'answered')::int AS answered,
                  percentile_cont(0.5) WITHIN GROUP (ORDER BY ms)
                    FILTER (WHERE ms IS NOT NULL) AS p50,
                  percentile_cont(0.95) WITHIN GROUP (ORDER BY ms)
                    FILTER (WHERE ms IS NOT NULL) AS p95,
                  percentile_cont(0.5) WITHIN GROUP (ORDER BY ttft)
                    FILTER (WHERE ttft IS NOT NULL) AS ttft_p50,
                  percentile_cont(0.95) WITHIN GROUP (ORDER BY ttft)
                    FILTER (WHERE ttft IS NOT NULL) AS ttft_p95
                FROM rows
                GROUP BY 1 ORDER BY 1
                """
            ),
            {"unit": unit, "start": start, "end": end},
        ).mappings().all()

        sources = conn.execute(
            text(
                r"""
                WITH rows AS (
                  SELECT
                    CASE
                      WHEN m.metadata ->> 'source' = 'direct' THEN 'none'
                      WHEN m.metadata ->> 'source' IN (
                        'faq', 'faq_global', 'hybrid', 'fact_lookup', 'graph', 'none'
                      ) THEN m.metadata ->> 'source'
                      ELSE 'none'
                    END AS source,
                    (m.metadata ->> 'status') AS status,
                    CASE
                      WHEN m.metadata ->> 'total_ms' ~ '^[0-9]+(\.[0-9]+)?$'
                      THEN (m.metadata ->> 'total_ms')::float
                      ELSE NULL
                    END AS ms
                  FROM chat_messages m
                  JOIN chat_sessions s ON s.id = m.session_id
                  WHERE s.deleted_at IS NULL
                    AND m.role = 'assistant'
                    AND m.created_at >= :start
                    AND m.created_at < :end
                )
                SELECT
                  source,
                  COUNT(*)::int AS total,
                  COUNT(*) FILTER (WHERE status = 'error')::int AS errors,
                  percentile_cont(0.5) WITHIN GROUP (ORDER BY ms)
                    FILTER (WHERE ms IS NOT NULL) AS p50,
                  percentile_cont(0.95) WITHIN GROUP (ORDER BY ms)
                    FILTER (WHERE ms IS NOT NULL) AS p95
                FROM rows
                GROUP BY 1 ORDER BY total DESC
                """
            ),
            {"start": start, "end": end},
        ).mappings().all()

        top_procedures = conn.execute(
            text(
                """
                SELECT
                  COALESCE(m.metadata -> 'procedure' ->> 'procedure_code', '') AS procedure_code,
                  COALESCE(m.metadata -> 'procedure' ->> 'procedure_name', '') AS procedure_name,
                  COUNT(*)::int AS total
                FROM chat_messages m
                JOIN chat_sessions s ON s.id = m.session_id
                WHERE s.deleted_at IS NULL
                  AND m.role = 'assistant'
                  AND m.created_at >= :start
                  AND m.created_at < :end
                  AND COALESCE(m.metadata -> 'procedure' ->> 'procedure_code', '') <> ''
                GROUP BY 1, 2
                ORDER BY total DESC
                LIMIT 8
                """
            ),
            {"start": start, "end": end},
        ).mappings().all()

        cost_series = conn.execute(
            text(
                """
                SELECT
                  date_trunc(:unit, occurred_at) AS bucket,
                  COALESCE(SUM(cost_micro_usd), 0)::bigint AS cost_micro_usd,
                  COALESCE(SUM(input_tokens), 0)::bigint AS input_tokens,
                  COALESCE(SUM(output_tokens), 0)::bigint AS output_tokens
                FROM ai_usage_events
                WHERE occurred_at >= :start AND occurred_at < :end
                GROUP BY 1 ORDER BY 1
                """
            ),
            {"unit": unit, "start": start, "end": end},
        ).mappings().all()

        cost_by_stage = conn.execute(
            text(
                """
                SELECT
                  stage,
                  COALESCE(SUM(cost_micro_usd), 0)::bigint AS cost_micro_usd,
                  COUNT(*)::int AS calls,
                  COALESCE(SUM(input_tokens + output_tokens), 0)::bigint AS tokens
                FROM ai_usage_events
                WHERE occurred_at >= :start AND occurred_at < :end
                GROUP BY 1 ORDER BY cost_micro_usd DESC
                LIMIT 10
                """
            ),
            {"start": start, "end": end},
        ).mappings().all()

    current = fetch_window_totals(start, end)
    previous = fetch_window_totals(start - (end - start), start)
    return {
        "bucket_unit": unit,
        "buckets": buckets,
        "questions": [dict(item) for item in questions],
        "visits": [dict(item) for item in visits],
        "unique_visitors": [dict(item) for item in unique_visitors],
        "assistant": [dict(item) for item in assistant],
        "sources": [dict(item) for item in sources],
        "top_procedures": [dict(item) for item in top_procedures],
        "cost_series": [dict(item) for item in cost_series],
        "cost_by_stage": [dict(item) for item in cost_by_stage],
        "current": current,
        "previous": previous,
    }
