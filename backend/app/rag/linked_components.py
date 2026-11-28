"""Đọc quan hệ thủ tục liên thông → thủ tục thành phần.

Mapping là dữ liệu nghiệp vụ của Cổng DVC, nằm ở
``config/interlinked_components.json``. Module này chỉ đọc và so khớp; không
hardcode mã thủ tục hay danh sách từ khóa.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from backend.app.text_norm import strip_accents

REPO = Path(__file__).resolve().parents[3]
MAPPING_PATH = REPO / "config" / "interlinked_components.json"

_WORD = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True, slots=True)
class Component:
    code: str
    name: str
    source_code: str = ""


@dataclass(frozen=True, slots=True)
class Interlinked:
    code: str
    name: str
    components: tuple[Component, ...]
    source_url: str = ""


def _tokens(value: str) -> tuple[str, ...]:
    return tuple(_WORD.findall(strip_accents(value or "").lower()))


def _core_tokens(value: str) -> tuple[str, ...]:
    """Bỏ tiền tố hình thức ``thủ tục`` nhưng giữ phần phân biệt."""
    tokens = _tokens(value)
    if tokens and tokens[0] == "thu" and len(tokens) > 1 and tokens[1] == "tuc":
        return tokens[2:]
    return tokens


@lru_cache(maxsize=1)
def load_map() -> dict[str, Interlinked]:
    if not MAPPING_PATH.exists():
        return {}
    raw = json.loads(MAPPING_PATH.read_text(encoding="utf-8"))
    result: dict[str, Interlinked] = {}
    for code, payload in raw.items():
        if not isinstance(payload, dict):
            continue
        components = tuple(
            Component(
                code=str(item.get("code") or "").strip(),
                name=str(item.get("name") or "").strip(),
                source_code=str(item.get("source_code") or "").strip(),
            )
            for item in payload.get("components") or []
            if isinstance(item, dict) and str(item.get("code") or "").strip()
        )
        result[str(code)] = Interlinked(
            code=str(code),
            name=str(payload.get("name") or "").strip(),
            components=components,
            source_url=str(payload.get("source_url") or "").strip(),
        )
    return result


def get(parent_code: str) -> Interlinked | None:
    return load_map().get(str(parent_code or "").strip())


def is_parent(code: str) -> bool:
    return get(code) is not None


def child_for_question(question: str, parent_code: str) -> Component | None:
    """Chọn đúng thủ tục con khi câu hỏi chỉ nêu một thành phần.

    Không chọn khi câu nêu nhiều thành phần hoặc nêu nguyên tên thủ tục cha:
    lúc đó câu hỏi đang hỏi về cả thủ tục liên thông.
    """
    parent = get(parent_code)
    if parent is None or not parent.components:
        return None

    question_tokens = set(_tokens(question))
    parent_tokens = set(_tokens(parent.name))
    if parent.name and parent_tokens and parent_tokens <= question_tokens:
        return None

    # IDF theo chính các tên thành phần: từ chung như "đăng ký" có trọng số
    # thấp; "khai sinh", "thường trú", "bảo hiểm y tế" có trọng số cao.
    child_tokens = [_core_tokens(item.name) for item in parent.components]
    total = max(1, len(child_tokens))
    df: dict[str, int] = {}
    for tokens in child_tokens:
        for token in set(tokens):
            df[token] = df.get(token, 0) + 1

    scored: list[tuple[float, int, Component]] = []
    for index, (component, tokens) in enumerate(zip(parent.components, child_tokens, strict=True)):
        matches = [token for token in set(tokens) if token in question_tokens]
        if not matches:
            continue
        score = sum(math.log((total + 1) / (df[token] + 1)) + 1.0 for token in matches)
        # Phải có ít nhất một token chỉ thuộc tên thành phần này; từ chung
        # như "đăng ký" không đủ để chọn một thủ tục con.
        if not any(df[token] == 1 for token in matches):
            continue
        scored.append((score, index, component))

    if not scored:
        return None
    scored.sort(key=lambda item: (-item[0], item[1]))
    # Câu nêu từ hai thành phần trở lên là câu hỏi về cả thủ tục liên thông.
    if len(scored) > 1:
        return None
    return scored[0][2]


def children_of(code: str) -> tuple[Component, ...]:
    parent = get(code)
    return parent.components if parent else ()


__all__ = [
    "Component",
    "Interlinked",
    "MAPPING_PATH",
    "child_for_question",
    "children_of",
    "get",
    "is_parent",
    "load_map",
]
