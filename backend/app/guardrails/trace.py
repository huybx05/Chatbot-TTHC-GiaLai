"""Append-only audit log for input guardrail decisions.

This log is deliberately separate from ``workflow_trace.jsonl``: a refused
request never reaches the workflow, so it would otherwise leave no trace.
Only redacted text is written here.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path

from .types import GuardResult

logger = logging.getLogger(__name__)

REPO = Path(__file__).resolve().parents[3]
DEFAULT_PATH = REPO / "logs" / "guardrail_trace.jsonl"


def log_decision(
    result: GuardResult,
    *,
    source: str,
    path: Path | None = None,
) -> None:
    """Best-effort append; logging must never break the chat request."""
    target = path or DEFAULT_PATH
    record = {
        "timestamp": datetime.now(UTC).isoformat(),
        "source": source,
        "action": result.action.value,
        "intents": list(result.intents),
        "flags": list(result.flags),
        "reason": result.reason,
        "blocked": result.blocked,
        "question": result.question[:240],
        "refusal": result.refusal[:240],
    }
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        logger.warning("Không ghi được guardrail trace: %s", exc)


def log_risk(assessment: object, *, source: str, question: str, path: Path | None = None) -> None:
    """Ghi đánh giá nguy hiểm; không ghi nguyên câu nếu assessment không cần."""
    target = path or DEFAULT_PATH
    record = {
        "timestamp": datetime.now(UTC).isoformat(),
        "kind": "risk",
        "source": source,
        "question": question[:240],
        "assessment": assessment.to_dict()
        if hasattr(assessment, "to_dict")
        else {},
        "blocked": bool(getattr(assessment, "harmful", False)),
    }
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        logger.warning("Không ghi được safety trace: %s", exc)


__all__ = ["DEFAULT_PATH", "log_decision", "log_risk"]
