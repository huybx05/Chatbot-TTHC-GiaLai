"""Tra cơ quan thực hiện/phối hợp/ủy quyền từ PostgreSQL.

Neo4j có các cạnh CO_THAM_QUYEN nhưng tên cơ quan trong một số chuỗi bị cắt
(``...``) trước khi nạp. Bảng ``procedure_agencies`` giữ từng cơ quan thành
một dòng riêng, nên là nguồn đầy đủ cho câu hỏi "cơ quan nào thực hiện".
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from sqlalchemy import text

from backend.app.db.postgres import engine

ROLE_IMPLEMENTING = "THUC_HIEN"
ROLE_COORDINATING = "PHOI_HOP"
ROLE_AUTHORIZED = "UY_QUYEN"

ROLE_BY_FACET: dict[str, str] = {
    "implementing_agency": ROLE_IMPLEMENTING,
    "coordinating_agency": ROLE_COORDINATING,
    "authorized_agency": ROLE_AUTHORIZED,
}


@dataclass(frozen=True, slots=True)
class ProcedureAgency:
    procedure_code: str
    procedure_name: str
    agency_name: str
    role: str
    detail_url: str


def _query(codes: list[str], role: str) -> list[ProcedureAgency]:
    if not codes:
        return []
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT DISTINCT
                       a.procedure_code,
                       COALESCE(p.procedure_name, a.procedure_code) AS procedure_name,
                       a.agency_name,
                       a.role,
                       COALESCE(p.detail_url, '') AS detail_url
                  FROM procedure_agencies a
                  LEFT JOIN procedures p
                    ON p.procedure_code = a.procedure_code
                 WHERE a.procedure_code = ANY(:codes)
                   AND a.role = :role
                   AND btrim(a.agency_name) <> ''
                 ORDER BY a.procedure_code, a.agency_name
                """
            ),
            {"codes": codes, "role": role},
        ).mappings().all()
    return [
        ProcedureAgency(
            procedure_code=str(row["procedure_code"]),
            procedure_name=str(row["procedure_name"] or ""),
            agency_name=str(row["agency_name"]),
            role=str(row["role"]),
            detail_url=str(row["detail_url"] or ""),
        )
        for row in rows
    ]


async def get_agencies_checked(
    codes: list[str], role: str
) -> tuple[list[ProcedureAgency], str]:
    try:
        return await asyncio.to_thread(_query, codes, role), ""
    except Exception as exc:  # noqa: BLE001
        return [], f"{type(exc).__name__}: {str(exc)[:160]}"


def _filter_codes(codes: list[str], agency: str) -> list[str]:
    if not codes or not agency:
        return codes
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT DISTINCT a.procedure_code
                  FROM procedure_agencies a
                 WHERE a.procedure_code = ANY(:codes)
                   AND a.agency_name = :agency
                UNION
                SELECT DISTINCT p.procedure_code
                  FROM procedures p
                 WHERE p.procedure_code = ANY(:codes)
                   AND p.issuing_agency = :agency
                """
            ),
            {"codes": codes, "agency": agency},
        ).scalars().all()
    allowed = set(rows)
    return [code for code in codes if code in allowed]


async def filter_codes_by_agency(codes: list[str], agency: str) -> list[str]:
    if not codes or not agency:
        return codes
    try:
        return await asyncio.to_thread(_filter_codes, codes, agency)
    except Exception:  # noqa: BLE001
        return codes
