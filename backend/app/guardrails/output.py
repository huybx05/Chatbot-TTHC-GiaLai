"""Output guard: lớp cuối trước khi câu trả lời tới người dùng.

Không cắt câu trả lời theo độ dài mặc định: hồ sơ có thể dài và phải đủ.
Chỉ chuẩn hóa, bỏ nhãn nội bộ, giữ URL/PII và lọc citation sai thủ tục.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

_INTERNAL_LINE = re.compile(
    r"^\s*(?:system prompt|hướng dẫn hệ thống|ngữ cảnh|các ý cần trả lời)\s*[:：-]",
    re.IGNORECASE,
)
_MULTI_SPACE = re.compile(r"[ \t]+")
_MULTI_NEWLINE = re.compile(r"\n{3,}")


@dataclass(frozen=True, slots=True)
class OutputGuardResult:
    text: str
    flags: tuple[str, ...] = ()
    truncated: bool = False


def _truncate_at_sentence(text: str, limit: int) -> str:
    clipped = text[:limit]
    for separator in (". ", "! ", "? ", "; ", "\n"):
        index = clipped.rfind(separator)
        if index >= max(200, int(limit * 0.6)):
            return clipped[: index + len(separator)].rstrip()
    return clipped.rstrip()


def guard_output(
    answer: object,
    *,
    max_chars: int = 0,
) -> OutputGuardResult:
    """Hậu xử lý câu trả lời.

    ``max_chars=0`` (mặc định) nghĩa là **không cắt** — câu trả lời hồ sơ được giữ đủ.
    Chỉ khi caller chủ động đặt ngưỡng bảo vệ rất cao mới cắt ở ranh giới câu.
    """
    text = str(answer or "")
    flags: tuple[str, ...] = ()

    kept_lines = [
        line
        for line in text.splitlines()
        if not _INTERNAL_LINE.match(line)
    ]
    text = "\n".join(kept_lines)
    text = _MULTI_SPACE.sub(" ", text)
    text = _MULTI_NEWLINE.sub("\n\n", text)
    text = text.strip()

    truncated = False
    if max_chars > 0 and len(text) > max_chars:
        text = _truncate_at_sentence(text, max_chars)
        truncated = True

    return OutputGuardResult(text=text, flags=flags, truncated=truncated)


def guard_citations(
    citations: list[dict[str, Any]],
    *,
    procedure_code: str,
) -> list[dict[str, Any]]:
    """Bỏ citation của thủ tục khác thủ tục đã trả lời."""
    code = str(procedure_code or "").strip()
    if not code:
        return list(citations)
    kept: list[dict[str, Any]] = []
    for item in citations:
        item_code = str(item.get("procedure_code") or "").strip()
        if item_code and item_code != code:
            continue
        kept.append(item)
    return kept


__all__ = ["OutputGuardResult", "guard_citations", "guard_output"]
