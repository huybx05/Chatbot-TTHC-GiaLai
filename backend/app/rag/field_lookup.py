"""Tra thủ tục theo lĩnh vực + cơ quan, dùng PostgreSQL.

Nhãn lĩnh vực trong dữ liệu có thể đảo thứ tự từ ("nhỏ và vừa" / "vừa và nhỏ").
So khớp theo tập token đã bỏ dấu để không phụ thuộc thứ tự hoặc từ nối.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

import redis
from sqlalchemy import text

from backend.app.config import settings
from backend.app.db.postgres import engine
from backend.app.rag import embeddings

logger = logging.getLogger(__name__)

_FIELDS: list[str] | None = None
_VECTORS: list[list[float]] | None = None
_CACHE_VERSION = "v1"
#: Ngưỡng fallback ngữ nghĩa. Điểm thấp hơn thì không gán lĩnh vực để tránh
#: biến câu hỏi chung thành một lĩnh vực cụ thể.
SEMANTIC_MIN_SCORE = 0.70
SEMANTIC_MIN_MARGIN = 0.02


def _norm(text: str) -> str:
    value = unicodedata.normalize("NFD", str(text or ""))
    value = "".join(ch for ch in value if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", value).strip().casefold()


def _tokens(text: str) -> list[str]:
    return [token for token in re.findall(r"[a-z0-9]+", _norm(text)) if len(token) > 1]


def _load_fields() -> list[str]:
    global _FIELDS
    if _FIELDS is None:
        with engine.connect() as conn:
            _FIELDS = [
                str(row[0])
                for row in conn.execute(
                    text(
                        "SELECT DISTINCT source_field FROM procedures "
                        "WHERE btrim(source_field) <> '' ORDER BY source_field"
                    )
                ).all()
            ]
    return _FIELDS


def _match_field(question: str) -> str:
    """Khớp lĩnh vực theo token, có trọng số IDF.

    Không dùng danh sách stopword thủ công: từ nào xuất hiện ở nhiều nhãn
    lĩnh vực sẽ tự có trọng số thấp hơn.
    """
    normalized = _norm(question)
    match = re.search(r"linh vuc\s+(.+)$", normalized)
    phrase = match.group(1) if match else normalized
    phrase_tokens = _tokens(phrase)
    if not phrase_tokens:
        return ""

    labels = _load_fields()
    df = Counter(token for label in labels for token in set(_tokens(label)))
    total = max(1, len(labels))
    weights = {
        token: math.log((total + 1) / (df.get(token, 0) + 1)) + 1.0
        for token in set(phrase_tokens)
    }
    total_weight = sum(weights.values())
    if total_weight <= 0:
        return ""

    best = ""
    best_score = 0.0
    for label in labels:
        label_tokens = set(_tokens(label))
        matched = sum(
            weight for token, weight in weights.items() if token in label_tokens
        )
        score = matched / total_weight
        if score > best_score:
            best_score, best = score, label
    return best if best_score >= 0.75 else ""


def _cosine(left: list[float], right: list[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right, strict=False))
    na = math.sqrt(sum(a * a for a in left))
    nb = math.sqrt(sum(b * b for b in right))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def _cache_key(labels: list[str]) -> str:
    digest = hashlib.sha256(
        (settings.embedding_model_name + "\0" + "\0".join(labels)).encode("utf-8")
    ).hexdigest()[:32]
    return f"field_vectors:{_CACHE_VERSION}:{digest}"


def _read_cached_vectors(labels: list[str]) -> list[list[float]] | None:
    if not settings.redis_url:
        return None
    client = None
    try:
        client = redis.Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_connect_timeout=0.5,
            socket_timeout=1.0,
        )
        raw = client.get(_cache_key(labels))
        if not raw:
            return None
        vectors = json.loads(raw)
        if (
            isinstance(vectors, list)
            and len(vectors) == len(labels)
            and all(isinstance(item, list) for item in vectors)
        ):
            return vectors
    except Exception as exc:  # noqa: BLE001
        logger.debug("Không đọc được cache field vectors: %s", type(exc).__name__)
    finally:
        if client is not None:
            client.close()
    return None


def _write_cached_vectors(labels: list[str], vectors: list[list[float]]) -> None:
    if not settings.redis_url:
        return
    client = None
    try:
        client = redis.Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_connect_timeout=0.5,
            socket_timeout=1.0,
        )
        client.set(_cache_key(labels), json.dumps(vectors, separators=(",", ":")))
    except Exception as exc:  # noqa: BLE001
        logger.debug("Không ghi được cache field vectors: %s", type(exc).__name__)
    finally:
        if client is not None:
            client.close()


async def _load_vectors() -> list[list[float]]:
    global _VECTORS
    if _VECTORS is not None:
        return _VECTORS

    labels = await asyncio.to_thread(_load_fields)
    cached = _read_cached_vectors(labels)
    if cached is not None:
        _VECTORS = cached
        return _VECTORS

    try:
        vectors = await embeddings.embed_many(labels)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Batch embedding lĩnh vực lỗi, thử từng nhãn: %s", type(exc).__name__)
        vectors = []
        for label in labels:
            try:
                vectors.append(await embeddings.embed(label))
            except Exception:  # noqa: BLE001
                vectors.append([])

    if len(vectors) != len(labels):
        logger.warning(
            "Số vector lĩnh vực không khớp: %s/%s", len(vectors), len(labels)
        )
        vectors = (vectors + [[] for _ in labels])[: len(labels)]
    _VECTORS = vectors
    _write_cached_vectors(labels, vectors)
    return _VECTORS


async def warmup() -> None:
    """Warm-up cache vector lĩnh vực; không làm hỏng startup nếu API lỗi."""
    try:
        await _load_vectors()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Warm-up field vectors lỗi: %s", type(exc).__name__)


async def _semantic_match(question: str) -> str:
    labels = await asyncio.to_thread(_load_fields)
    if not labels:
        return ""
    vectors = await _load_vectors()
    try:
        query_vector = await embeddings.embed(question)
    except Exception:  # noqa: BLE001
        return ""
    scores = sorted(
        (
            (_cosine(query_vector, vector), label)
            for vector, label in zip(vectors, labels, strict=False)
            if vector
        ),
        reverse=True,
    )
    if not scores:
        return ""
    best_score, best_label = scores[0]
    second = scores[1][0] if len(scores) > 1 else 0.0
    if best_score >= SEMANTIC_MIN_SCORE and best_score - second >= SEMANTIC_MIN_MARGIN:
        return best_label
    return ""


async def extract_field(question: str) -> str:
    """Khớp lĩnh vực: explicit trước, semantic fallback sau."""
    try:
        explicit = await asyncio.to_thread(_match_field, question)
        if explicit:
            return explicit
    except Exception:  # noqa: BLE001 — không để DB làm hỏng parser
        return ""
    try:
        return await _semantic_match(question)
    except Exception:  # noqa: BLE001
        return ""


@dataclass(frozen=True, slots=True)
class FieldProcedure:
    procedure_code: str
    procedure_name: str
    detail_url: str
    agency: str
    field: str


def _query(agency: str, field: str) -> list[FieldProcedure]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT p.procedure_code, p.procedure_name,
                       COALESCE(p.detail_url, '') AS detail_url,
                       COALESCE(p.issuing_agency, '') AS agency,
                       COALESCE(p.source_field, '') AS field
                  FROM procedures p
                 WHERE p.source_field = :field
                   AND (
                        (:agency <> '' AND p.issuing_agency = :agency)
                        OR (:agency = '')
                   )
                 ORDER BY p.procedure_code
                """
            ),
            {"agency": agency, "field": field},
        ).mappings().all()
    return [
        FieldProcedure(
            procedure_code=str(row["procedure_code"]),
            procedure_name=str(row["procedure_name"] or ""),
            detail_url=str(row["detail_url"] or ""),
            agency=str(row["agency"] or ""),
            field=str(row["field"] or ""),
        )
        for row in rows
    ]


async def list_by_agency_field(
    agency: str, field: str
) -> tuple[list[FieldProcedure], str]:
    if not field:
        return [], ""
    try:
        return await asyncio.to_thread(_query, agency, field), ""
    except Exception as exc:  # noqa: BLE001
        return [], f"{type(exc).__name__}: {str(exc)[:160]}"
