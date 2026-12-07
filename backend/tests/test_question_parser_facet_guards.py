"""Test các guard facet hẹp trong question parser."""

from __future__ import annotations

import pytest
from backend.app.workflow.question_frame import Facet
from backend.app.workflow.question_parser import _apply_facet_guards


def test_cap_thuc_hien_khong_bi_nham_thanh_co_quan_thuc_hien() -> None:
    frame = {
        "scope": "tthc",
        "subject_mentions": [],
        "requests": [
            {
                "text": "thực hiện ở cấp nào",
                "facet": Facet.IMPLEMENTING_AGENCY,
                "operation": "get",
                "subject_ref": None,
                "constraints": [],
                "scenario": "",
            }
        ],
        "ambiguity": {"present": False, "kind": "none", "reason": ""},
    }

    _apply_facet_guards(frame, "Thủ tục này được thực hiện ở cấp nào?")

    assert frame["requests"][0]["facet"] == Facet.ADMINISTRATIVE_LEVEL


def test_thoi_han_va_le_phi_tach_thanh_hai_request() -> None:
    frame = {
        "scope": "tthc",
        "subject_mentions": [],
        "requests": [
            {
                "text": "thời hạn và lệ phí",
                "facet": Facet.GENERAL_INFO,
                "operation": "get",
                "subject_ref": None,
                "constraints": [],
                "scenario": "",
            }
        ],
        "ambiguity": {"present": False, "kind": "none", "reason": ""},
    }

    _apply_facet_guards(frame, "Thời hạn và lệ phí của thủ tục này là gì?")

    assert [item["facet"] for item in frame["requests"]] == [
        Facet.PROCESSING_TIME,
        Facet.FEE,
    ]



def test_can_chuan_bi_gi_duoc_hieu_la_ho_so() -> None:
    frame = {
        "scope": "tthc",
        "subject_mentions": [],
        "requests": [
            {
                "text": "cần chuẩn bị gì",
                "facet": Facet.GENERAL_INFO,
                "operation": "get",
                "subject_ref": None,
                "constraints": [],
                "scenario": "",
            }
        ],
        "ambiguity": {"present": False, "kind": "none", "reason": ""},
    }

    _apply_facet_guards(frame, "Tôi muốn tách thửa thì cần chuẩn bị gì?")

    assert frame["requests"][0]["facet"] == Facet.REQUIRED_DOCUMENTS


def test_can_chuan_bi_gi_khong_de_len_fee() -> None:
    frame = {
        "scope": "tthc",
        "subject_mentions": [],
        "requests": [
            {
                "text": "lệ phí",
                "facet": Facet.FEE,
                "operation": "get",
                "subject_ref": None,
                "constraints": [],
                "scenario": "",
            }
        ],
        "ambiguity": {"present": False, "kind": "none", "reason": ""},
    }

    _apply_facet_guards(frame, "Cần chuẩn bị gì và lệ phí bao nhiêu?")

    assert frame["requests"][0]["facet"] == Facet.FEE



@pytest.mark.parametrize(
    "question",
    [
        "Tôi muốn tách thửa thì cần chuẩn bị gì?",
        "Tôi cần giấy tờ gì để tách thửa?",
        "Hồ sơ gồm những gì?",
    ],
)
def test_cac_cach_hoi_ho_so_deu_ve_required_documents(question: str) -> None:
    frame = {
        "scope": "tthc",
        "subject_mentions": [],
        "requests": [
            {
                "text": "thông tin",
                "facet": Facet.GENERAL_INFO,
                "operation": "get",
                "subject_ref": None,
                "constraints": [],
                "scenario": "",
            }
        ],
        "ambiguity": {"present": False, "kind": "none", "reason": ""},
    }

    _apply_facet_guards(frame, question)

    assert frame["requests"][0]["facet"] == Facet.REQUIRED_DOCUMENTS
