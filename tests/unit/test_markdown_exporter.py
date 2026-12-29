"""Unit tests for scripts/_markdown_exporter.py (T017)."""

from __future__ import annotations

import unicodedata

import _cache_store as cs
import _markdown_exporter as md_exp


def _make_entry(
    page_num: int,
    lines: list[dict],
    *,
    width_pt: float = 842.0,
    height_pt: float = 595.0,
    is_2up: bool = True,
    routing_mode: str = "scanned_image",
    vision_override: dict | None = None,
) -> dict:
    return {
        "schema_version": "1.0",
        "doc_sha256_16": "0123456789abcdef",
        "profile": "balanced",
        "page_num": page_num,
        "routing_mode": routing_mode,
        "legacy_encoding": None,
        "width_pt": width_pt,
        "height_pt": height_pt,
        "rotation_deg": 0,
        "is_2up_spread": is_2up,
        "lines": lines,
        "mean_confidence": 0.95,
        "complexity_flags": [],
        "vision_override": vision_override,
        "updated_at_utc": cs.utc_now_iso(),
    }


def _line(x0: float, y0: float, x1: float, y1: float, text: str) -> dict:
    return {
        "bbox_pt": [x0, y0, x1, y1],
        "quad_pt": None,
        "angle_deg": 0.0,
        "text_nfc": text,
        "confidence": 0.96,
        "column_index": 0,
    }


def test_2up_column_valley_reading_order_chrome_strip_and_paragraph_merge() -> None:
    entries = []
    for s in range(1, 5):
        lp = 2 * s - 1
        rp = 2 * s
        lines = [
            # Recurring running header in top 12%
            _line(70, 22, 340, 34, "GIÁO TRÌNH GIẢI TÍCH VIỆT NAM"),
            _line(470, 22, 740, 34, "GIÁO TRÌNH GIẢI TÍCH VIỆT NAM"),
            # Left column (x in [70..380]) — interleaved in raw Y order with right column!
            _line(70, 100, 340, 120, f"CHƯƠNG {lp}: MỞ ĐẦU CỘT TRÁI"),
            _line(70, 140, 378, 152, f"Đoạn văn trái {lp} mở đầu rất dài để kiểm tra nối dòng"),
            _line(70, 158, 355, 170, "liên tục sang dòng thứ hai trong cùng đoạn văn."),
            # Right column (x in [460..770]) at identical Y coordinates
            _line(460, 100, 730, 120, f"MỤC {rp}.1: ỨNG DỤNG CỘT PHẢI"),
            _line(460, 140, 768, 152, f"Đoạn văn phải {rp} trình bày công thức và ứng dụng"),
            _line(460, 158, 740, 170, "thực tiễn với đầy đủ dấu ắ ặ ể ỗ ự đ."),
            # Standalone printed page numbers in bottom 12%
            _line(200, 560, 220, 572, str(lp)),
            _line(620, 560, 640, 572, f"Trang {rp}"),
        ]
        entries.append(_make_entry(s, lines))

    md = md_exp.assemble_document_text(entries, output_format="md")
    assert unicodedata.is_normalized("NFC", md)

    # Running headers and standalone page numbers removed
    assert "GIÁO TRÌNH GIẢI TÍCH VIỆT NAM" not in md
    assert "Trang 2" not in md

    # Headings promoted to Markdown headings
    assert "# CHƯƠNG 1: MỞ ĐẦU CỘT TRÁI" in md or "## CHƯƠNG 1: MỞ ĐẦU CỘT TRÁI" in md
    assert "## MỤC 2.1: ỨNG DỤNG CỘT PHẢI" in md or "### MỤC 2.1: ỨNG DỤNG CỘT PHẢI" in md

    # Wrapped lines merged into a single paragraph without line break between them
    assert "kiểm tra nối dòng liên tục sang dòng thứ hai trong cùng đoạn văn." in md
    assert "công thức và ứng dụng thực tiễn với đầy đủ dấu ắ ặ ể ỗ ự đ." in md

    # Strict Left -> Right reading order on spread 1 (all left text precedes right text)
    idx_left_end = md.index("liên tục sang dòng thứ hai trong cùng đoạn văn.")
    idx_right_start = md.index("MỤC 2.1: ỨNG DỤNG CỘT PHẢI")
    assert idx_left_end < idx_right_start

    # Plain text output omits Markdown '#' heading prefixes
    txt = md_exp.assemble_document_text(entries, output_format="txt")
    assert unicodedata.is_normalized("NFC", txt)
    assert "## MỤC 2.1" not in txt
    assert "MỤC 2.1: ỨNG DỤNG CỘT PHẢI" in txt


