"""Tìm thủ tục theo mô tả nghiệp vụ.

Kết quả là **procedure_code**, không phải toàn bộ thủ tục của một cơ quan.
Dùng Hybrid sẵn có để tận dụng BM25 + vector + RRF.
"""

from __future__ import annotations

from backend.app.rag import agency_lookup, hybrid
from backend.app.rag.types import Candidate

_SEARCH_STOPWORDS = frozenset(
    {
        "làm", "thủ", "tục", "giấy", "tờ", "tôi", "muốn", "cần", "có", "không",
        "và", "ở", "đâu", "như", "thế", "nào", "cho", "của", "một", "ra",
        "thành", "được", "là", "thì", "với", "để", "khi", "này", "đó",
    }
)


def _relaxed_queries(question: str) -> list[str]:
    words = [word for word in question.split() if word.casefold() not in _SEARCH_STOPWORDS]
    return [" ".join(words[:n]) for n in range(len(words), 1, -1)]


async def search_procedures(
    question: str,
    *,
    vector: list[float],
    agency: str = "",
    top_k: int = 5,
) -> tuple[list[Candidate], str]:
    try:
        outcome = await hybrid.hybrid(
            question,
            vector=vector,
            top_k=max(30, top_k * 4),
            use_gate=False,
            use_rerank=False,
        )
    except Exception as exc:  # noqa: BLE001
        return [], f"{type(exc).__name__}: {str(exc)[:160]}"

    best: dict[str, Candidate] = {}
    for candidate in outcome.candidates:
        code = str(candidate.procedure_code or "").strip()
        if not code:
            continue
        if code not in best or candidate.score > best[code].score:
            best[code] = candidate
    ordered = sorted(best.values(), key=lambda item: item.score, reverse=True)
    if not ordered:
        # Câu tự nhiên có thể chứa từ thừa ("điện tử", "giấy tờ"). Thử thu hẹp
        # dần về cụm lõi trước khi kết luận không có dữ liệu.
        for relaxed in _relaxed_queries(question):
            try:
                relaxed_outcome = await hybrid.hybrid(
                    relaxed,
                    vector=vector,
                    top_k=max(30, top_k * 4),
                    use_gate=False,
                    use_rerank=False,
                )
            except Exception:  # noqa: BLE001
                continue
            relaxed_best: dict[str, Candidate] = {}
            for candidate in relaxed_outcome.candidates:
                code = str(candidate.procedure_code or "").strip()
                if code and (
                    code not in relaxed_best
                    or candidate.score > relaxed_best[code].score
                ):
                    relaxed_best[code] = candidate
            ordered = sorted(
                relaxed_best.values(), key=lambda item: item.score, reverse=True
            )
            if ordered:
                break
    if agency:
        allowed = set(
            await agency_lookup.filter_codes_by_agency(
                [item.procedure_code for item in ordered], agency
            )
        )
        ordered = [item for item in ordered if item.procedure_code in allowed]
    return ordered[:top_k], ""
