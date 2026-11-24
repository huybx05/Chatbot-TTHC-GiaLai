"""Redis presence and dashboard event helpers."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

import redis

from backend.app.config import settings

logger = logging.getLogger(__name__)

CHANNEL = "dashboard:events"
PRESENCE_KEY = "dashboard:presence"
PRESENCE_TTL_S = 60


def _sync_client() -> redis.Redis | None:
    if not settings.redis_url:
        return None
    return redis.Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=1,
        socket_timeout=1,
    )


def _presence_member(visitor_id: str, tab_id: str) -> str:
    return f"{visitor_id.strip()[:128]}|{tab_id.strip()[:128]}"


def _count_visitors(client: Any) -> int:
    now = time.time()
    client.zremrangebyscore(PRESENCE_KEY, 0, now - PRESENCE_TTL_S)
    visitors = {
        str(member).split("|", 1)[0]
        for member in client.zrange(PRESENCE_KEY, 0, -1)
        if str(member)
    }
    return len(visitors)


def presence_enabled() -> bool:
    return bool(settings.redis_url)


def ping_presence(visitor_id: str, tab_id: str) -> int:
    """Ghi heartbeat cho một tab; trả số visitor distinct còn hạn."""
    visitor_id = visitor_id.strip()[:128]
    tab_id = tab_id.strip()[:128]
    if not visitor_id or not tab_id:
        return presence_count()
    client = _sync_client()
    if client is None:
        return 0
    try:
        now = time.time()
        member = _presence_member(visitor_id, tab_id)
        pipe = client.pipeline()
        pipe.zadd(PRESENCE_KEY, {member: now})
        pipe.zremrangebyscore(PRESENCE_KEY, 0, now - PRESENCE_TTL_S)
        pipe.expire(PRESENCE_KEY, PRESENCE_TTL_S * 2)
        pipe.execute()
        return _count_visitors(client)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Presence Redis lỗi: %s", type(exc).__name__)
        return 0
    finally:
        client.close()


def leave_presence(visitor_id: str, tab_id: str) -> int:
    """Xóa presence của đúng tab; tab khác của cùng visitor vẫn còn."""
    client = _sync_client()
    if client is None:
        return 0
    try:
        client.zrem(PRESENCE_KEY, _presence_member(visitor_id, tab_id))
        return _count_visitors(client)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Xóa presence Redis lỗi: %s", type(exc).__name__)
        return 0
    finally:
        client.close()


def presence_count() -> int:
    client = _sync_client()
    if client is None:
        return 0
    try:
        return _count_visitors(client)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Đếm presence Redis lỗi: %s", type(exc).__name__)
        return 0
    finally:
        client.close()


def publish_event(event: str, payload: dict[str, Any]) -> None:
    """Phát event cho các SSE client qua Redis Pub/Sub."""
    client = _sync_client()
    if client is None:
        return
    try:
        body = json.dumps(
            {"event": event, **payload},
            ensure_ascii=False,
            default=str,
        )
        client.publish(CHANNEL, body)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Publish dashboard event lỗi: %s", type(exc).__name__)
    finally:
        client.close()


async def subscribe_events() -> AsyncIterator[dict[str, Any]]:
    """Subscribe Redis; caller chịu trách nhiệm hủy task khi đóng SSE."""
    if not settings.redis_url:
        return
    client = redis.asyncio.Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=5,
    )
    pubsub = client.pubsub()
    try:
        await pubsub.subscribe(CHANNEL)
        while True:
            message = await pubsub.get_message(
                ignore_subscribe_messages=True,
                timeout=1.0,
            )
            if not message:
                continue
            data = message.get("data")
            if not data:
                continue
            try:
                payload = json.loads(data)
            except (TypeError, json.JSONDecodeError):
                continue
            if isinstance(payload, dict) and payload.get("event"):
                yield payload
    finally:
        try:
            await pubsub.unsubscribe(CHANNEL)
            await pubsub.close()
            await client.aclose()
        except Exception:  # noqa: BLE001
            logger.debug("Đóng Redis SSE subscriber lỗi", exc_info=True)
