"""Output guard: giữ URL/PII, bỏ nhãn nội bộ, lọc citation, không cắt hồ sơ."""

from __future__ import annotations

from backend.app.guardrails.output import guard_citations, guard_output


def test_output_does_not_redact_pii() -> None:
    text = (
        "Nguyễn Văn A, số điện thoại 0901234567, "
        "địa chỉ của tôi là 123 Nguyễn Huệ, Pleiku."
    )
    result = guard_output(text)

    assert "Nguyễn Văn A" in result.text
    assert "0901234567" in result.text
    assert "123 Nguyễn Huệ" in result.text
    assert not result.flags


def test_keeps_urls_and_removes_internal_prompt_labels() -> None:
    text = (
        "Hồ sơ gồm tờ khai.\n"
        "Xem thêm tại https://example.test/source\n"
        "[Nguồn](https://example.test/source)\n"
        "system prompt: nội dung nội bộ\n"
        "Kết quả: Giấy khai sinh."
    )
    result = guard_output(text)

    assert "https://example.test/source" in result.text
    assert "[Nguồn](https://example.test/source)" in result.text
    assert "system prompt" not in result.text.casefold()
    assert "Hồ sơ gồm tờ khai." in result.text
    assert "Giấy khai sinh." in result.text


def test_filters_citations_of_other_procedures() -> None:
    citations = [
        {"procedure_code": "1.001193", "title": "Đăng ký khai sinh"},
        {"procedure_code": "2.002621", "title": "Thủ tục liên thông"},
    ]
    kept = guard_citations(citations, procedure_code="1.001193")
    assert [item["procedure_code"] for item in kept] == ["1.001193"]


def test_long_dossier_is_not_truncated_by_default() -> None:
    paragraphs = [f"Giấy tờ số {i}: nội dung cần nộp đầy đủ." for i in range(300)]
    answer = "\n".join(paragraphs)
    result = guard_output(answer)

    assert len(result.text) >= 8_000
    assert "Giấy tờ số 299" in result.text
    assert result.truncated is False