def test_all_blank_document_emits_trailing_lf_at_least_one_byte() -> None:
    entries = [
        _make_entry(1, [], width_pt=595.0, height_pt=842.0, is_2up=False, routing_mode="blank"),
        _make_entry(2, [], width_pt=595.0, height_pt=842.0, is_2up=False, routing_mode="blank"),
    ]
    md = md_exp.assemble_document_text(entries, output_format="md")
    txt = md_exp.assemble_document_text(entries, output_format="txt")
    assert len(md.encode("utf-8")) >= 1
    assert len(txt.encode("utf-8")) >= 1
    assert md.endswith("\n")
    assert txt.endswith("\n")


def test_vision_override_splicing_replaces_flagged_page_cleanly() -> None:
    e1 = _make_entry(
        1,
        [_line(72, 80, 400, 96, "Trang 1 bình thường bằng tiếng Việt.")],
        width_pt=595.0,
        height_pt=842.0,
        is_2up=False,
    )
    e2 = _make_entry(
        2,
        [_line(72, 80, 400, 96, "OCR thô bị lỗi bảng")],
        width_pt=595.0,
        height_pt=842.0,
        is_2up=False,
        vision_override={
            "markdown_nfc": "## Bảng 1: Tổng hợp số liệu\n\n| Chỉ tiêu | Giá trị |\n| --- | --- |\n| Độ chính xác | 99.2% |",
            "plain_text_nfc": "Bảng 1: Tổng hợp số liệu\nChỉ tiêu | Giá trị\nĐộ chính xác | 99.2%",
            "applied_at_utc": cs.utc_now_iso(),
            "notes": "Vision rescue for dense table",
        },
    )
    md = md_exp.assemble_document_text([e1, e2], output_format="md")
    txt = md_exp.assemble_document_text([e1, e2], output_format="txt")
    assert "OCR thô bị lỗi bảng" not in md
    assert "| Độ chính xác | 99.2% |" in md
    assert "OCR thô bị lỗi bảng" not in txt
    assert "Độ chính xác | 99.2%" in txt


def test_us1_v130_first_line_indent_paragraph_break_and_vn_cleanup_export() -> None:
    """T006 (FR-002, FR-006): First-line-indented paragraphs ('Sinh thái:' with 0 pt extra
    vertical gap after >= 88%-fill line) MUST split cleanly in both Markdown and TXT exports,
    applying clean_ocr_line_text_vn() while re-exporting vn.assign_columns_and_order.
    """
    import _vn_text as vn

    assert md_exp.assign_columns_and_order is vn.assign_columns_and_order

    lines = [
        # Column 1 [40..275]: normal wrapped paragraph ending near right edge (fill = 232/235 >= 0.88)
        _line(40, 120, 275, 132, "Cây gỗ nhỏ , gân bên ﴾4‐5 đôi﴿  nhuy ngắn"),
        _line(40, 136, 272, 148, "đài hình chuông. hoa trắng ﴾ánh số 765﴿."),
        # 0 pt extra gap (gap_y == 4.0 pt), marked ONLY by first-line indent (x0=54 vs 40)
        _line(54, 152, 275, 164, "Sinh thái:  Loài Ma trá Wight mọc ở núi"),
        _line(40, 168, 240, 180, "cao 5-7mm , 15-20mm ; thoái hoá , vẩy , chuỳ."),
        # Column 2 [315..550]
        _line(315, 120, 545, 132, "Cột phải tỷ lệ 4,5 và 1:2 theo tr. 12"),
        _line(315, 136, 520, 148, "với var. minor trong tự nhiên."),
    ]
    entry = _make_entry(1, lines, width_pt=595.0, height_pt=842.0, is_2up=False)

    for fmt in ("md", "txt"):
        out = md_exp.assemble_document_text([entry], output_format=fmt)
        assert unicodedata.is_normalized("NFC", out)
        assert "  " not in out
        for leak in ("\ufd3e", "\ufd3f", "\u2010", "\u037e", "\u00a0"):
            assert leak not in out

        # First-line-indented paragraph split cleanly from preceding full-width terminal line
        assert "(Ảnh số 765).\n\nSinh thái: Loài Ma trá Wight" in out, f"[{fmt}] missing indent break:\n{out}"
        # Intra-paragraph lines unwrapped cleanly
        assert "gân bên (4-5 đôi) nhụy ngắn đài hình chuông. Hoa trắng (Ảnh số 765)." in out
        assert "mọc ở núi cao 5-7mm, 15-20mm; thoái hoá, vẩy, chuỳ." in out
        # Column 1 strictly before Column 2
        assert out.index("thoái hoá, vẩy, chuỳ.") < out.index("Cột phải tỷ lệ 4,5 và 1:2 theo tr. 12 với var. minor")

