"""Nhánh ``GRAPH_QUERY`` — truy vấn Neo4j bằng **Cypher Template**, không để LLM viết Cypher.

**Đã triển khai (Giai đoạn 12).** Thay thế bản đặc tả cũ.

# Nguyên tắc: khai báo, không viết cứng từng trường hợp

Toàn bộ nhánh này chạy trên **bốn bảng khai báo** ở cuối file. Thêm một loại câu hỏi
mới chỉ cần thêm **một dòng** vào ``INTENTS`` và (nếu cần truy vấn mới) một dòng vào
``TEMPLATES`` — không sửa hàm nào:

```text
INTENTS     : intent → từ khoá nhận biết · cần tham số gì · template nào · cột nào
TEMPLATES   : tên template → câu Cypher hằng số
COLUMNS     : cột hiển thị + cột nào cần tách chuỗi
```

Không có ``if intent == "AGENCY"`` nào trong code đường đi. Nhờ vậy bộ dữ liệu 49 thủ
tục test và bộ đầy đủ 1.909 thủ tục dùng **cùng một code**, không phải sửa gì.

# Vì sao không dùng LLM (V1)

```text
· Intent graph chỉ có 7 loại, từ khoá đóng → dict đủ
· Subgraph 1-hop trả lời được "mọi quan hệ của thủ tục X" mà không cần đoán intent
· LLM trích thực thể tốn ~400 ms và có rủi ro trích sai tên cơ quan
  — trong khi từ điển đóng chỉ có 19 giá trị, khớp chính xác được
```

Kết quả: nhánh này **0 token, 8–15 ms, tất định 100%** (đo trên Neo4j thật).

# Ba vấn đề dữ liệu bắt buộc phải xử lý

**① ``VanBanPhapLy.key`` đã chuẩn hoá.** ``102/2024/NĐ-CP`` lưu thành ``102/2024/ND CP``
(``/`` giữ, ``-``→space, mất dấu). Dùng :func:`backend.app.text_norm.normalize_key` để
không lệch.

**② ``CoQuan`` bị nhồi chuỗi.** Đo được: **21/33** cạnh ``CO_THAM_QUYEN`` trỏ tới tên
dài >200 ký tự — đó là 25 chi nhánh văn phòng đăng ký đất đai nối bằng ``", "``, xáo
trộn thứ tự. Không tách thì câu trả lời không đọc được. Cạnh ``BAN_HANH_BOI`` sạch
(49/49).

**③ ``CapHanhChinh`` là chuỗi ghép.** ``'Cấp tỉnh, Cấp xã'`` (14 thủ tục) — khớp
``= 'Cấp xã'`` sẽ **sót 14 thủ tục**. Phải tách.

Vì vậy mọi cột đều khai báo được ``split``: cột nào cần tách ``", "`` thì bật cờ, phần
còn lại của dòng được nhân bản tương ứng.

# Bắt buộc lọc ``run_id``

Mọi nút đều có ``run_id``. Khi nạp bộ đầy đủ, DB sẽ có cả ``test`` và bộ 1.909. Thiếu
``WHERE n.run_id = $run_id`` thì kết quả **trộn hai bộ và đếm trùng**.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Any

from backend.app.config import settings
from backend.app.db.neo4j import driver
from backend.app.rag import fact_lookup, graph_shapes, resolver
from backend.app.text_norm import (
    document_name_phrases,
    document_numbers,
    strip_accents,
)

logger = logging.getLogger(__name__)

#: Số dòng tối đa trả về khi không ai chỉ định. Chặn truy vấn kéo cả đồ thị về.
DEFAULT_LIMIT = 100_000
MAX_LIMIT = 100_000

#: Tên thân thiện cho ``DomainGroup`` — giá trị trong DB là slug
#: ``'10. TAI_NGUYEN_MOI_TRUONG'``, không hiển thị được cho người dân. Slug không có
#: trong bảng thì :func:`_domain_label` tự làm sạch, nên thêm nhóm mới vẫn chạy.
DOMAIN_GROUP_LABELS: dict[str, str] = {
    "THONG_TIN_KHOA_HOC_CONG_NGHE": "Thông tin, khoa học và công nghệ",
    "CONG_THUONG_NANG_LUONG": "Công thương và năng lượng",
    "TU_PHAP_BO_TRO": "Tư pháp và bổ trợ tư pháp",
    "NONG_LAM_THUY_SAN": "Nông, lâm, thủy sản",
    "XAY_DUNG_GIAO_THONG": "Xây dựng và giao thông",
    "TAI_NGUYEN_MOI_TRUONG": "Tài nguyên và môi trường",
    "VAN_HOA_THE_THAO_DU_LICH": "Văn hóa, thể thao và du lịch",
    "LAO_DONG_AN_SINH_XA_HOI": "Lao động, an sinh xã hội",
    "Y_TE_SUC_KHOE": "Y tế và sức khỏe",
    "DOANH_NGHIEP_DAU_TU": "Doanh nghiệp và đầu tư",
    "NOI_VU_TON_GIAO_DAN_TOC": "Nội vụ, tôn giáo và dân tộc",
    "GIAO_DUC_DAO_TAO": "Giáo dục và đào tạo",
    "QUOC_PHONG_NGOAI_VU": "Quốc phòng và ngoại vụ",
    "TAI_CHINH_NGAN_SACH": "Tài chính và ngân sách",
    "AN_NINH_TRAT_TU_CU_TRU": "An ninh, trật tự và cư trú",
}


# ══════════════════════════════════════════════════════════════════════════
# 1. TỪ ĐIỂN ĐÓNG — nạp một lần từ Neo4j, dùng cho entity resolver trên RAM
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class Vocabulary:
    """Từ điển lấy từ chính đồ thị, **không viết cứng**.

    Nạp từ Neo4j nên khi chuyển sang bộ 1.909 thủ tục (nhiều cơ quan, nhiều văn bản
    hơn) thì không phải sửa code.
    """

    run_id: str
    #: Cấp hành chính, **đã tách** khỏi chuỗi ghép. Ví dụ ``('Cấp bộ','Cấp tỉnh','Cấp xã')``.
    cap: tuple[str, ...] = ()
    linh_vuc: tuple[str, ...] = ()
    trang_thai: tuple[str, ...] = ()
    #: ``DomainGroup``: ``(slug, nhãn hiển thị)``.
    domain_group: tuple[tuple[str, str], ...] = ()
    #: ``VanBanPhapLy``: ``(key, tên đầy đủ)`` — dùng để khớp văn bản **trong RAM**,
    #: nên khớp được cả khi người dùng gõ không dấu.
    documents: tuple[tuple[str, str], ...] = ()
    #: ``QuyetDinh``: ``(key, tên)`` — quyết định ban hành, tách khỏi căn cứ pháp lý.
    decisions: tuple[tuple[str, str], ...] = ()
    #: ``CoQuan``: tên cơ quan **đã tách** khỏi chuỗi nhồi.
    #:
    #: Đo được: **21/33** cạnh ``CO_THAM_QUYEN`` trỏ tới tên dài >200 ký tự — đó là 25
    #: chi nhánh văn phòng đăng ký đất đai nối bằng ``", "``, xáo trộn thứ tự. Nếu không
    #: tách thì tra ngược "Bộ Tư pháp ban hành thủ tục nào" sẽ không khớp gì.
    co_quan: tuple[str, ...] = ()


_vocabulary_cache: Vocabulary | None = None
_vocabulary_lock = asyncio.Lock()


def _query(session_run: Any) -> Any:  # pragma: no cover - chỉ để gõ kiểu
    return session_run


def _load_vocabulary_sync(run_id: str) -> Vocabulary:
    """Đọc từ điển. Chạy trong thread vì driver neo4j là đồng bộ."""
    with driver.session(database=settings.neo4j_database) as s:
        cap: set[str] = set()
        for r in s.run(
            "MATCH (x:CapHanhChinh {run_id: $r}) RETURN DISTINCT x.name AS n",
            r=run_id,
        ).data():
            # Chuỗi ghép 'Cấp tỉnh, Cấp xã' phải tách thành hai cấp nguyên tử.
            for phan in str(r["n"]).split(", "):
                if phan.strip():
                    cap.add(phan.strip())

        def read_value(nhan: str) -> tuple[str, ...]:
            rows = s.run(
                f"MATCH (x:{nhan} {{run_id: $r}}) RETURN DISTINCT x.name AS n ORDER BY n",
                r=run_id,
            ).data()
            return tuple(str(r["n"]) for r in rows)

        linh_vuc = read_value("LinhVuc")
        trang_thai = read_value("TrangThai")

        domain_group = tuple(
            (str(r["n"]), _domain_label(str(r["n"])))
            for r in s.run(
                "MATCH (x:DomainGroup {run_id: $r}) RETURN DISTINCT x.name AS n ORDER BY n",
                r=run_id,
            ).data()
        )

        documents = tuple(
            (str(r["k"]), str(r["ten"] or ""))
            for r in s.run(
                "MATCH (v:VanBanPhapLy {run_id: $r}) "
                "RETURN v.key AS k, v.name AS ten ORDER BY v.key",
                r=run_id,
            ).data()
        )
        decisions = tuple(
            (str(r["k"]), str(r["ten"] or ""))
            for r in s.run(
                "MATCH (d:QuyetDinh {run_id: $r}) "
                "RETURN d.key AS k, d.name AS ten ORDER BY d.key",
                r=run_id,
            ).data()
        )

        # Cơ quan: tách ", " để có tên **nguyên tử** — chuỗi nhồi 25 chi nhánh phải vỡ
        # ra thì tra ngược mới khớp.
        co_quan: set[str] = set()
        for r in s.run(
            "MATCH (a:CoQuan {run_id: $r}) RETURN DISTINCT a.name AS n",
            r=run_id,
        ).data():
            for phan in str(r["n"]).split(", "):
                ten = phan.strip()
                if ten:
                    co_quan.add(ten)

    return Vocabulary(
        run_id=run_id,
        cap=tuple(sorted(cap)),
        linh_vuc=linh_vuc,
        trang_thai=trang_thai,
        domain_group=domain_group,
        documents=documents,
        decisions=decisions,
        co_quan=tuple(sorted(co_quan)),
    )


def _domain_label(slug: str) -> str:
    """``'10. TAI_NGUYEN_MOI_TRUONG'`` → ``'Tài nguyên và Môi trường'``.

    Slug lạ thì làm sạch tại chỗ (bỏ số thứ tự, ``_``→space, viết hoa đầu) — không
    bao giờ để lộ nguyên slug thô ra câu trả lời.
    """
    body = slug.split(".", 1)[1].strip() if "." in slug else slug.strip()
    if body in DOMAIN_GROUP_LABELS:
        return DOMAIN_GROUP_LABELS[body]
    cleaned = body.replace("_", " ").strip().lower()
    return cleaned[:1].upper() + cleaned[1:] if cleaned else slug


async def vocabulary(*, refresh: bool = False) -> Vocabulary:
    """Từ điển đóng, nạp một lần rồi giữ trong RAM."""
    global _vocabulary_cache
    if _vocabulary_cache is not None and not refresh:
        return _vocabulary_cache
    async with _vocabulary_lock:
        if _vocabulary_cache is None or refresh:
            _vocabulary_cache = await asyncio.to_thread(
                _load_vocabulary_sync, settings.neo4j_run_id
            )
            logger.info(
                "Nạp từ điển đồ thị: %d cấp · %d lĩnh vực · %d văn bản",
                len(_vocabulary_cache.cap),
                len(_vocabulary_cache.linh_vuc),
                len(_vocabulary_cache.documents),
            )
    return _vocabulary_cache


def reset_vocabulary() -> None:
    """Xoá cache — dùng trong test và sau khi nạp lại đồ thị."""
    global _vocabulary_cache
    _vocabulary_cache = None


# ══════════════════════════════════════════════════════════════════════════
# 2. KHỚP VĂN BẢN — trong RAM, nên khớp được cả khi gõ không dấu
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class DocumentMatch:
    key: str
    name: str
    #: ``"number"`` = khớp số hiệu · ``"name"`` = khớp theo tên.
    matched_by: str
    #: ``"legal_document"`` hoặc ``"decision"``.
    kind: str = "legal_document"


@dataclass(slots=True)
class DocumentResolution:
    """Kết quả tìm văn bản trong câu hỏi."""

    #: Văn bản người dùng đã nêu nhưng **không có** trong đồ thị.
    missing: list[str] = field(default_factory=list)
    #: Đúng một văn bản → dùng được ngay.
    unique: DocumentMatch | None = None
    #: Nhiều văn bản cùng khớp → trả danh sách để người dùng chọn (phương án B).
    candidates: list[DocumentMatch] = field(default_factory=list)

    @property
    def ambiguous(self) -> bool:
        return self.unique is None and len(self.candidates) > 1


def _match_documents(
    question: str, vocabulary: Vocabulary, *, limit: int = 20
) -> DocumentResolution:
    """Tìm văn bản pháp lý được nhắc trong câu, **trong RAM**.

    Thứ tự ưu tiên:

    1. **Số hiệu khớp tuyệt đối** — ``102/2024/NĐ-CP`` → ``102/2024/ND CP``.
    2. **Số hiệu khớp một phần** — người dùng chỉ gõ ``102/2024``.
    3. **Tên khớp một phần** — *"Luật Đất đai"*;. So khớp **bỏ dấu cả hai phía** nên
       ``luat dat dai`` vẫn khớp ``Luật Đất đai số 31/2024/QH15``. Đây là lý do khớp
       trong RAM thay vì ``CONTAINS`` trong Cypher — Cypher không bỏ dấu được.
    """
    NUMBER_INDEX = 0
    document_numbers_found = document_numbers(question)
    name_phrases = document_name_phrases(question)

    if not document_numbers_found and not name_phrases:
        return DocumentResolution()

    matches: dict[str, DocumentMatch] = {}

    def add(match: DocumentMatch) -> None:
        matches.setdefault(match.key, match)

    # ① ② số hiệu
    for so in document_numbers_found:
        exact_matches = [d for d in vocabulary.documents if d[NUMBER_INDEX] == so]
        if exact_matches:
            for key, name in exact_matches:
                add(DocumentMatch(key, name, "number"))
            continue
        partial_matches = [d for d in vocabulary.documents if so and so in d[NUMBER_INDEX]]
        for key, name in partial_matches[:limit]:
            add(DocumentMatch(key, name, "number"))
        if not partial_matches:
            # Không có số hiệu nào nhưng có thể người dùng gõ tên kèm số sai.
            pass

    # ③ tên (chỉ khi không tìm được gì bằng số hiệu)
    if not matches:
        for phrase in name_phrases:
            normalized_phrase = strip_accents(phrase).strip()
            if len(normalized_phrase) < 3:
                continue
            for key, name in vocabulary.documents:
                if normalized_phrase in strip_accents(name):
                    add(DocumentMatch(key, name, "name"))
                if len(matches) >= limit:
                    break

    if not matches:
        missing = document_numbers_found or name_phrases
        return DocumentResolution(missing=list(missing))

    candidates = list(matches.values())
    if len(candidates) == 1:
        return DocumentResolution(unique=candidates[0])

    # Nhiều văn bản cùng khớp tên: xếp văn bản có cụm tên xuất hiện **sớm nhất** lên
    # trước (tên thường bắt đầu bằng "Luật Đất đai …"), rồi tới tên ngắn hơn. Nhờ vậy
    # "Luật Đất đai" đứng đầu danh sách thay vì bị chôn giữa 11 kết quả.
    normalized_phrase = [
        strip_accents(c).strip() for c in name_phrases if len(strip_accents(c).strip()) >= 3
    ]

    def rank_score(m: DocumentMatch) -> tuple[int, int, str]:
        name = strip_accents(m.name)
        position = min((name.find(c) for c in normalized_phrase if c in name), default=10_000)
        return (position, len(m.name), m.key)

    candidates.sort(key=rank_score)
    return DocumentResolution(candidates=candidates)


def _match_decisions(
    question: str, vocabulary: Vocabulary, *, limit: int = 20
) -> DocumentResolution:
    """Tìm quyết định ban hành trong câu, tách khỏi văn bản pháp lý.

    Chỉ khớp số hiệu (không khớp tên) vì dữ liệu hiện chỉ có số quyết định.
    Không khớp mờ: một số sai phải báo không có, không đoán quyết định gần nhất.
    """
    document_numbers_found = document_numbers(question)
    if not document_numbers_found:
        return DocumentResolution()

    matches: dict[str, DocumentMatch] = {}
    for so in document_numbers_found:
        exact_matches = [d for d in vocabulary.decisions if d[0] == so]
        if exact_matches:
            for key, name in exact_matches:
                matches.setdefault(key, DocumentMatch(key, name, "number", "decision"))
            continue
        partial_matches = [d for d in vocabulary.decisions if so and so in d[0]]
        for key, name in partial_matches[:limit]:
            matches.setdefault(key, DocumentMatch(key, name, "number", "decision"))

    if not matches:
        return DocumentResolution(missing=document_numbers_found)
    candidates = sorted(matches.values(), key=lambda item: item.key)
    if len(candidates) == 1:
        return DocumentResolution(unique=candidates[0])
    return DocumentResolution(candidates=candidates)


# ══════════════════════════════════════════════════════════════════════════
# 2b. KHỚP THỰC THỂ ĐÓNG — 0 token, ~0,01 ms, chỉ đọc RAM
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class EntityMatch:
    """Một thực thể đóng khớp trong câu hỏi.

    Đây là **cách Graph trả lời được mà không cần mã thủ tục**. Lĩnh vực, cấp, nhóm và
    cơ quan đều là từ điển đóng (8 · 3 · 5 · 33 giá trị), nằm sẵn trong RAM, nên tra
    không tốn token và không tốn embedding.
    """

    kind: str  #: ``co_quan`` · ``linh_vuc`` · ``cap`` · ``domain_group``
    value: str  #: giá trị dùng để truy vấn (slug với ``domain_group``).
    label: str  #: nhãn hiển thị cho người dùng.


#: Từ chung trong tên cơ quan, không đủ để định danh một cơ quan cụ thể.
#: Dùng cho khớp alias ("UBND tỉnh Gia Lai" ↔ "Ủy ban tỉnh Gia Lai").
_AGENCY_GENERIC_TOKENS: frozenset[str] = frozenset(
    {
        "uy",
        "ban",
        "nhan",
        "dan",
        "tinh",
        "thanh",
        "pho",
        "ubnd",
        "bo",
        "so",
        "co",
        "quan",
        "va",
        "cua",
    }
)


def _agency_core_tokens(name: str) -> set[str]:
    return {
        token
        for token in _tokens(name)
        if token not in _AGENCY_GENERIC_TOKENS
    }


def _match_agency(question_tokens: tuple[str, ...], agency_name: str) -> bool:
    """Khớp cơ quan theo **phần lõi** của tên, không theo toàn chuỗi.

    ``"UBND tỉnh Gia Lai"`` và ``"Ủy ban tỉnh Gia Lai"`` có chung lõi
    ``{"gia", "lai"}``. Tên quá ngắn như ``"Bộ"`` không có lõi nên không khớp,
    tránh trường hợp "Bộ" đè lên "Đường bộ".
    """
    tokens = _tokens(agency_name)
    # Phân biệt Bộ với Sở: hai tên có thể cùng lõi "công thương", nhưng
    # "Bộ Công Thương" không được khớp với câu chỉ nói "Sở Công Thương"
    # và ngược lại. Đây là khác biệt cấp cơ quan, không phải từ khoá thủ tục.
    if tokens and tokens[0] in {"bo", "so"} and tokens[0] not in question_tokens:
        return False
    core = _agency_core_tokens(agency_name)
    return len(core) >= 2 and core <= set(question_tokens)


def _match_entities(
    question: str, vocabulary: Vocabulary
) -> tuple[EntityMatch | None, list[EntityMatch]]:
    """Tìm thực thể đóng trong câu. Trả ``(deduped, không_rõ)``.

    Quy tắc: khớp theo **cụm từ liền** trên câu đã bỏ dấu; nhiều ứng viên thì **chuỗi
    dài nhất thắng** (cụ thể nhất). Nếu vẫn còn ≥2 ứng viên cùng độ dài → coi là **mơ
    hồ**, trả danh sách để tầng trên hỏi lại thay vì đoán.

    Vì sao phải dài nhất thắng: ``"Bộ Tư pháp"`` vừa khớp cơ quan ``Bộ Tư pháp`` vừa
    khớp một phần nhãn nhóm ``Tư pháp và Bổ trợ tư pháp``. Lấy chuỗi dài nhất trong
    **cùng một loại** mới đúng; khác loại thì ưu tiên cơ quan vì đó là thực thể hẹp hơn.
    """
    question_tokens = _tokens(question)
    candidates: list[EntityMatch] = []

    for name in vocabulary.co_quan:
        if _match_phrase(question_tokens, name) or _match_agency(question_tokens, name):
            candidates.append(EntityMatch("co_quan", name, name))
    for name in vocabulary.linh_vuc:
        if _match_phrase(question_tokens, name):
            candidates.append(EntityMatch("linh_vuc", name, name))
    for name in vocabulary.cap:
        if _match_phrase(question_tokens, name):
            candidates.append(EntityMatch("cap", name, name))
    for slug, label in vocabulary.domain_group:
        if _match_phrase(question_tokens, label) or _match_phrase(question_tokens, slug):
            candidates.append(EntityMatch("domain_group", slug, label))

    if not candidates:
        return None, []

    # Ưu tiên cụm khớp **dài nhất** trước; chỉ khi cùng độ dài mới ưu tiên cơ quan.
    # Trước đây cơ quan luôn thắng nên "Bộ" (một cơ quan) đè lên "Đường bộ" (lĩnh vực),
    # khiến câu hỏi theo lĩnh vực bị định tuyến sai.
    candidates.sort(
        key=lambda m: (-len(strip_accents(m.label)), m.kind != "co_quan")
    )
    # Cùng một cơ quan có thể xuất hiện với nhiều biến thể hoa/thường
    # ("Bộ Công Thương" / "Bộ Công thương"). Giữ biến thể đầu tiên để không
    # biến một câu rõ ràng thành câu hỏi lại; Graph dùng đúng tên canonical.
    seen: set[tuple[str, str]] = set()
    deduped: list[EntityMatch] = []
    for item in candidates:
        key = (item.kind, strip_accents(item.label).casefold())
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    candidates = deduped
    best = candidates[0]
    same_rank = [
        m
        for m in candidates
        if m.kind == best.kind
        and len(strip_accents(m.label)) == len(strip_accents(best.label))
    ]
    if len({m.value for m in same_rank}) == 1:
        return best, []
    return None, same_rank


# ══════════════════════════════════════════════════════════════════════════
# 3. INTENT — bảng khai báo, thứ tự = mức ưu tiên
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class IntentSpec:
    """Một loại câu hỏi graph.

    Thêm loại mới = thêm một dòng vào :data:`INTENTS`. Không sửa code đường đi.

    ``any_of``  : phải có **ít nhất một** cụm (so khớp bỏ dấu, không phân biệt hoa thường).
    ``all_of``  : phải có **tất cả** cụm.
    ``each_of`` : danh sách **nhóm**, mỗi nhóm phải có ít nhất một cụm.
    ``needs``   : tham số bắt buộc — ``"code"`` (mã thủ tục) / ``"document"`` (văn bản).

    ## Vì sao cần ``each_of`` chứ ``all_of`` không đủ

    Câu *"Lĩnh vực nào **nhiều thủ tục nhất**?"* — hai từ ``nhiều`` và ``nhất`` **không
    đứng cạnh nhau** (có ``thủ tục`` ở giữa), nên ``all_of=("nhieu nhat",)`` trượt. Còn
    muốn nhận cả *"nhiều nhất"* lẫn *"nhiều thủ tục nhất"* thì phải là **hoặc trong một
    nhóm**:

        each_of=(("nhieu nhat", "nhieu thu tuc nhat"), ("linh vuc",))

    Nhóm 1 (một trong hai cách nói "nhiều nhất") **và** nhóm 2 (phải nhắc lĩnh vực).
    """

    intent: str
    title: str
    template: str
    any_of: tuple[str, ...] = ()
    all_of: tuple[str, ...] = ()
    each_of: tuple[tuple[str, ...], ...] = ()
    needs: tuple[str, ...] = ()
    #: Câu trả lời khi truy vấn chạy được nhưng không có dòng nào. Phải **trung thực**,
    #: không được thay bằng quan hệ khác.
    empty: str = "Chưa ghi nhận thông tin này trong dữ liệu."


#: Tín hiệu **câu hỏi mà đồ thị KHÔNG có dữ liệu**.
#:
#: Tiêu chí là **dữ liệu**, không phải cảm tính: đồ thị chỉ có 11 loại cạnh, trong đó
#: **không có** cạnh nào cho hồ sơ, trình tự, phí, thời hạn, hình thức nộp hay điều kiện.
#: Những trường đó chỉ nằm trong chunk văn bản, nên phải do nhánh tìm kiếm nội dung trả lời.
#:
#: Ngược lại ``KET_QUA_XU_LY`` và ``DOI_TUONG_THUC_HIEN`` **có** trong đồ thị (49/49 thủ
#: tục) và giữ nguyên văn đầy đủ (đo được: ``KetQua`` dài tới 911 ký tự), nên câu *"làm
#: xong nhận được gì"* **không** nằm trong danh sách này — graph trả lời nhanh hơn
#: (12 ms so với ~400 ms) và không bị header chunk làm nhiễu.
CONTENT_SIGNALS: tuple[str, ...] = (
    "ho so",
    "thanh phan",
    "giay to can",
    "trinh tu",
    "cac buoc",
    "buoc thuc hien",
    "le phi",
    "phi",
    "thoi han",
    "bao lau",
    "bao nhieu ngay",
    "dieu kien",
    "nop o dau",
    "cach thuc",
    "mau don",
    "quy dinh gi",
)


INTENTS: tuple[IntentSpec, ...] = (
    # ── Nhóm KHÔNG cần mã thủ tục: neo vào thực thể đóng, hoặc thống kê ──────
    # Đây là phần làm Graph khác hẳn fact_lookup: trả lời được mà **không cần mã**,
    # **0 token**, ~0,01 ms tra từ điển RAM.
    IntentSpec(
        intent="STATS_BY_FIELD",
        title="Lĩnh vực nào nhiều thủ tục nhất",
        template="STATS_BY_FIELD",
        each_of=(("nhieu nhat", "nhieu thu tuc nhat"), ("linh vuc",)),
        empty="Chưa ghi nhận lĩnh vực nào.",
    ),
    IntentSpec(
        intent="STATS_BY_AGENCY",
        title="Cơ quan nào ban hành nhiều thủ tục nhất",
        template="STATS_BY_AGENCY",
        each_of=(("nhieu nhat", "nhieu thu tuc nhat"), ("co quan", "ban hanh")),
        empty="Chưa ghi nhận cơ quan ban hành nào.",
    ),
    IntentSpec(
        intent="TOP_DOCUMENTS",
        title="Văn bản làm căn cứ cho nhiều thủ tục nhất",
        template="TOP_DOCUMENTS",
        # Viết dạng **liền** vì ``_match_phrase`` đòi các từ đứng cạnh nhau.
        each_of=(("nhieu nhat", "nhieu thu tuc nhat"), ("van ban",)),
        empty="Chưa ghi nhận văn bản pháp lý nào.",
    ),
    IntentSpec(
        intent="PROCEDURES_BY_DOCUMENT",
        title="Thủ tục có văn bản làm căn cứ",
        template="PROCEDURES_BY_DOCUMENT",
        any_of=("thu tuc nao", "nhung thu tuc", "ap dung cho", "can cu cua"),
        needs=("document",),
        empty="Chưa ghi nhận thủ tục nào dùng văn bản này làm căn cứ.",
    ),
    # ── Nhóm cần MÃ THỦ TỤC (đi xuôi từ một thủ tục) ─────────────────────
    IntentSpec(
        intent="SHARED_LEGAL_BASIS",
        title="Thủ tục cùng căn cứ pháp lý",
        template="SHARED_LEGAL_BASIS",
        any_of=("cung can cu", "chung can cu", "cung van ban", "tuong tu", "lien quan"),
        needs=("code",),
        empty="Thủ tục này chưa ghi nhận căn cứ pháp lý chung với thủ tục nào khác.",
    ),
    # Hai bước + lọc ở đích: "văn bản căn cứ nào do Bộ Y tế ban hành". Trước đây phải
    # từ chối vì chưa có template cho tổ hợp này; nay là một dòng trong bảng SHAPES.
    IntentSpec(
        intent="LEGAL_BASIS_BY_AGENCY",
        title="Văn bản căn cứ do một cơ quan ban hành",
        template="LEGAL_BASIS_BY_AGENCY",
        any_of=("van ban", "can cu", "phap ly"),
        needs=("code", "agency"),
        empty="Không có văn bản nào do cơ quan đã nêu ban hành cho thủ tục này.",
    ),
    IntentSpec(
        intent="LEGAL_BASIS_OF_PROCEDURE",
        title="Văn bản là căn cứ pháp lý",
        template="LEGAL_BASIS_OF_PROCEDURE",
        any_of=("can cu", "van ban nao", "phap ly", "dua tren", "quy dinh boi"),
        needs=("code",),
        empty="Chưa ghi nhận văn bản làm căn cứ cho thủ tục này.",
    ),
    IntentSpec(
        intent="AGENCY",
        title="Cơ quan liên quan",
        template="AGENCY",
        any_of=(
            "co quan",
            "ban hanh",
            "tham quyen",
            "phoi hop",
            "uy quyen",
            "don vi nao",
            "do ai",
            "ai lam",
        ),
        needs=("code",),
        empty="Chưa ghi nhận thông tin cơ quan cho thủ tục này.",
    ),
    IntentSpec(
        intent="COMPONENTS_OF_PROCEDURE",
        title="Các thủ tục thành phần của thủ tục liên thông",
        template="COMPONENTS_OF_PROCEDURE",
        any_of=(
            "thanh phan",
            "gom",
            "bao gom",
            "cac thu tuc con",
            "lien thong voi",
            "thu tuc lien thong",
        ),
        needs=("code",),
        empty="Thủ tục này chưa ghi nhận thành phần liên thông.",
    ),
    IntentSpec(
        intent="PROCEDURE_RELATIONS",
        title="Quan hệ thủ tục",
        template="PROCEDURE_RELATIONS",
        any_of=(
            "lien quan",
            "lien thong",
            "thanh phan",
            "thuoc thu tuc",
        ),
        needs=("code",),
        empty="Chưa ghi nhận quan hệ thủ tục nào cho thủ tục này.",
    ),
    IntentSpec(
        intent="CLASSIFY",
        title="Phân loại thủ tục",
        template="CLASSIFY",
        any_of=(
            "linh vuc",
            "cap nao",
            "cap thuc hien",
            # Câu hỏi về cấp của **một thủ tục đã nêu mã** thường viết "ở cấp tỉnh",
            # "cấp xã". Thiếu các cụm này thì ``PROCEDURES_BY_LEVEL`` (đi ngược từ cấp)
            # sẽ cướp mất — dù câu hỏi đang nói về MỘT thủ tục, không phải liệt kê.
            "o cap",
            "cap tinh",
            "cap xa",
            "cap bo",
            # "cấp giải quyết" là cách nói rất phổ biến nhưng KHÔNG khớp "cấp nào" hay
            # "cấp thực hiện". Đo được: "… cơ quan ban hành, cấp giải quyết và kết quả"
            # chỉ ra 2 phần (thiếu hẳn phần cấp) trước khi thêm cụm này.
            "cap giai quyet",
            "thuoc",
            "nhom",
            "trang thai",
            "hieu luc",
            "loai thu tuc",
        ),
        needs=("code",),
        empty="Chưa ghi nhận thông tin phân loại cho thủ tục này.",
    ),
    IntentSpec(
        intent="RESULT",
        title="Kết quả nhận được khi hoàn thành thủ tục",
        template="RESULT",
        any_of=(
            "ket qua",
            "duoc gi",
            "nhan duoc",
            "duoc nhan",
            "cap giay",
            "trao giay",
            "giay to gi",
        ),
        needs=("code",),
        empty="Chưa ghi nhận kết quả xử lý cho thủ tục này.",
    ),
    IntentSpec(
        intent="AUDIENCE",
        title="Đối tượng thực hiện thủ tục",
        template="AUDIENCE",
        any_of=(
            "doi tuong",
            "ai duoc",
            "danh cho ai",
            "ai phai lam",
            "to chuc hay ca nhan",
        ),
        needs=("code",),
        empty="Chưa ghi nhận đối tượng thực hiện cho thủ tục này.",
    ),
    # ── Nhóm ĐI NGƯỢC từ thực thể đóng → danh sách thủ tục ───────────────
    # Cần một thực thể (cơ quan / cấp / lĩnh vực / nhóm) nhưng **KHÔNG cần mã thủ
    # tục**. Đây chính là nhóm câu mà fact_lookup và hybrid đều không trả lời được:
    # chúng không đếm và không liệt kê đủ được.
    IntentSpec(
        intent="COUNT_BY_AGENCY",
        title="Số thủ tục do một cơ quan ban hành",
        template="COUNT_BY_AGENCY",
        each_of=(("bao nhieu", "so luong", "dem"), ("co quan", "ban hanh")),
        needs=("agency",),
        empty="Cơ quan này chưa ghi nhận thủ tục nào.",
    ),
    # Không có từ khoá: đây là intent **cấu trúc** cho câu hai bước
    # "thủ tục X do cơ quan nào ban hành và cơ quan đó có bao nhiêu thủ tục".
    # Planner chọn intent này sau khi yêu cầu đầu đã xác định được mã thủ tục.
    IntentSpec(
        intent="COUNT_AFTER_AGENCY",
        title="Số thủ tục của cơ quan ban hành một thủ tục",
        template="COUNT_AFTER_AGENCY",
        needs=("code",),
        empty="Cơ quan này chưa ghi nhận thủ tục nào.",
    ),
    IntentSpec(
        intent="COUNT_BY_LEVEL",
        title="Số thủ tục theo cấp thực hiện",
        template="COUNT_BY_LEVEL",
        each_of=(("bao nhieu", "so luong", "dem"), ("cap",)),
        needs=("level",),
        empty="Chưa ghi nhận thủ tục nào ở cấp này.",
    ),
    IntentSpec(
        intent="COUNT_BY_FIELD",
        title="Số thủ tục theo lĩnh vực",
        template="COUNT_BY_FIELD",
        each_of=(("bao nhieu", "so luong", "dem"), ("linh vuc",)),
        needs=("field",),
        empty="Chưa ghi nhận thủ tục nào trong lĩnh vực này.",
    ),
    IntentSpec(
        intent="PROCEDURES_BY_AGENCY",
        title="Thủ tục do một cơ quan thực hiện",
        template="PROCEDURES_BY_AGENCY",
        any_of=("ban hanh", "co quan", "tham quyen", "phoi hop", "uy quyen", "thuoc"),
        needs=("agency",),
        empty="Cơ quan này chưa ghi nhận thủ tục nào.",
    ),
    IntentSpec(
        intent="PROCEDURES_BY_LEVEL",
        title="Thủ tục theo cấp thực hiện",
        template="PROCEDURES_BY_LEVEL",
        any_of=("cap", "thuc hien"),
        needs=("level",),
        empty="Chưa ghi nhận thủ tục nào ở cấp này.",
    ),
    IntentSpec(
        intent="PROCEDURES_BY_FIELD",
        title="Thủ tục theo lĩnh vực",
        template="PROCEDURES_BY_FIELD",
        any_of=("linh vuc", "thuoc"),
        needs=("field",),
        empty="Chưa ghi nhận thủ tục nào trong lĩnh vực này.",
    ),
    IntentSpec(
        intent="PROCEDURES_BY_GROUP",
        title="Thủ tục theo nhóm lĩnh vực",
        template="PROCEDURES_BY_GROUP",
        any_of=("nhom",),
        needs=("group",),
        empty="Chưa ghi nhận thủ tục nào trong nhóm này.",
    ),
    IntentSpec(
        intent="SUBGRAPH",
        title="Toàn cảnh quan hệ",
        template="SUBGRAPH",
        # **Phải có từ khoá.** Trước đây hình dạng này không có từ khoá nào nên nó khớp
        # *mọi* câu: câu "thủ tục 1.115374 là gì?" (hỏi thông tin định danh) bị nhận thành
        # "hỏi toàn cảnh quan hệ" và đi nhầm nhánh. Đo được: 4 câu sai trong 32 vì lý do này.
        any_of=(
            "moi quan he",
            "toan canh",
            "tat ca quan he",
            "cac quan he",
            "quan he cua",
            "lien quan toi",
        ),
        needs=("code",),
        empty="Thủ tục này chưa có quan hệ nào trong đồ thị.",
    ),
    # Chỉ được chọn qua intent từ planner (facet related_procedures + subject decision).
    # Không có từ khoá nên classify không tự chọn.
    IntentSpec(
        intent="PROCEDURES_BY_DECISION",
        title="Thủ tục thuộc quyết định",
        template="PROCEDURES_BY_DECISION",
        needs=("document",),
        empty="Chưa ghi nhận thủ tục nào thuộc quyết định này.",
    ),
    IntentSpec(
        intent="PROCEDURES_BY_COMPONENT",
        title="Thủ tục cha của một thành phần",
        template="PROCEDURES_BY_COMPONENT",
        any_of=(
            "thuoc thu tuc nao",
            "thanh phan cua",
            "cha cua",
            "thuoc lien thong nao",
        ),
        needs=("component_code",),
        empty="Chưa ghi nhận thủ tục cha cho thành phần này.",
    ),
)


def _decision_intent() -> IntentSpec:
    """Intent cho quyết định ban hành, không tham gia phân loại từ khoá.

    Planner chọn intent này từ facet + kiểu subject; không có danh sách cụm từ.
    """
    return IntentSpec(
        intent="PROCEDURES_BY_DECISION",
        title="Thủ tục thuộc quyết định",
        template="PROCEDURES_BY_DECISION",
        needs=("document",),
        empty="Chưa ghi nhận thủ tục nào thuộc quyết định này.",
    )


_TOKEN = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> tuple[str, ...]:
    """Tách câu thành **dãy** từ, bỏ dấu, **giữ thứ tự**."""
    return tuple(_TOKEN.findall(strip_accents(text)))


def _match_phrase(question_tokens: tuple[str, ...], phrase: str) -> bool:
    """Cụm có xuất hiện **liền nhau** trong câu không.

    Vì sao phải liền nhau, không phải chỉ "có đủ các từ": đo được một khớp sai thật.
    Câu hỏi về **cơ quan** *"… để làm thủ tục mua nhà. Cho tôi hỏi quy định này do đâu
    ban hành, cơ quan nào có thẩm quyền …"* chứa đủ ba từ ``thủ`` ``tục`` ``nào`` (từ
    "thủ tục" và "cơ quan nào" ở hai chỗ khác nhau), nên so theo **tập từ** khớp nhầm
    ``PROCEDURES_BY_DOCUMENT`` và câu hỏi về cơ quan bị báo thành câu hỏi văn bản.

    Đòi liền nhau thì *"thủ tục nào"* chỉ khớp khi thật sự là cụm đó. Đổi lại, các cụm
    từ khoá phải viết đúng dạng liền (xem ``TOP_DOCUMENTS``).
    """
    kim = _tokens(phrase)
    if not kim:
        return False
    n = len(kim)
    return any(question_tokens[i : i + n] == kim for i in range(len(question_tokens) - n + 1))


def _match_keywords(spec: IntentSpec, question_tokens: tuple[str, ...]) -> bool:
    """Spec có khớp **từ khoá** của câu không — chưa xét tham số bắt buộc."""
    if not (spec.any_of or spec.all_of or spec.each_of):
        # Intent cấu trúc (ví dụ PROCEDURES_BY_DECISION) chỉ được planner chọn;
        # không tham gia phân loại từ khoá.
        return False
    if spec.all_of and not all(_match_phrase(question_tokens, x) for x in spec.all_of):
        return False
    if spec.any_of and not any(_match_phrase(question_tokens, x) for x in spec.any_of):
        return False
    for group in spec.each_of:
        if not any(_match_phrase(question_tokens, x) for x in group):
            return False
    return True


def _has_keyword_match(spec: IntentSpec) -> bool:
    """Spec có khai báo từ khoá nào không (để loại ``SUBGRAPH`` khỏi suy luận)."""
    return bool(spec.any_of or spec.all_of or spec.each_of)


def _is_available(
    *,
    has_code: bool = False,
    has_document: bool = False,
    has_agency: bool = False,
    has_level: bool = False,
    has_field: bool = False,
    has_group: bool = False,
) -> set[str]:
    """Tập tham số **đã có** cho lần truy vấn này."""
    ra: set[str] = set()
    if has_code:
        ra.add("code")
    if has_document:
        ra.add("document")
    if has_agency:
        ra.add("agency")
    if has_level:
        ra.add("level")
    if has_field:
        ra.add("field")
    if has_group:
        ra.add("group")
    return ra


_ENTITY_KIND_TO_PARAM = {
    "co_quan": "agency",
    "cap": "level",
    "linh_vuc": "field",
    "domain_group": "group",
}


def classify(
    question: str,
    *,
    has_code: bool,
    has_document: bool,
    entity: EntityMatch | None = None,
) -> IntentSpec | None:
    """Chọn spec đầu tiên khớp **và đủ tham số**. Không có → ``None``."""
    available = _is_available(
        has_code=has_code,
        has_document=has_document,
        has_agency=bool(entity and entity.kind == "co_quan"),
        has_level=bool(entity and entity.kind == "cap"),
        has_field=bool(entity and entity.kind == "linh_vuc"),
        has_group=bool(entity and entity.kind == "domain_group"),
    )
    question_tokens = _tokens(question)

    for spec in INTENTS:
        if any(x not in available for x in spec.needs):
            continue
        if not _match_keywords(spec, question_tokens):
            continue
        # Spec cần thực thể thì thực thể đó phải **đúng loại** — tránh trường hợp có
        # "Cấp xã" trong câu mà lại chạy template cơ quan.
        if "agency" in spec.needs or "level" in spec.needs:
            if entity is None or _ENTITY_KIND_TO_PARAM.get(entity.kind) not in spec.needs:
                continue
        if "field" in spec.needs or "group" in spec.needs:
            if entity is None or _ENTITY_KIND_TO_PARAM.get(entity.kind) not in spec.needs:
                continue
        return spec

    # Không spec nào khớp. Nhưng nếu câu **rõ là xin danh sách** và đã khớp một thực thể, thì
    # thực thể đó tự nó là câu trả lời: *"Bộ Y tế quy định thủ tục nào"* vẫn là liệt kê theo cơ
    # quan, dù động từ "quy định" không nằm trong danh sách từ khoá của spec nào.
    #
    # Đây là **dự phòng cấu trúc**, không phải đoán nghĩa: hai điều kiện đều kiểm được — đại từ
    # nghi vấn dạng liệt kê, và thực thể đóng đã khớp.
    if is_list_question(question):
        return _list_spec(entity)
    return None


#: Dấu hiệu **cấu trúc** của câu hỏi liệt kê: "thủ tục nào", "những thủ tục", "bao nhiêu thủ
#: tục". Đây là dấu hiệu ngữ pháp (đại từ nghi vấn + danh từ), không phải danh sách động từ
#: nghiệp vụ — nhờ vậy không phải thêm mẫu mỗi lần gặp cách nói mới.
LIST_QUESTION_SIGNALS: tuple[str, ...] = (
    "thu tuc nao",
    "thu tuc gi",
    "nhung thu tuc",
    "danh sach thu tuc",
    "bao nhieu thu tuc",
    "gom nhung thu tuc",
)

#: Loại thực thể → intent liệt kê tương ứng.
LIST_INTENT_BY_TYPE: dict[str, str] = {
    "co_quan": "PROCEDURES_BY_AGENCY",
    "cap": "PROCEDURES_BY_LEVEL",
    "linh_vuc": "PROCEDURES_BY_FIELD",
    "domain_group": "PROCEDURES_BY_GROUP",
}


def is_list_question(question: str) -> bool:
    """Câu hỏi có phải dạng **xin danh sách** thủ tục không.

    Chỉ dùng khi không spec nào khớp: nếu câu đã khớp một quan hệ cụ thể thì quan hệ đó mới là
    điều người dùng hỏi.
    """
    question_tokens = _tokens(question)
    return any(_match_phrase(question_tokens, x) for x in LIST_QUESTION_SIGNALS)


def _list_spec(entity: EntityMatch | None) -> IntentSpec | None:
    """Spec liệt kê ứng với loại thực thể đã khớp."""
    if entity is None:
        return None
    intent_name = LIST_INTENT_BY_TYPE.get(entity.kind)
    if not intent_name:
        return None
    return next((s for s in INTENTS if s.intent == intent_name), None)


#: Số phần tối đa khi một câu hỏi có nhiều ý. Quá 4 thì câu trả lời dài, người đọc bỏ.
MAX_PARTS = 4


def classify_all(
    question: str,
    *,
    has_code: bool,
    has_document: bool,
    entity: EntityMatch | None = None,
) -> list[IntentSpec]:
    """**Mọi** intent khớp và đủ tham số, theo thứ tự ưu tiên trong ``INTENTS``.

    Vì sao cần: một câu hỏi thật thường có nhiều ý —

        "thủ tục này do **Bộ nào ban hành**, **cấp nào giải quyết**, ai là người có
         thẩm quyền ký và làm xong thì **nhận được kết quả gì**?"

    Đo được: ba ý đầu/cuối đều trả lời được từ đồ thị (``AGENCY`` · ``CLASSIFY`` ·
    ``RESULT``) nhưng :func:`classify` chỉ trả ý đầu, nên câu trả lời thiếu 2/3.

    ``SUBGRAPH`` (không có từ khoá) bị loại khỏi đây vì nó khớp **mọi** câu — thêm nó
    vào mọi câu nhiều ý là biến câu trả lời thành đổ toàn cảnh. Nếu không khớp gì khác
    thì quay về :func:`classify` để giữ nguyên hành vi cũ (kể cả ``SUBGRAPH``).
    """
    available = _is_available(
        has_code=has_code,
        has_document=has_document,
        has_agency=bool(entity and entity.kind == "co_quan"),
        has_level=bool(entity and entity.kind == "cap"),
        has_field=bool(entity and entity.kind == "linh_vuc"),
        has_group=bool(entity and entity.kind == "domain_group"),
    )
    question_tokens = _tokens(question)
    matches: list[IntentSpec] = []

    for spec in INTENTS:
        if not _has_keyword_match(spec):
            continue
        if any(x not in available for x in spec.needs):
            continue
        if not _match_keywords(spec, question_tokens):
            continue
        entity_kinds = {"agency", "level", "field", "group"}
        if entity_kinds & set(spec.needs):
            if entity is None or _ENTITY_KIND_TO_PARAM.get(entity.kind) not in spec.needs:
                continue
        matches.append(spec)
        if len(matches) >= MAX_PARTS:
            break

    if matches:
        return matches
    fallback = classify(question, has_code=has_code, has_document=has_document, entity=entity)
    return [fallback] if fallback is not None else []


def _specs_for_facets(
    facets: list[str],
    *,
    code: str | None,
    entity: EntityMatch | None,
    document_kind: str = "",
) -> list[IntentSpec]:
    """Đổi facet đã được QuestionFrame hiểu sang template Graph trong allowlist."""
    by_intent = {spec.intent: spec for spec in INTENTS}
    intents: list[str] = []

    if document_kind == "decision" and "related_procedures" in facets:
        return [_decision_intent()]

    if code:
        mapping = {
            "issuing_agency": "AGENCY",
            "implementing_agency": "AGENCY",
            "coordinating_agency": "AGENCY",
            "authorized_agency": "AGENCY",
            "administrative_level": "CLASSIFY",
            "field": "CLASSIFY",
            "domain_group": "CLASSIFY",
            "status": "CLASSIFY",
            "target_audience": "AUDIENCE",
            "components": "COMPONENTS_OF_PROCEDURE",
            "parent_interlinked": "PROCEDURES_BY_COMPONENT",
            "procedure_relations": "PROCEDURE_RELATIONS",
            "related_procedures": "PROCEDURE_RELATIONS",
        }
        intents.extend(mapping[facet] for facet in facets if facet in mapping)
    elif entity is not None:
        reverse = {
            "co_quan": "PROCEDURES_BY_AGENCY",
            "cap": "PROCEDURES_BY_LEVEL",
            "linh_vuc": "PROCEDURES_BY_FIELD",
            "domain_group": "PROCEDURES_BY_GROUP",
        }
        intent = reverse.get(entity.kind)
        if intent and any(
            facet in facets
            for facet in (
                "issuing_agency",
                "implementing_agency",
                "administrative_level",
                "field",
                "domain_group",
            )
        ):
            intents.append(intent)

    return [by_intent[name] for name in dict.fromkeys(intents) if name in by_intent]


#: Tên công khai cho hai bước khớp **trong RAM** (không tốn token, không gọi mạng).
#:
#: Bộ định danh dùng chúng để gom mọi thứ về một chỗ. Có tên công khai để chỗ khác không
#: phải gọi hàm riêng tư — gọi hàm riêng tư là tự cho phép mình phá vỡ ranh giới module, và
#: lần sau đổi cấu trúc bên trong là vỡ ở nơi không ai ngờ.
#: Cách nói về cấp hành chính → giá trị chuẩn trong đồ thị.
#:
#: Chỉ nhận cụm **có chữ "cấp"** hoặc tên cấp đứng riêng trong câu hỏi dạng liệt kê. Cố ý
#: không nhận mỗi chữ "huyện"/"xã" trần: chúng xuất hiện trong tên cơ quan ("UBND huyện…")
#: và trong tên thủ tục, nên nhận bừa sẽ biến câu hỏi về một thủ tục cụ thể thành câu hỏi cấp.
LEVEL_ALIASES: tuple[tuple[str, str], ...] = (
    ("cap trung uong", "Cấp bộ"),
    ("cap bo", "Cấp bộ"),
    ("cap tinh", "Cấp tỉnh"),
    ("cap thanh pho", "Cấp tỉnh"),
    ("cap huyen", "Cấp huyện"),
    ("cap quan", "Cấp huyện"),
    ("cap thi xa", "Cấp huyện"),
    ("cap xa", "Cấp xã"),
    ("cap phuong", "Cấp xã"),
)


def unknown_level(question: str, vocabulary: Vocabulary) -> str:
    """Cấp hành chính mà câu hỏi nêu **nhưng dữ liệu không có**. ``""`` = không kết luận.

    Đây là luật "chưa ghi nhận ≠ không có": người dùng hỏi đúng một cấp có thật trong hệ thống
    hành chính, nhưng bộ dữ liệu 49 thủ tục của Gia Lai chưa có cấp đó. Trả lời *"chưa ghi
    nhận"* đúng hơn hẳn việc mời họ chọn một thủ tục không liên quan.
    """
    question_tokens = _tokens(question)
    for phrase, level in LEVEL_ALIASES:
        if not _match_phrase(question_tokens, phrase):
            continue
        if level not in vocabulary.cap:
            return level
        # Có trong dữ liệu thì để ``PROCEDURES_BY_LEVEL`` xử lý — không kết luận ở đây.
        return ""
    return ""


match_documents = _match_documents
match_decisions = _match_decisions
match_entities = _match_entities


def has_phrase(question: str, phrase: str) -> bool:
    """Câu có chứa cụm từ này không — so theo **từ**, bỏ dấu, đòi các từ đứng liền nhau."""
    return _match_phrase(_tokens(question), phrase)


def phrase_position(question: str, phrase: str) -> int:
    """Vị trí **từ** đầu tiên của cụm từ trong câu; ``-1`` nếu không có.

    Cần vị trí, không chỉ cần "có hay không": câu *"Tôi muốn làm thủ tục cấp giấy khai sinh.
    Thủ tục này cần gì?"* có tiền ngữ **trước** đại từ, còn *"Thủ tục này cần gì?"* thì không.
    Hai câu khác nhau hoàn toàn về cách xử lý.
    """
    question_tokens = _tokens(question)
    # ``_tokens`` trả **tuple**; so với ``list`` thì luôn sai (đây là lỗi đã mắc).
    phrase_tokens = tuple(phrase.split())
    if not phrase_tokens:
        return -1
    for i in range(len(question_tokens) - len(phrase_tokens) + 1):
        if question_tokens[i : i + len(phrase_tokens)] == phrase_tokens:
            return i
    return -1


#: Dạng có dấu. Cần kiểm trước vì ``do`` (giới từ "do") và ``đó`` (đại từ) bị
#: gộp làm một sau khi bỏ dấu; nếu chỉ kiểm dạng không dấu thì câu
#: "các thủ tục do Bộ ... ban hành" bị hiểu nhầm là "thủ tục đó".
DEMONSTRATIVES_ACCENTED: tuple[str, ...] = (
    "thủ tục này",
    "thủ tục đó",
    "thủ tục trên",
    "thủ tục vừa nêu",
    "quy định này",
    "văn bản này",
    "hồ sơ này",
    "trường hợp này",
)


def demonstrative_position(question: str) -> int:
    """Vị trí đại từ chỉ định **sớm nhất** trong câu; ``-1`` nếu không có.

    Ưu tiên dạng có dấu để phân biệt ``do`` với ``đó``. Với câu không dấu, bỏ
    qua cụm nhập nhằng ``thu tuc do``; các cụm còn lại vẫn nhận được.
    """
    raw = question.casefold()
    for phrase in DEMONSTRATIVES_ACCENTED:
        if phrase in raw:
            return raw.index(phrase)

    for phrase in DEMONSTRATIVES:
        if phrase == "thu tuc do":
            continue
        if (vi_tri := phrase_position(question, phrase)) >= 0:
            return vi_tri
    return -1


def missing_identity_intent(
    question: str, *, has_code: bool, has_document: bool
) -> IntentSpec | None:
    """Spec **khớp từ khoá** nhưng thiếu tham số định danh.

    Dùng để báo đúng lý do khi từ chối. Ví dụ câu:

        "… quy định này do đâu ban hành, cơ quan nào có thẩm quyền giải quyết,
         có cơ quan nào phối hợp hay được ủy quyền không?"

    khớp ``AGENCY`` rõ ràng (đủ bốn cụm từ khoá) nhưng không nêu mã thủ tục. Nếu chỉ
    trả ``None`` từ :func:`classify`, thông báo sẽ nói *"không khớp loại câu hỏi quan
    hệ nào"* — **sai**, và người dùng sẽ tưởng nhánh graph không hỗ trợ loại câu này.
    """
    available = _is_available(has_code=has_code, has_document=has_document)
    question_tokens = _tokens(question)

    for spec in INTENTS:
        # Spec **không có từ khoá** (SUBGRAPH) khớp mọi câu, nên không được dùng để
        # kết luận "câu này thuộc loại quan hệ X". Bỏ qua để thông báo không nói sai.
        if not _has_keyword_match(spec):
            continue
        if not _match_keywords(spec, question_tokens):
            continue
        if any(x not in available for x in spec.needs):
            return spec
    return None


#: Từ đánh dấu **mệnh đề đang được hỏi**.
INTERROGATIVES: tuple[str, ...] = (
    "gi",
    "nao",
    "bao nhieu",
    "bao lau",
    "o dau",
    "the nao",
    "ra sao",
    "khi nao",
    "may",
    "ai",
    "dau",
)

#: Tách mệnh đề: dấu câu **và** các cụm dẫn chuyện thường gặp.
_CLAUSE_SEP = re.compile(
    r"[.;:,?!]|\b(?:cho toi hoi|toi muon hoi|toi hoi|xin hoi|hoi rang|"
    r"nhu sau|vay thi|the thi|nhung|va)\b"
)

#: Chỗ giữ tạm dấu chấm **nằm giữa hai chữ số** (``1.001699``).
#:
#: Đo được: cắt câu theo ``[.;:,?!]`` chẻ đôi **mã thủ tục** —
#: ``"thu tuc 1.001699 do ai ban hanh"`` thành ``"thu tuc 1"`` + ``"001699 do ai…"``.
#: Tách giữa mã làm mất cụm từ khoá bắc qua chỗ cắt (``"cấp nào"`` nằm vắt hai mệnh đề
#: thì không mệnh đề nào khớp). Ký tự ``\x00`` không xuất hiện trong câu người dùng.
_DECIMAL_DOT_PATTERN = re.compile(r"(?<=\d)\.(?=\d)")


def _clauses(question: str) -> list[str]:
    """Tách câu thành mệnh đề (bỏ dấu trước khi tách để khớp ``và``/``nhưng``).

    Dấu chấm **giữa hai chữ số** được bảo vệ để không chẻ đôi mã thủ tục/văn bản.
    """
    flattened = _DECIMAL_DOT_PATTERN.sub("\x00", strip_accents(question))
    return [c.replace("\x00", ".").strip() for c in _CLAUSE_SEP.split(flattened) if c and c.strip()]


def _is_interrogative(clause: str) -> bool:
    tokens = _tokens(clause)
    return any(_match_phrase(tokens, x) for x in INTERROGATIVES)


def count_asks(question: str) -> int:
    """Đếm số **ý** trong câu = số mệnh đề chứa ít nhất một tín hiệu **quan hệ**.

    ## Vì sao không đếm từ hỏi

    Bản đầu đếm mệnh đề có từ hỏi (``gì``/``nào``/``ai``…). Đo trên 7 cách nói thì hỏng
    4 ca, vì người Việt hay **liệt kê** thay vì hỏi từng ý:

        "Cho tôi biết cơ quan ban hành, cấp giải quyết và kết quả của thủ tục 1.001699"
        "Thủ tục 1.001699: cơ quan ban hành? cấp giải quyết? kết quả?"

    Hai câu trên **không có từ hỏi nào** nên bản cũ đếm ra 0 → trả một ý. Ngoài ra
    ``sọ não`` và ``máy`` khi bỏ dấu thành ``nao``/``may`` — trùng với ``nào``/``mấy`` —
    nên đếm từ hỏi còn bị **dương tính giả** ngay trong phần dẫn chuyện.

    ## Vì sao không đếm intent khớp

    Câu *"thủ tục này có thủ tục nào cùng căn cứ pháp lý?"* chỉ **một** ý nhưng khớp hai
    intent (``SHARED_LEGAL_BASIS`` và ``LEGAL_BASIS_OF_PROCEDURE`` — cùng chữ "căn cứ").
    Đếm intent sẽ gộp thành hai phần, thêm một mục người dùng không hỏi.

    ## Cách đang dùng

    Mỗi **mệnh đề** chứa ≥1 tín hiệu quan hệ = một ý. Nhờ vậy:

        "… cơ quan ban hành, cấp giải quyết và kết quả"    → 3 mệnh đề → 3 ý
        "… cùng căn cứ pháp lý?"                          → 1 mệnh đề → 1 ý
        "… do cơ quan nào ban hành và căn cứ văn bản nào?" → 2 mệnh đề → 2 ý

    Đếm **dư** thì vô hại (chỉ tốn thêm một lượt phân loại, và vẫn phải qua điều kiện
    "dựng được ≥2 phần" mới ghép); đếm **thiếu** mới là lỗi thật. Nên thà đếm dư.
    """
    count = 0
    for clause in _clauses(question):
        tokens = _tokens(clause)
        if any(_match_phrase(tokens, x) for x in RELATION_SIGNALS):
            count += 1
    return max(count, 1)


def _relation_signals() -> tuple[str, ...]:
    """Mọi cụm từ khoá của mọi intent — dùng để biết mệnh đề đang hỏi **quan hệ**."""
    signals: set[str] = set()
    for spec in INTENTS:
        signals.update(spec.any_of)
        signals.update(spec.all_of)
        for group in spec.each_of:
            signals.update(group)
    return tuple(sorted(signals))


RELATION_SIGNALS: tuple[str, ...] = _relation_signals()

#: Cụm chỉ **một** thủ tục cụ thể đã nói ở trước ("thủ tục này/dó/trên", "quy định này").
#: Có cụm này thì câu đang nói về MỘT thủ tục → phải định danh nó, kể cả khi đã khớp được
#: một nhánh neo thực thể. Xem ghi chú ở bước ⑤b trong ``answer``.
DEMONSTRATIVES: tuple[str, ...] = (
    "thu tuc nay",
    "thu tuc do",
    "thu tuc tren",
    "thu tuc vua neu",
    "quy dinh nay",
    "van ban nay",
    "ho so nay",
    "truong hop nay",
)


def is_content_question(question: str) -> bool:
    """Câu hỏi có thuộc nhóm **nội dung** không (hồ sơ, trình tự, phí, thời hạn…).

    Tách khỏi :func:`classify` vì nó phải được kiểm **trước** và **kể cả khi có mã thủ
    tục**. Nếu để trong ``classify``, câu *"thủ tục này cần hồ sơ gì"* (có mã) sẽ rơi
    xuống ``SUBGRAPH`` và trả về toàn cảnh quan hệ — đúng dữ liệu nhưng sai câu hỏi.

    ## Chỉ xét MỆNH ĐỀ ĐANG ĐƯỢC HỎI

    Bản trước quét **toàn câu**, nên một từ đệm trong phần dẫn chuyện giết cả câu quan
    hệ. Đo được:

        "Tôi làm **hồ sơ** xin cấp lại Chứng chỉ hành nghề dược do bị mất.
         Cho tôi hỏi thủ tục này dựa trên văn bản pháp lý nào do Bộ Y tế ban hành?"

    ``'ho so'`` nằm ở mệnh đề **mô tả hoàn cảnh**, còn điều được hỏi là quan hệ. Bản cũ
    trả ``True`` (từ chối) — sai. Bản này chỉ xét mệnh đề có từ hỏi, nên trả ``False``.

    Nếu câu không có mệnh đề hỏi nào (kiểu *"Trình tự thực hiện thủ tục 1.115374"*) thì
    quay lại quét toàn câu — vẫn từ chối đúng như trước.
    """
    clause = [c for c in _clauses(question) if _is_interrogative(c)]
    for candidate_clause in clause or [question]:
        tokens = _tokens(candidate_clause)
        if not any(_match_phrase(tokens, x) for x in CONTENT_SIGNALS):
            continue
        # Không xét "cùng mệnh đề có tín hiệu quan hệ thì quan hệ thắng" nữa.
        #
        # Luật đó từng để cứu câu *"…dựa trên văn bản pháp lý nào do Bộ Y tế ban hành"*,
        # nhưng việc tách mệnh đề đã cứu được câu đó rồi (chữ "hồ sơ" nằm ở mệnh đề mô tả,
        # không phải mệnh đề hỏi). Giữ luật đó lại gây hại: ``RELATION_SIGNALS`` chứa cả
        # những cụm **yếu** dùng làm điều kiện phụ, ví dụ ``"thuc hien"`` của hình dạng
        # "thủ tục theo cấp". Đo được: *"Trình tự thực hiện thủ tục 1.115374"* là câu nội
        # dung rõ ràng nhưng bị coi là quan hệ, nên đi nhầm nhánh đồ thị.
        return True
    return False


# ══════════════════════════════════════════════════════════════════════════
# 4. TEMPLATE CYPHER — hằng số, tham số bind qua $param
# ══════════════════════════════════════════════════════════════════════════

#: Sinh Cypher từ **hình dạng** (``graph_shapes.SHAPES``) thay vì viết tay từng template.
#:
#: 15 template cũ chỉ là 3 hình dạng: FORWARD · REVERSE · AGGREGATE. Ghép từ hình dạng
#: thì thêm khả năng mới = thêm một dòng bảng, và **tổ hợp chưa từng có** (ví dụ "hai bước
#: + lọc ở đích") tự có mà không phải viết Cypher.
#:
#: ``__LIMIT__`` vẫn được thay bằng số nguyên đã kiểm từ plan của hệ thống; mọi mảnh ghép
#: khác đều là hằng số đã đối chiếu allowlist lúc import.
TEMPLATES: dict[str, str] = {
    intent_name: graph_shapes.template_for(intent_name)
    for intent_name in graph_shapes.SHAPES
}

#: Câu đếm tổng cho nhóm template trả **danh sách thủ tục** — để câu trả lời nói được
#: "có 37 thủ tục" thay vì chỉ hiện 20 dòng đầu rồi im.
#:
#: Chạy thành truy vấn thứ hai (~12 ms), chỉ với nhóm template này. Đổi lại, người dùng
#: biết chính xác quy mô kết quả — điều hybrid không bao giờ làm được.
COUNT_TEMPLATES: dict[str, str] = {
    intent_name: count_sql
    for intent_name in graph_shapes.SHAPES
    if (count_sql := graph_shapes.count_for(intent_name)) is not None
}

#: Cột hiển thị: ``(khoá, nhãn, tách chuỗi ", ")``.
#:
#: Phải có **đủ** mọi khoá mà hình dạng tương ứng trả về — thiếu một khoá là cột đó biến
#: mất khỏi câu trả lời (``normalize_rows`` chỉ đọc các cột khai báo ở đây). Có test kiểm
#: sự khớp này: ``test_graph_shapes.py``.
COLUMNS: dict[str, tuple[tuple[str, str, bool], ...]] = {
    "AGENCY": (
        ("vai_tro", "Vai trò", False),
        # Mỗi cạnh là một CoQuan; tên có dấu phẩy vẫn là MỘT cơ quan, không tách
        # thành nhiều cơ quan giả (ví dụ "Ủy ban Nhân dân xã, phường, thị trấn").
        ("gia_tri", "Cơ quan", False),
    ),
    "COMPONENTS_OF_PROCEDURE": (
        ("ma_thanh_phan", "Mã thành phần", False),
        ("ten_thanh_phan", "Tên thủ tục thành phần", False),
        ("ten_goi", "Tên trong quan hệ", False),
        ("source_code", "Mã nguồn của quan hệ", False),
        ("source_url", "Nguồn quan hệ", False),
        ("detail_url", "Đường dẫn chi tiết", False),
    ),
    "CLASSIFY": (
        ("loai", "Loại thông tin", False),
        ("gia_tri", "Giá trị", False),
    ),
    "LEGAL_BASIS_OF_PROCEDURE": (
        ("ma_van_ban", "Mã văn bản", False),
        ("ten", "Tên văn bản", False),
        ("co_quan", "Cơ quan ban hành", False),
    ),
    "LEGAL_BASIS_BY_AGENCY": (
        ("ma_van_ban", "Mã văn bản", False),
        ("ten", "Tên văn bản", False),
        ("co_quan", "Cơ quan ban hành", False),
    ),
    "RESULT": (("ket_qua", "Kết quả nhận được", False),),
    "AUDIENCE": (("doi_tuong", "Đối tượng thực hiện", False),),
    "SUBGRAPH": (
        ("quan_he", "Quan hệ", False),
        ("nhan", "Loại nút", False),
        ("gia_tri", "Giá trị", True),
    ),
    "PROCEDURES_BY_DOCUMENT": (
        ("ma_thu_tuc", "Mã thủ tục", False),
        ("ten", "Tên thủ tục", False),
    ),
    "PROCEDURES_BY_DECISION": (
        ("ma_thu_tuc", "Mã thủ tục", False),
        ("ten", "Tên thủ tục", False),
        ("detail_url", "Đường dẫn chi tiết", False),
    ),
    "PROCEDURES_BY_COMPONENT": (
        ("ma_thu_tuc", "Mã thủ tục cha", False),
        ("ten", "Tên thủ tục cha", False),
        ("detail_url", "Đường dẫn chi tiết", False),
    ),
    "PROCEDURE_RELATIONS": (
        ("vai_tro", "Vai trò", False),
        ("ma", "Mã thủ tục", False),
        ("ten", "Tên thủ tục", False),
        ("ten_goi", "Tên trong quan hệ", False),
        ("source_code", "Mã nguồn của quan hệ", False),
        ("source_url", "Nguồn quan hệ", False),
        ("detail_url", "Đường dẫn chi tiết", False),
    ),
    "PROCEDURES_BY_AGENCY": (
        ("ma_thu_tuc", "Mã thủ tục", False),
        ("ten", "Tên thủ tục", False),
        ("co_quan", "Cơ quan", False),
        ("vai_tro", "Vai trò", False),
        ("detail_url", "Đường dẫn", False),
    ),
    "COUNT_BY_AGENCY": (
        ("co_quan", "Cơ quan", False),
        ("so_thu_tuc", "Số thủ tục", False),
    ),
    "COUNT_AFTER_AGENCY": (
        ("co_quan", "Cơ quan", False),
        ("so_thu_tuc", "Số thủ tục", False),
    ),
    "COUNT_BY_LEVEL": (
        ("cap", "Cấp", False),
        ("so_thu_tuc", "Số thủ tục", False),
    ),
    "COUNT_BY_FIELD": (
        ("linh_vuc", "Lĩnh vực", False),
        ("so_thu_tuc", "Số thủ tục", False),
    ),
    "PROCEDURES_BY_LEVEL": (
        ("ma_thu_tuc", "Mã thủ tục", False),
        ("ten", "Tên thủ tục", False),
        ("cap", "Cấp", True),
        ("detail_url", "Đường dẫn", False),
    ),
    "PROCEDURES_BY_FIELD": (
        ("ma_thu_tuc", "Mã thủ tục", False),
        ("ten", "Tên thủ tục", False),
        ("linh_vuc", "Lĩnh vực", False),
        ("detail_url", "Đường dẫn", False),
    ),
    "PROCEDURES_BY_GROUP": (
        ("ma_thu_tuc", "Mã thủ tục", False),
        ("ten", "Tên thủ tục", False),
        ("nhom", "Nhóm lĩnh vực", False),
        ("detail_url", "Đường dẫn", False),
    ),
    "TOP_DOCUMENTS": (
        ("ma_van_ban", "Mã văn bản", False),
        ("ten", "Tên văn bản", False),
        ("so_thu_tuc", "Số thủ tục", False),
    ),
    "STATS_BY_FIELD": (
        ("linh_vuc", "Lĩnh vực", False),
        ("so_thu_tuc", "Số thủ tục", False),
    ),
    "STATS_BY_AGENCY": (
        ("co_quan", "Cơ quan", False),
        ("so_thu_tuc", "Số thủ tục", False),
    ),
    "SHARED_LEGAL_BASIS": (
        ("ma_thu_tuc", "Mã thủ tục", False),
        ("ten", "Tên thủ tục", False),
        ("so_van_ban_chung", "Số văn bản chung", False),
    ),
}

#: Nhãn thân thiện cho loại quan hệ — dùng khi hiển thị ``vai_tro``/``loai``/``quan_he``.
RELATION_LABELS: dict[str, str] = {
    "BAN_HANH_BOI": "Cơ quan ban hành",
    "CO_THAM_QUYEN": "Cơ quan có thẩm quyền",
    "PHOI_HOP": "Cơ quan phối hợp",
    "DUOC_UY_QUYEN": "Cơ quan được ủy quyền",
    "CAN_CU_PHAP_LY": "Căn cứ pháp lý",
    "CAP_THUC_HIEN": "Cấp thực hiện",
    "LINH_VUC": "Lĩnh vực",
    "DOMAIN_GROUP": "Nhóm lĩnh vực",
    "TRANG_THAI": "Trạng thái",
    "DOI_TUONG_THUC_HIEN": "Đối tượng thực hiện",
    "KET_QUA_XU_LY": "Kết quả xử lý",
    "THU_TUC_LIEN_QUAN": "Thủ tục liên quan",
    "THANH_PHAN_CUA": "Thành phần của",
    "CO_QUYET_DINH": "Quyết định ban hành",
}

#: Cạnh mà **đích là danh sách** nối bằng ``", "`` — chỉ những cạnh này mới được tách
#: chuỗi khi hiển thị.
#:
#: Đo trên dữ liệu thật: **21/33** cạnh ``CO_THAM_QUYEN`` trỏ tới tên dài >200 ký tự
#: (25 chi nhánh văn phòng đăng ký đất đai). ``CAP_THUC_HIEN`` lưu ``'Cấp tỉnh, Cấp xã'``.
#: Ngược lại ``CAN_CU_PHAP_LY`` trỏ tới **tên văn bản** — tên văn bản cũng có dấu phẩy
#: (``"Luật số 43/2024/QH15, Luật số 47/2024/QH15"``) nên **không** được tách.
LIST_RELATIONSHIPS = frozenset(
    {
        "BAN_HANH_BOI",
        "CO_THAM_QUYEN",
        "PHOI_HOP",
        "DUOC_UY_QUYEN",
        "CAP_THUC_HIEN",
    }
)

#: Nhãn thân thiện cho loại nút — chỉ dùng khi hiển thị.
NODE_LABELS: dict[str, str] = {
    "ThuTuc": "Thủ tục",
    "CoQuan": "Cơ quan",
    "VanBanPhapLy": "Văn bản pháp lý",
    "LinhVuc": "Lĩnh vực",
    "DomainGroup": "Nhóm lĩnh vực",
    "CapHanhChinh": "Cấp hành chính",
    "TrangThai": "Trạng thái",
    "DoiTuong": "Đối tượng",
    "KetQua": "Kết quả",
    "QuyetDinh": "Quyết định",
}

#: Cạnh được phép dùng. ``THU_TUC_LIEN_QUAN`` **không** có trong allowlist vì bộ test
#: có 0 cạnh (Neo4j báo "relationship type does not exist"). Thêm lại khi nạp bộ đầy đủ.
ALLOWED_RELATIONSHIPS = frozenset(RELATION_LABELS) - {"THU_TUC_LIEN_QUAN"}


# ══════════════════════════════════════════════════════════════════════════
# 5. PLAN + EVIDENCE
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True, slots=True)
class GraphQueryPlan:
    """Kế hoạch truy vấn — **đã kiểm** trước khi chạy."""

    intent: str
    template: str
    params: dict[str, Any]
    limit: int
    title: str
    empty: str

    @property
    def cypher(self) -> str:
        return TEMPLATES[self.template].replace("__LIMIT__", str(self.limit))

    @property
    def count_cypher(self) -> str | None:
        """Câu đếm tổng, nếu template có. ``None`` = không cần đếm."""
        return COUNT_TEMPLATES.get(self.template)

    @property
    def columns(self) -> tuple[tuple[str, str, bool], ...]:
        return COLUMNS[self.template]


@dataclass(slots=True)
class GraphPart:
    """Một **phần** của câu trả lời, ứng với một hình dạng, khi câu hỏi có nhiều ý."""

    intent: str
    title: str
    rows: list[dict[str, str]] = field(default_factory=list)
    columns: tuple[tuple[str, str, bool], ...] = ()
    total: int = 0
    truncated: bool = False
    empty: str = ""
    procedure_code: str = ""
    detail_url: str = ""
    document_code: str = ""


@dataclass(slots=True)
class GraphEvidence:
    """Bằng chứng đồ thị trả về cho tầng trên."""

    intent: str
    title: str
    subject: str = ""
    #: Neo4j không trả cột URL cho mọi template; giữ nguồn ở cấp evidence
    #: để tầng citation không tạo citation rỗng.
    procedure_code: str = ""
    detail_url: str = ""
    document_code: str = ""
    rows: list[dict[str, str]] = field(default_factory=list)
    #: **Nhiều phần** khi câu hỏi có nhiều ý. Rỗng = câu một ý (dùng ``rows``/``template``).
    parts: list[GraphPart] = field(default_factory=list)
    #: **Tổng số kết quả thật** (khi template có câu đếm), không phải số dòng hiển thị.
    total: int = 0
    truncated: bool = False
    template: str = ""
    latency_ms: int = 0
    #: Giải thích thêm: văn bản không tìm thấy, không phải câu hỏi graph, lỗi Neo4j…
    note: str = ""
    #: ``True`` = hỏng vì **hạ tầng** (Neo4j), không phải "không có dữ liệu".
    failed: bool = False
    #: Cột hiển thị của template — mang theo để :func:`render` in **nhãn tiếng Việt**
    #: thay vì tên khoá thô.
    columns: tuple[tuple[str, str, bool], ...] = ()
    #: Câu trả lời khi truy vấn chạy được nhưng không có dòng nào (lấy từ spec).
    empty: str = ""
    #: ``True`` = **chưa trả lời được vì mơ hồ**, đang hỏi lại. Khác ``refused``: đây
    #: không phải từ chối, mà là mời người dùng chọn.
    clarify: bool = False
    #: Câu hỏi lại, ví dụ *"Bạn muốn hỏi thủ tục nào?"*.
    clarify_question: str = ""
    #: Lựa chọn để người dùng chọn: ``[{"value": ..., "label": ..., "hint": ...}]``.
    options: list[dict[str, str]] = field(default_factory=list)

    @property
    def found(self) -> bool:
        return bool(self.rows) or bool(self.options) or any(p.rows for p in self.parts)


def build_plan(
    spec: IntentSpec,
    *,
    code: str | None,
    doc_key: str | None,
    limit: int,
    entity: EntityMatch | None = None,
    component_code: str | None = None,
) -> GraphQueryPlan | None:
    """Gắn tham số vào template. Trả ``None`` nếu thiếu tham số bắt buộc.

    Đây là bước **kiểm plan**: template phải nằm trong bảng, tham số phải đủ, ``limit``
    phải trong khoảng cho phép. Không có đường nào để một chuỗi lạ trở thành Cypher.
    """
    if spec.template not in TEMPLATES:
        logger.error("Template không tồn tại trong allowlist: %r", spec.template)
        return None

    safe_limit = max(1, min(int(limit), MAX_LIMIT))
    params: dict[str, Any] = {"run_id": settings.neo4j_run_id}

    if "code" in spec.needs:
        if not code:
            return None
        params["code"] = code
    if "document" in spec.needs:
        if not doc_key:
            return None
        params["doc_key"] = doc_key
    if "component_code" in spec.needs:
        if not component_code:
            return None
        params["component_code"] = component_code

    # Tham số lấy từ thực thể đóng đã khớp trong RAM.
    entity_params = {
        "agency": "agency",
        "level": "cap",
        "field": "linh_vuc",
        "group": "domain_group",
    }
    for need, param_name in entity_params.items():
        if need in spec.needs:
            if entity is None:
                return None
            params[param_name] = entity.value

    return GraphQueryPlan(
        intent=spec.intent,
        template=spec.template,
        params=params,
        limit=safe_limit,
        title=spec.title,
        empty=spec.empty,
    )


# ══════════════════════════════════════════════════════════════════════════
# 6. CHUẨN HOÁ ĐẦU RA — cột tách chuỗi, slug → nhãn, tên dài → rút gọn
# ══════════════════════════════════════════════════════════════════════════

#: Tên văn bản pháp lý rất dài (300–600 ký tự). Hiển thị nguyên văn thì không đọc được;
#: cắt chỉ để **hiển thị**, số hiệu vẫn nguyên vẹn để tra cứu.
MAX_DOCUMENT_NAME_LENGTH = 130


def _shorten(text: str, limit: int = MAX_DOCUMENT_NAME_LENGTH) -> str:
    compact = " ".join(str(text).split())
    if len(compact) <= limit:
        return compact
    truncated = compact[:limit]
    position = truncated.rfind(" ")
    if position > limit // 2:
        truncated = truncated[:position]
    return truncated.rstrip(",;:.") + "…"


def _relation_label(value: str) -> str:
    if value in RELATION_LABELS:
        return RELATION_LABELS[value]
    if value in NODE_LABELS:
        return NODE_LABELS[value]
    return value.replace("_", " ").capitalize()


def _is_slug(value: str) -> bool:
    """Có phải slug ``DomainGroup`` kiểu ``'11. TU_PHAP_BO_TRO'`` không."""
    return bool(value) and value[0].isdigit() and ". " in value


def _slug_label(value: str, vocabulary: Vocabulary | None) -> str:
    """Slug → nhãn thân thiện. Không có trong từ điển thì làm sạch tại chỗ."""
    if vocabulary is not None:
        for slug, label in vocabulary.domain_group:
            if slug == value:
                return label
    return _domain_label(value)


def _value_label(
    template: str, column: str, value: Any, vocabulary: Vocabulary | None
) -> str:
    """Đổi giá trị thô sang dạng đọc được, tuỳ cột và template.

    Nhận ``Any`` vì Cypher có thể trả **danh sách** — ``collect(DISTINCT type(e))`` ở
    template ``PROCEDURES_BY_AGENCY``. Nếu ép ``str()`` trước thì ra
    ``"['BAN_HANH_BOI']"`` và nhãn thành rác.
    """
    if isinstance(value, (list, tuple)):
        labels = [_relation_label(str(x)) for x in value if str(x)]
        return ", ".join(labels)

    text = "" if value is None else str(value)

    if column in {"vai_tro", "loai", "quan_he", "nhan"}:
        return _relation_label(text)

    # ``DomainGroup`` lưu slug ở mọi template (không chỉ CLASSIFY) — in slug thô ra là
    # không đọc được.
    if _is_slug(text):
        return _slug_label(text, vocabulary)

    if column in {"ten", "gia_tri"}:
        return _shorten(text)
    return text


def normalize_rows(
    plan: GraphQueryPlan,
    raw: list[dict[str, Any]],
    tu_dien: Vocabulary | None,
) -> tuple[list[dict[str, str]], str]:
    """Chuẩn hoá kết quả raw_values. Trả ``(rows, subject)``.

    Cột có cờ ``split`` được tách theo ``", "`` và **nhân bản phần còn lại của dòng** —
    nhờ vậy ``CoQuan`` bị nhồi 25 chi nhánh thành 25 dòng đọc được, và
    ``'Cấp tỉnh, Cấp xã'`` thành hai dòng.

    ## Chỉ tách khi QUAN HỆ đó thật sự chứa danh sách

    Không thể tách partọi cột ``value``: tên văn bản pháp lý **cũng có dấu phẩy**
    (``"Luật số 43/2024/QH15, Luật số 47/2024/QH15"``) nên tách partù sẽ chẻ đôi tên văn
    bản — sai nội dung. Vì vậy việc tách do :data:`LIST_RELATIONSHIPS` quyết định: chỉ
    những cạnh trỏ tới **danh sách cơ quan / cấp** partới tách.
    """
    subject = ""
    normalized_rows: list[dict[str, str]] = []

    for raw_row in raw:
        raw_values = {k: v for k, v in raw_row.items()}
        if not subject:
            subject = _shorten(str(raw_values.get("_subject") or ""), 150)

        # Quan hệ của dòng này (cột đầu tiên mang partã quan hệ: vai_tro / loai / quan_he).
        # ``vai_tro`` có thể là **danh sách** (``collect(DISTINCT type(e))``) nên phải
        # chuẩn hoá trước khi so với allowlist.
        raw_relation = next(
            (raw_values[k] for k in ("vai_tro", "loai", "quan_he") if raw_values.get(k)),
            "",
        )
        if isinstance(raw_relation, (list, tuple)):
            should_split = any(str(x) in LIST_RELATIONSHIPS for x in raw_relation)
        else:
            should_split = str(raw_relation) in LIST_RELATIONSHIPS

        fragment_rows: list[dict[str, str]] = [{}]
        for key, _label, split in plan.columns:
            value = raw_values.get(key)
            if value is None:
                continue
            value = _value_label(plan.template, key, value, tu_dien)
            if split and should_split:
                parts = [p.strip() for p in str(value).split(", ") if p.strip()]
                if not parts:
                    continue
                next_rows: list[dict[str, str]] = []
                for fragment in fragment_rows:
                    for part in parts:
                        copy_row = dict(fragment)
                        copy_row[key] = part
                        next_rows.append(copy_row)
                fragment_rows = next_rows
            else:
                for fragment in fragment_rows:
                    fragment[key] = value

        # Giữ URL nguồn ngoài bảng cột hiển thị: cột này không dành cho câu trả lời
        # nhưng cần cho citation của từng dòng trong template danh sách.
        if raw_values.get("detail_url"):
            for fragment in fragment_rows:
                fragment.setdefault("detail_url", str(raw_values["detail_url"]))

        normalized_rows.extend(fragment_rows)

    # Chỉ giữ cột đã khai báo, để thứ tự hiển thị ổn định.
    key = [c[0] for c in plan.columns]
    if any("detail_url" in row for row in normalized_rows):
        key.append("detail_url")
    return [{k: row[k] for k in key if k in row} for row in normalized_rows], subject


# ══════════════════════════════════════════════════════════════════════════
# 7. THỰC THI
# ══════════════════════════════════════════════════════════════════════════


def _run_cypher(plan: GraphQueryPlan) -> list[dict[str, Any]]:
    """Chạy template trong thread, **chỉ đọc**, có timeout.

    Dùng ``driver.execute_query`` thay vì tự mở ``session``: API này tái dùng kết nối
    trong pool và gộp phần xin/trả kết nối, nên nhanh hơn hẳn so với mở session mới
    cho mỗi truy vấn (đo được: 8–15 ms so với 120–220 ms).
    """
    from neo4j import RoutingControl

    result = driver.execute_query(
        plan.cypher,
        plan.params,
        database_=settings.neo4j_database,
        routing_=RoutingControl.READ,
        timeout=settings.neo4j_timeout,
    )
    return [dict(r) for r in result.records]


def _procedure_detail_url(code: str) -> str:
    """URL của thủ tục trong Neo4j, dùng làm nguồn dự phòng cho template không trả URL."""
    if not code:
        return ""
    try:
        from neo4j import RoutingControl

        result = driver.execute_query(
            "MATCH (p:ThuTuc {run_id: $run_id, key: $code}) "
            "RETURN p.detail_url AS url LIMIT 1",
            {"run_id": settings.neo4j_run_id, "code": code},
            database_=settings.neo4j_database,
            routing_=RoutingControl.READ,
            timeout=settings.neo4j_timeout,
        )
        if not result.records:
            return ""
        return str(result.records[0]["url"] or "")
    except Exception:  # noqa: BLE001 — citation không được làm hỏng câu trả lời
        logger.warning("Không lấy được detail_url cho thủ tục %s", code, exc_info=True)
        return ""


def _run_count(plan: GraphQueryPlan) -> int:
    """Chạy câu đếm tổng của template. Trả 0 nếu không có câu đếm.

    Tách khỏi :func:`_run_cypher` vì chỉ nhóm template trả *danh sách thủ tục* mới cần
    đếm — đổi lại người dùng biết chính xác "có 37 thủ tục" thay vì chỉ thấy 20 dòng đầu.
    """
    statement = plan.count_cypher
    if statement is None:
        return 0
    from neo4j import RoutingControl

    result = driver.execute_query(
        statement,
        plan.params,
        database_=settings.neo4j_database,
        routing_=RoutingControl.READ,
        timeout=settings.neo4j_timeout,
    )
    if not result.records:
        return 0
    return int(result.records[0]["n"] or 0)


async def _answer(
    question: str,
    *,
    codes: list[str] | None = None,
    document_key: str | None = None,
    document_kind: str | None = None,
    limit: int = DEFAULT_LIMIT,
    get_vector: Callable[[], Awaitable[list[float]]] | None = None,
    requested_facets: list[str] | None = None,
    entity: EntityMatch | None = None,
    intent: str | None = None,
    component_code: str | None = None,
) -> GraphEvidence:
    """Trả lời một câu hỏi graph. **Không bao giờ ném lỗi** — hỏng thì trả ``note``."""
    started_at = time.perf_counter()
    procedure_code: str | None = None
    doc_key: str = ""

    is_count = str(intent or "").startswith("COUNT_")

    def finish(ev: GraphEvidence) -> GraphEvidence:
        # Câu đếm theo cơ quan/cấp/lĩnh vực là câu hỏi độc lập: không gắn
        # procedure_code của lượt trước vào evidence, tránh câu trả lời mở
        # đầu bằng một thủ tục không còn liên quan.
        code = "" if is_count else str(ev.procedure_code or procedure_code or "")
        if code and not ev.procedure_code:
            ev.procedure_code = code
        if code and not ev.detail_url:
            ev.detail_url = _procedure_detail_url(code)
        if doc_key and not ev.document_code:
            ev.document_code = doc_key
        ev.latency_ms = int((time.perf_counter() - started_at) * 1000)
        return ev

    # ① mã thủ tục — dùng lại bộ định danh đã có (nhận cả mã thiếu dấu chấm)
    if codes is None:
        try:
            lookup = await fact_lookup.resolve_codes(question)
            codes = list(lookup.matched)
            if lookup.not_found:
                return finish(
                    GraphEvidence(
                        intent="NONE",
                        title="Không tìm thấy thủ tục",
                        note=("Không có thủ tục nào mang mã " + ", ".join(lookup.not_found) + "."),
                    )
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Định danh mã lỗi trong graph: %s", exc)
            codes = []

    procedure_code = codes[0] if codes else None

    # ② văn bản pháp lý — khớp trong RAM
    try:
        vocab = await vocabulary()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Không nạp được từ điển đồ thị: %s", exc)
        return finish(
            GraphEvidence(
                intent="NONE",
                title="Đồ thị không sẵn sàng",
                note=f"Không kết nối được Neo4j: {str(exc)[:160]}",
                failed=True,
            )
        )

    decision = _match_decisions(question, vocab)
    if document_key and document_kind == "decision":
        decision = DocumentResolution(
            unique=DocumentMatch(document_key, document_key, "number", "decision")
        )

    document_resolution = DocumentResolution()
    doc_kind = ""
    doc_key = document_key
    if decision.unique is not None:
        doc_key = decision.unique.key
        doc_kind = "decision"
    else:
        document_resolution = _match_documents(question, vocab)
        doc_kind = "legal_document" if document_resolution.unique else ""

    # ③ cấp hành chính người dùng nêu nhưng dữ liệu **không có** cấp đó.
    #
    # Đo được: "Cấp huyện có những thủ tục nào?" — dữ liệu chỉ có Cấp bộ / Cấp tỉnh / Cấp xã.
    # Trước khi thêm chốt này, câu đó rơi xuống bộ định danh tên, gặp 4 thủ tục điểm sát nhau
    # (0,6075 → 0,6044) nên bị coi là "mơ hồ" và người dùng bị mời chọn 3 thủ tục đất đai —
    # hoàn toàn không liên quan tới "cấp huyện". Đúng phải là: "chưa ghi nhận cấp này".
    missing_level = unknown_level(question, vocab)
    if missing_level:
        return finish(
            GraphEvidence(
                intent="NOT_GRAPH",
                title="Cấp hành chính chưa có dữ liệu",
                note=(
                    f"Dữ liệu chưa ghi nhận thủ tục nào ở **{missing_level}**. "
                    f"Hiện chỉ có: {', '.join(vocab.cap)}."
                ),
            )
        )

    # Không tìm thấy quyết định chỉ khi caller đã xác định subject là quyết định.
    # Không được chặn câu hỏi về văn bản pháp lý cùng hình dạng số hiệu.
    if decision.missing and not decision.unique and document_kind == "decision":
        return finish(
            GraphEvidence(
                intent="NONE",
                title="Không tìm thấy quyết định",
                note=(
                    "Không có quyết định nào khớp "
                    + ", ".join(repr(m) for m in decision.missing[:3])
                    + f" trong {len(vocab.decisions)} quyết định của đồ thị."
                ),
            )
        )

    if (
        document_resolution.missing
        and not document_resolution.unique
        and not document_resolution.candidates
    ):
        return finish(
            GraphEvidence(
                intent="NONE",
                title="Không tìm thấy văn bản pháp lý",
                note=(
                    "Không có văn bản nào khớp "
                    + ", ".join(repr(m) for m in document_resolution.missing[:3])
                    + f" trong {len(vocab.documents)} văn bản của đồ thị."
                ),
            )
        )

    # Nhiều văn bản cùng khớp → HỎI LẠI để người dùng chọn, không đoán.
    if document_resolution.ambiguous:
        return finish(
            GraphEvidence(
                intent="CLARIFY",
                title="Có nhiều văn bản cùng khớp",
                clarify=True,
                clarify_question=(
                    f"Tìm thấy {len(document_resolution.candidates)} văn bản khớp với câu hỏi. "
                    "Bạn muốn hỏi văn bản nào? (nêu số hiệu, ví dụ 102/2024/NĐ-CP, "
                    "để tra chính xác)"
                ),
                options=[
                    {
                        "value": m.key,
                        "label": _shorten(m.name, 110),
                        "hint": m.key,
                    }
                    for m in document_resolution.candidates
                ],
                total=len(document_resolution.candidates),
            )
        )

    if not doc_key and document_resolution.unique:
        doc_key = document_resolution.unique.key

    # ③ KHỚP THỰC THỂ ĐÓNG trong RAM — 0 token, ~0,01 ms.
    # Đây là đường trả lời **không cần mã thủ tục**: lĩnh vực, cấp, nhóm, cơ quan đều
    # là từ điển đóng nằm sẵn trong bộ nhớ.
    if entity is not None:
        # Planner đã grounding constraint thành thực thể; dùng nó thay vì đoán lại từ câu chữ.
        matched_entity, ambiguous_entities = entity, []
    else:
        matched_entity, ambiguous_entities = _match_entities(question, vocab)
    if ambiguous_entities:
        # Mơ hồ → HỎI LẠI, không đoán. Với Graph, đoán sai thủ tục/cơ quan sẽ trả về
        # một bộ quan hệ đầy đủ và trông rất chắc chắn — nguy hiểm hơn nhiều so với hỏi.
        return finish(
            GraphEvidence(
                intent="CLARIFY",
                title="Cần làm rõ đối tượng",
                clarify=True,
                clarify_question=(
                    f"Có {len(ambiguous_entities)} giá trị cùng khớp trong câu hỏi. "
                    "Bạn muốn hỏi giá trị nào?"
                ),
                options=[
                    {"value": m.value, "label": m.label, "hint": m.kind} for m in ambiguous_entities
                ],
                total=len(ambiguous_entities),
            )
        )

    semantic_specs = _specs_for_facets(
        requested_facets or [], code=procedure_code, entity=matched_entity, document_kind=doc_kind
    )

    # ④ Ranh giới: câu hỏi NỘI DUNG thì nhánh này từ chối, **kể cả khi có mã thủ tục**.
    # Đồ thị chỉ có quan hệ (ai ban hành, căn cứ văn bản nào, cùng văn bản với ai) —
    # không có hồ sơ, trình tự, phí, thời hạn.
    if is_content_question(question) and not semantic_specs:
        return finish(
            GraphEvidence(
                intent="NOT_GRAPH",
                title="Câu hỏi về nội dung",
                note=(
                    "Câu hỏi thuộc nhóm **nội dung** (hồ sơ, trình tự, phí, thời hạn…). "
                    "Đồ thị tri thức chỉ chứa **quan hệ**, nên nhánh này bỏ qua và tầng "
                    "trên sẽ dùng tìm kiếm nội dung (hybrid)."
                ),
            )
        )

    # ⑤ intent
    if intent:
        # Executor đã chọn intent từ capability matrix; chỉ nhận intent trong allowlist,
        # **không** quay lại classify theo từ khoá.
        spec = (
            _decision_intent()
            if intent == "PROCEDURES_BY_DECISION"
            else next((item for item in INTENTS if item.intent == intent), None)
        )
        if spec is None:
            return finish(
                GraphEvidence(
                    intent="UNSUPPORTED",
                    title="Intent không có trong allowlist",
                    note=f"Planner yêu cầu intent {intent!r} nhưng Graph không khai báo.",
                )
            )
        semantic_specs = [spec]
    else:
        spec = (
            semantic_specs[0]
            if semantic_specs
            else classify(
                question,
                has_code=bool(procedure_code),
                has_document=bool(doc_key),
                entity=matched_entity,
            )
        )

    # ⑤b định danh thủ tục theo **tên** khi cần.
    #
    # Hai trường hợp:
    #  ① chưa phân loại được gì;
    #  ② đã phân loại được nhưng theo nhánh **neo thực thể**, trong khi câu hỏi nói về
    #     MỘT thủ tục cụ thể ("thủ tục NÀY"). Đo được: *"… thủ tục này dựa trên văn bản
    #     pháp lý nào do Bộ Y tế ban hành"* bị ``PROCEDURES_BY_AGENCY`` cướp (nó chỉ cần
    #     thực thể cơ quan), nên câu hỏi về **một** thủ tục lại thành câu liệt kê mọi
    #     thủ tục của Bộ Y tế. Định danh được mã rồi phân loại lại thì nhánh cần mã
    #     (đứng trước trong ``INTENTS``) mới thắng.
    #
    # Chỉ tới đây mới nhúng: câu có mã hoặc neo vào thực thể đóng đã trả lời được mà
    # không cần vector, nên đường nhanh (~12 ms) không bị kéo xuống ~370 ms.
    # Dùng hàm nhận biết đại từ đã phân biệt ``do``/``đó``. Dùng trực tiếp
    # DEMONSTRATIVES ở đây từng làm câu "các thủ tục do Bộ ... ban hành" bị
    # hiểu là "thủ tục đó" và kéo sang nhánh định danh thủ tục.
    points_to_single_procedure = demonstrative_position(question) >= 0
    if not procedure_code and (spec is None or points_to_single_procedure):
        resolution = await resolver.resolve_procedure(question, codes=None, get_vector=get_vector)
        if resolution.ambiguous and resolution.alternatives:
            return finish(
                GraphEvidence(
                    intent="CLARIFY",
                    title="Cần làm rõ thủ tục",
                    clarify=True,
                    clarify_question=(
                        f"Câu hỏi chưa xác định được **một** thủ tục duy nhất "
                        f"({resolution.note}). Bạn muốn hỏi thủ tục nào?"
                    ),
                    options=[
                        {
                            "value": suggested_code,
                            "label": suggested_name or suggested_code,
                            "hint": f"mã {suggested_code}",
                        }
                        for suggested_code, suggested_name, _score in resolution.alternatives
                    ],
                    total=len(resolution.alternatives),
                    note="Nếu không có trong danh sách, hãy nêu thẳng mã thủ tục.",
                )
            )
        if resolution.code:
            procedure_code = resolution.code
            semantic_specs = _specs_for_facets(
                requested_facets or [],
                code=procedure_code,
                entity=matched_entity,
                document_kind=doc_kind,
            )
            spec = semantic_specs[0] if semantic_specs else classify(
                question, has_code=True, has_document=bool(doc_key), entity=matched_entity
            )

    if spec is None:
        if not procedure_code:
            # Hai lý do **khác nhau** phải báo khác nhau:
            #  ① khớp loại câu hỏi quan hệ nhưng thiếu mã/số hiệu để bắt đầu duyệt;
            #  ② không khớp loại quan hệ nào.
            # Gộp làm một (như trước) khiến người dùng tưởng graph không hỗ trợ câu hỏi
            # về cơ quan, trong khi thực ra graph hỗ trợ tốt — chỉ thiếu định danh.
            missing_spec = missing_identity_intent(
                question,
                has_code=bool(procedure_code),
                has_document=bool(doc_key),
            )
            if missing_spec is not None:
                required_identity = (
                    "số hiệu văn bản pháp lý"
                    if "document" in missing_spec.needs
                    else "mã thủ tục"
                )
                return finish(
                    GraphEvidence(
                        intent="NEED_IDENTITY",
                        title=f"Thiếu {required_identity} để tra quan hệ",
                        note=(
                            f"Câu hỏi khớp loại quan hệ **{missing_spec.title}**, nhưng đồ thị "
                            f"cần **{required_identity}** làm điểm xuất phát để duyệt cạnh — "
                            "câu này chưa nêu. Hãy nêu mã thủ tục (ví dụ 1.004873) hoặc số hiệu "
                            "văn bản (ví dụ 102/2024/NĐ-CP). "
                            "Tra theo tên thủ tục sẽ làm ở Giai đoạn 13 (router), vì trên "
                            "bộ 1.909 thủ tục có nhiều tên rất gần nhau."
                        ),
                    )
                )
            return finish(
                GraphEvidence(
                    intent="NOT_GRAPH",
                    title="Không phải câu hỏi quan hệ",
                    note=(
                        "Câu hỏi không khớp loại câu hỏi quan hệ nào mà đồ thị hỗ trợ "
                        "(cơ quan, phân loại, văn bản căn cứ, cùng văn bản, đối tượng, "
                        "kết quả). Nhánh này bỏ qua để tầng trên dùng tìm kiếm nội dung."
                    ),
                )
            )
        spec = INTENTS[-1]  # SUBGRAPH — van an toàn khi có mã nhưng intent lạ

    # ⑤c NHIỀU Ý trong một câu: chạy **mọi** hình dạng khớp, không chỉ cái đầu.
    #
    # Đo được: câu *"… do Bộ nào ban hành, cấp nào giải quyết, ai ký và nhận được kết
    # quả gì?"* có 3 ý trả lời được từ đồ thị (AGENCY · CLASSIFY · RESULT) nhưng bản chỉ
    # chạy intent đầu tiên trả về đúng 1 dòng "Bộ Y tế" — thiếu 2/3.
    #
    # Chi phí: thêm 2 truy vấn Cypher ≈ 20–40 ms, **0 token**. Không cần LLM tách ý.
    #
    # Chỉ ghép khi câu có **≥ 2 mệnh đề hỏi**. Câu một ý mà khớp nhiều intent (từ khoá
    # chồng nhau: "cùng căn cứ" khớp cả ``SHARED_LEGAL_BASIS`` lẫn
    # ``LEGAL_BASIS_OF_PROCEDURE``) thì vẫn phải trả **một** ý — nếu không, người dùng
    # nhận thêm một mục họ không hỏi.
    specs = semantic_specs or (
        classify_all(
            question,
            has_code=bool(procedure_code),
            has_document=bool(doc_key),
            entity=matched_entity,
        )
        if count_asks(question) >= 2
        else []
    )
    if len(specs) > 1:
        graph_parts: list[GraphPart] = []
        subject = ""
        for part_spec in specs:
            part_plan = build_plan(
                part_spec,
                code=procedure_code,
                doc_key=doc_key,
                limit=limit,
                entity=matched_entity,
                component_code=component_code,
            )
            if part_plan is None:
                continue
            try:
                part_raw = await asyncio.to_thread(_run_cypher, part_plan)
            except Exception as exc:  # noqa: BLE001 — một ý hỏng không làm hỏng cả câu
                logger.warning("Một phần truy vấn lỗi (%s): %s", part_plan.intent, exc)
                continue
            part_total = 0
            if part_plan.count_cypher is not None:
                try:
                    part_total = await asyncio.to_thread(_run_count, part_plan)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Đếm tổng một phần lỗi: %s", exc)
            part_rows, part_subject = normalize_rows(part_plan, part_raw, vocab)
            if not subject and part_subject:
                subject = part_subject
            graph_parts.append(
                GraphPart(
                    intent=part_plan.intent,
                    title=part_plan.title,
                    rows=part_rows,
                    columns=part_plan.columns,
                    total=part_total or len(part_rows),
                    truncated=bool(part_total and part_total > len(part_rows))
                    or (not part_total and len(part_raw) >= part_plan.limit),
                    empty=part_plan.empty,
                )
            )
        if len(graph_parts) > 1:
            if subject and procedure_code and procedure_code not in subject:
                subject = f"{subject} (mã {procedure_code})"
            return finish(
                GraphEvidence(
                    intent="MULTI",
                    title="Nhiều thông tin cho cùng một thủ tục",
                    subject=_shorten(subject, 200),
                    parts=graph_parts,
                )
            )

    plan = build_plan(
        spec,
        code=procedure_code,
        doc_key=doc_key,
        limit=limit,
        entity=matched_entity,
        component_code=component_code,
    )
    if plan is None:
        return finish(
            GraphEvidence(
                intent=spec.intent,
                title=spec.title,
                note="Không dựng được kế hoạch truy vấn: thiếu tham số bắt buộc.",
            )
        )

    # ⑥ chạy — template + câu đếm tổng (nếu có)
    try:
        raw = await asyncio.to_thread(_run_cypher, plan)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Truy vấn đồ thị lỗi (%s): %s", plan.intent, exc)
        return finish(
            GraphEvidence(
                intent=plan.intent,
                title=plan.title,
                template=plan.template,
                note=f"Neo4j lỗi: {str(exc)[:160]}",
                failed=True,
            )
        )

    # Lọc rỗng → chạy bản **không lọc** (khai báo ở ``Shape.fallback``) kèm ghi chú.
    # Trả rỗng là đúng nhưng vô ích: người dùng cần thấy toàn bộ để tự kết luận.
    filter_note = ""
    fallback_template = graph_shapes.SHAPES[plan.template].fallback
    if not raw and fallback_template:
        fallback_spec = next((s for s in INTENTS if s.template == fallback_template), None)
        if fallback_spec is not None:
            fallback_plan = build_plan(
                fallback_spec,
                code=procedure_code,
                doc_key=doc_key,
                limit=limit,
                entity=matched_entity,
                component_code=component_code,
            )
            if fallback_plan is not None:
                try:
                    raw = await asyncio.to_thread(_run_cypher, fallback_plan)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Truy vấn dự phòng lỗi: %s", exc)
                else:
                    if matched_entity is not None:
                        filter_note = (
                            f"Không có mục nào khớp **{matched_entity.label}**. "
                            "Dưới đây là toàn bộ kết quả của thủ tục này:"
                        )
                    plan = fallback_plan

    total_count = 0
    if plan.count_cypher is not None:
        try:
            total_count = await asyncio.to_thread(_run_count, plan)
        except Exception as exc:  # noqa: BLE001 — đếm hỏng không được làm hỏng kết quả
            logger.warning("Đếm tổng lỗi (%s): %s", plan.intent, exc)

    rows, subject = normalize_rows(plan, raw, vocab)

    # ⑤ chủ thể hiển thị: tên thủ tục nếu có, không thì số hiệu văn bản
    if not subject and doc_key:
        subject = document_resolution.unique.name if document_resolution.unique else doc_key
    if not subject and procedure_code and not is_count:
        # Template quan hệ chỉ trả các thủ tục liên quan; neo cần tên của
        # thủ tục gốc để câu trả lời không nhầm mã gốc là "không có dữ liệu".
        try:
            subject = (await resolver.procedure_names()).get(procedure_code, "")
        except Exception as exc:  # noqa: BLE001
            logger.debug("Không lấy được tên thủ tục %s: %s", procedure_code, exc)
    if (
        subject
        and procedure_code
        and procedure_code not in subject
        and plan.template
        in {
            "AGENCY",
            "CLASSIFY",
            "LEGAL_BASIS_OF_PROCEDURE",
            "SHARED_LEGAL_BASIS",
            "SUBGRAPH",
        }
    ):
        subject = f"{subject} (mã {procedure_code})"

    truncated = bool(total_count and total_count > len(rows)) or (
        not total_count and len(raw) >= plan.limit
    )
    return finish(
        GraphEvidence(
            intent=plan.intent,
            title=plan.title,
            subject=_shorten(subject, 200),
            rows=rows,
            # ``total_count`` là **số kết quả thật** (từ câu đếm); nếu template không có câu
            # đếm thì lấy số dòng hiện có.
            total=total_count or len(rows),
            truncated=truncated,
            template=plan.template,
            columns=plan.columns,
            empty=plan.empty,
            # Ghi chú khi đã lọc rỗng và phải hiện bản không lọc.
            note=filter_note,
        )
    )


#: Cột mang **loại** của dòng evidence: ``vai_tro`` (AGENCY), ``loai`` (CLASSIFY), ``quan_he``.
TYPE_COLUMNS = ("vai_tro", "loai", "quan_he")


def _filter_rows(rows: list[dict[str, str]], wanted: set[str]) -> list[dict[str, str]]:
    if not rows:
        return rows
    if not any(set(row) & set(TYPE_COLUMNS) for row in rows):
        # Template không có cột loại → không có gì để lọc, giữ nguyên thay vì trả rỗng.
        return rows
    return [
        row
        for row in rows
        if any(str(row.get(column) or "") in wanted for column in TYPE_COLUMNS if column in row)
    ]


def filter_by_type(
    evidence: GraphEvidence, expected_types: tuple[str, ...] | list[str] | None
) -> GraphEvidence:
    """Chỉ giữ dòng evidence đúng loại mà planner yêu cầu.

    ``AGENCY`` trả cả bốn vai trò và ``CLASSIFY`` trả cả bốn loại; planner nói rõ facet cần loại
    nào (``CO_THAM_QUYEN`` cho ``implementing_agency``…). Lọc ở đây — bằng dữ liệu đã có trong
    cột — thay vì để bước sinh tự chọn.
    """
    wanted = {str(item) for item in (expected_types or ()) if item}
    # ``normalize_rows`` changes relationship/type codes into labels for display. Accept both
    # representations so planner filters still work after that normalization.
    wanted.update(
        label
        for item in tuple(wanted)
        if (label := RELATION_LABELS.get(item) or NODE_LABELS.get(item))
    )
    if not wanted:
        return evidence
    if evidence.parts:
        parts = []
        for part in evidence.parts:
            rows = _filter_rows(part.rows, wanted)
            if rows:
                parts.append(replace(part, rows=rows))
        if parts:
            return replace(evidence, parts=parts)
        return replace(
            evidence,
            parts=[],
            rows=[],
            note=(evidence.note or "Không có dòng nào đúng loại thông tin đã hỏi."),
        )
    return replace(evidence, rows=_filter_rows(evidence.rows, wanted))


async def answer(
    question: str,
    *,
    codes: list[str] | None = None,
    document_key: str | None = None,
    document_kind: str | None = None,
    limit: int = DEFAULT_LIMIT,
    get_vector: Callable[[], Awaitable[list[float]]] | None = None,
    requested_facets: list[str] | None = None,
    entity: EntityMatch | None = None,
    expected_types: tuple[str, ...] | list[str] | None = None,
    intent: str | None = None,
    component_code: str | None = None,
) -> GraphEvidence:
    """Điểm vào của Graph: chạy template rồi lọc đúng loại mà planner yêu cầu."""
    evidence = await _answer(
        question,
        codes=codes,
        document_key=document_key,
        document_kind=document_kind,
        limit=limit,
        get_vector=get_vector,
        requested_facets=requested_facets,
        entity=entity,
        intent=intent,
        component_code=component_code,
    )
    return filter_by_type(evidence, expected_types)


# ══════════════════════════════════════════════════════════════════════════
# 8. HIỂN THỊ — một hàm chung cho mọi template
# ══════════════════════════════════════════════════════════════════════════


def render(evidence: GraphEvidence, *, max_rows: int = 100_000) -> str:
    """Ghép câu trả lời từ evidence. Dùng chung cho **mọi** template.

    Không có nhánh riêng cho từng intent — chỉ đọc ``title``/``subject``/``rows`` và
    bảng cột mang theo trong evidence. Thêm template mới là tự có câu trả lời đúng
    định dạng, không phải viết thêm hàm hiển thị.

    Nhãn cột lấy từ ``evidence.columns`` (``Vai trò``, ``Cơ quan``…) để không bao giờ
    lộ tên khoá kỹ thuật ra câu trả lời.
    """
    lines: list[str] = [f"**{evidence.title}**"]
    if evidence.subject:
        lines.append(f"Đối tượng: **{evidence.subject}**")
    lines.append("")

    # ── Hỏi lại: chưa trả lời, mời người dùng chọn ─────────────────────────
    if evidence.clarify:
        if evidence.clarify_question:
            lines.append(evidence.clarify_question)
            lines.append("")
        for i, option in enumerate(evidence.options, start=1):
            label = option.get("label") or option.get("value", "")
            hint = option.get("hint", "")
            lines.append(f"{i}. {label}" + (f"  ({hint})" if hint else ""))
        return "\n".join(lines).rstrip()

    if evidence.note:
        lines.append(evidence.note)
        lines.append("")

    # ── Nhiều ý: mỗi phần một mục, có tiêu đề riêng ───────────────────────
    if evidence.parts:
        for i, part in enumerate(evidence.parts, start=1):
            lines.append(f"**{i}. {part.title}**")
            if part.rows:
                lines.extend(
                    _render_rows(part.rows, part.columns, part.total, part.truncated, max_rows)
                )
            else:
                lines.append(part.empty or "Chưa ghi nhận thông tin này.")
            lines.append("")
        return "\n".join(lines).rstrip()

    if not evidence.rows:
        # Có ``note`` thì note đã giải thích lý do; thêm câu "chưa ghi nhận" nữa là lặp.
        if not evidence.note:
            lines.append(evidence.empty or "Chưa ghi nhận thông tin này.")
        return "\n".join(lines).rstrip()

    lines.extend(
        _render_rows(evidence.rows, evidence.columns, evidence.total, evidence.truncated, max_rows)
    )
    return "\n".join(lines).rstrip()


def _render_rows(
    rows: list[dict[str, str]],
    columns: tuple[tuple[str, str, bool], ...],
    total: int,
    truncated: bool,
    max_rows: int,
) -> list[str]:
    """In danh sách dòng theo bảng cột. Dùng cho cả câu một ý và từng phần."""
    labels = {key: column_label for key, column_label, _split in columns}
    visible_rows = rows[:max_rows]
    lines: list[str] = []
    has_multiple_columns = len(visible_rows[0]) > 1
    for i, row in enumerate(visible_rows, start=1):
        if has_multiple_columns:
            parts = " · ".join(f"{labels.get(k, k)}: {v}" for k, v in row.items() if v)
            lines.append(f"{i}. {parts}")
        else:
            lines.append(f"- {next(iter(row.values()))}")

    remaining = max(total - len(visible_rows), len(rows) - len(visible_rows))
    if remaining > 0:
        lines.append(f"… và {remaining} mục nữa (tổng {total}) — tăng Top K để xem thêm.")
    elif truncated:
        lines.append(f"… (còn nữa — tổng {total}, tăng Top K để xem thêm)")
    return lines
