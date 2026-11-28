"""Kiểm tra **phạm vi** của câu hỏi trước khi tra cứu.

Hai câu hỏi ngoài phạm vi từng được trả lời như thật, và cả hai đều **không** do cổng từ chối
bắt được:

* *"thủ tục cấp GCN quyền sử dụng đất ở **Đắk Lắk**"* — nội dung gần như trùng với thủ tục của
  Gia Lai (cùng biểu mẫu, cùng mẫu đơn), nên cả cổng nội dung lẫn kho FAQ đều cho qua. Hệ thống
  trả lời bằng thủ tục của Gia Lai mà không nói gì về việc khác tỉnh.
* *"thủ tục **9.999999** cần giấy tờ gì"* — mã khớp hình dạng nhưng không tồn tại; muốn biết
  điều đó phải tra bảng, không phải chấm điểm liên quan.

Nguyên tắc: **phạm vi là việc của dữ liệu, không phải của mô hình**. Một danh sách tỉnh thành
đóng, một truy vấn tồn tại theo khoá — cả hai đều trả lời được bằng mã nguồn, rẻ và chắc.
"""

from __future__ import annotations

import re
import unicodedata

#: Tỉnh/thành mà hệ thống **có** dữ liệu. Câu hỏi nêu tỉnh khác thì ngoài phạm vi.
SYSTEM_PROVINCE = "Gia Lai"

#: Tên các tỉnh/thành còn lại, kèm vài cách gọi thường gặp.
#:
#: Đây là dữ liệu đóng (danh sách đơn vị hành chính), không phải danh sách từ khoá để đoán
#: nghĩa — cùng loại với 33 cơ quan trong từ điển thực thể. Thêm tỉnh mới chỉ là thêm một
#: valueỗi, không phải sửa luật.
OTHER_PROVINCES: tuple[str, ...] = (
    "An Giang",
    "Bà Rịa - Vũng Tàu",
    "Bà Rịa Vũng Tàu",
    "Vũng Tàu",
    "Bắc Giang",
    "Bắc Kạn",
    "Bạc Liêu",
    "Bắc Ninh",
    "Bến Tre",
    "Bình Định",
    "Bình Dương",
    "Bình Phước",
    "Bình Thuận",
    "Cà Mau",
    "Cao Bằng",
    "Cần Thơ",
    "Đà Nẵng",
    "Đắk Lắk",
    "Đắk Nông",
    "Điện Biên",
    "Đồng Nai",
    "Đồng Tháp",
    "Hà Giang",
    "Hà Nam",
    "Hà Nội",
    "Hà Tĩnh",
    "Hải Dương",
    "Hải Phòng",
    "Hậu Giang",
    "Hòa Bình",
    "Hồ Chí Minh",
    "TP.HCM",
    "TPHCM",
    "Sài Gòn",
    "Hưng Yên",
    "Khánh Hòa",
    "Kiên Giang",
    "Kon Tum",
    "Lai Châu",
    "Lâm Đồng",
    "Lạng Sơn",
    "Lào Cai",
    "Long An",
    "Nam Định",
    "Nghệ An",
    "Ninh Bình",
    "Ninh Thuận",
    "Phú Thọ",
    "Phú Yên",
    "Quảng Bình",
    "Quảng Nam",
    "Quảng Ngãi",
    "Quảng Ninh",
    "Quảng Trị",
    "Sóc Trăng",
    "Sơn La",
    "Tây Ninh",
    "Thái Bình",
    "Thái Nguyên",
    "Thanh Hóa",
    "Thừa Thiên Huế",
    "Huế",
    "Tiền Giang",
    "Trà Vinh",
    "Tuyên Quang",
    "Vĩnh Long",
    "Vĩnh Phúc",
    "Yên Bái",
)


def _without_accents(value: str) -> str:
    """Bỏ dấu tiếng Việt + hạ chữ thường + gộp khoảng trắng.

    Cần vì người dùng gõ "dak lak", "Đăk Lăk", "DakLak" — cùng một tỉnh. So khớp trên dạng
    không dấu tránh phải liệt kê mọi cách gõ.
    """
    normalized = unicodedata.normalize("NFD", value)
    normalized = "".join(k for k in normalized if unicodedata.category(k) != "Mn")
    normalized = normalized.replace("đ", "d").replace("Đ", "D")
    return " ".join(normalized.lower().split())


def _has_locality_prefix(prefix: str) -> bool:
    """Có từ chỉ địa danh ngay trước tên tỉnh không.

    Cần vì "Việt Nam định cư" chứa valueỗi "Nam Định" nhưng không phải địa danh.
    Chỉ nhận tên tỉnh khi đứng đầu câu hoặc sau một từ chỉ vị trí.
    """
    tokens = prefix.split()
    if not tokens:
        return True
    return tokens[-1] in {
        "tinh",
        "thanh",
        "pho",
        "tp",
        "o",
        "tai",
        "den",
        "tu",
        "que",
        "cua",
        "huyen",
        "xa",
        "phuong",
        "dia",
        "chi",
    }


def another_province(question: str) -> str | None:
    """Tỉnh/thành **khác Gia Lai** được nêu trong câu, nếu có.

    Trả về tên hiển thị để câu từ chối nói đúng điều người dùng đã hỏi. So khớp theo **ranh
    giới từ** để "Hà Nam" không khớp bừa trong "Hà Nam Định".

    Không chỉ so valueỗi thô: một tên tỉnh chỉ được coi là địa danh khi đứng đầu câu
    hoặc sau từ chỉ vị trí. Nhờ vậy "người Việt Nam định cư..." không bị hiểu nhầm
    thành tỉnh Nam Định.
    """
    normalized_text = _without_accents(question)
    for province in sorted(OTHER_PROVINCES, key=len, reverse=True):
        pattern = r"(?<![a-z0-9])" + re.escape(_without_accents(province)) + r"(?![a-z0-9])"
        for match in re.finditer(pattern, normalized_text):
            if _has_locality_prefix(normalized_text[: match.start()]):
                return province
    return None


def province_refusal(province_name: str) -> str:
    """Câu từ chối khi hỏi thủ tục của tỉnh khác.

    Không nhắc tới số lượng thủ tục hay quy mô dữ liệu: người dân chỉ cần biết vì sao câu hỏi
    không trả lời được và nên hỏi lại thế nào.
    """
    return (
        f"Tôi tra cứu thủ tục hành chính của tỉnh {SYSTEM_PROVINCE}, nên không có dữ liệu "
        f"của {province_name}. Bạn cho tôi biết tên thủ tục, tôi sẽ kiểm tra giúp."
    )


def _format_code(digits: str) -> str:
    """Trả mã về dạng có dấu chấm như người dùng quen nhìn: ``1999999`` → ``1.999999``."""
    if digits.isdigit():
        if len(digits) == 7:
            return f"{digits[0]}.{digits[1:]}"
        if len(digits) == 8:
            return f"{digits[:2]}.{digits[2:]}"
    return digits


def code_refusal(asked: list[str]) -> str:
    """Câu từ chối khi mã nêu trong câu **không tồn tại**.

    Nói đúng mã người dùng đã gõ để họ đối chiếu ngay, thay vì câu từ chối chung chung.
    """
    code_list = ", ".join(_format_code(ma) for ma in asked) if asked else "này"
    return (
        f"Không có mã thủ tục {code_list} trong dữ liệu tra cứu. "
        "Bạn kiểm tra lại mã, hoặc cho tôi biết tên thủ tục."
    )
