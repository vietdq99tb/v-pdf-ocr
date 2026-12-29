"""Unit tests for scripts/_vn_text.py (T004)."""

from __future__ import annotations

import unicodedata
from pathlib import Path

import pymupdf
import pytest

import _vn_text as vn
from conftest import (
    make_clean_unicode_pdf,
    make_corrupt_ocr_pdf,
    make_legacy_vn_pdf,
    make_scanned_pdf,
)


def test_normalize_nfc_preserves_vietnamese_stacked_diacritics() -> None:
    sample = "Tiếng Việt: ắ ặ ể ỗ ự đ Đ Ắ Ặ Ể Ỗ Ự — Nghiên cứu"
    nfd = unicodedata.normalize("NFD", sample)
    assert not unicodedata.is_normalized("NFC", nfd)

    result = vn.normalize_nfc(nfd.replace(" ", "\u00a0"))
    assert unicodedata.is_normalized("NFC", result)
    assert "\u00a0" not in result
    assert vn.is_nfc_clean(result)
    for ch in ("ắ", "ặ", "ể", "ỗ", "ự", "đ", "Đ", "Ắ", "Ặ", "Ể", "Ỗ", "Ự"):
        assert ch in result


def test_decode_tcvn3_all_stacked_and_all_caps() -> None:
    # "Báo cáo tổng hợp đánh giá" + "ă â ê ô ơ ư đ"
    raw = "B\xb8o c\xb8o t\xe6ng h\xee\x70 \xae\xb8nh gi\xb8 \xa8 \xa9 \xaa \xab \xac \xad \xae"
    decoded = vn.decode_tcvn3(raw)
    assert unicodedata.is_normalized("NFC", decoded)
    assert decoded == "Báo cáo tổng hợp đánh giá ă â ê ô ơ ư đ"

    caps = vn.decode_tcvn3("b\xb8o c\xb8o", all_caps=True)
    assert caps == "BÁO CÁO"
    assert vn.detect_legacy_font("ABCDEF+.VnTime") == "TCVN3"
    assert vn.is_tcvn3_all_caps_font(".VnArialH") is True
    assert vn.is_tcvn3_all_caps_font(".VnTime") is False


def test_decode_vni_windows_two_char_and_single_char() -> None:
    # "Báo cáo đánh giá tổng hợp tiếng Việt ắ ặ ể ỗ ự đ"
    raw = (
        "Ba\xf9o ca\xf9o \xf1a\xf9nh gia\xf9 to\xe5ng h\xf4\xefp tie\xe1ng Vie\xe4t "
        "a\xe9 a\xeb e\xe5 o\xe3 \xf6\xef \xf1"
    )
    decoded = vn.decode_vni(raw)
    assert unicodedata.is_normalized("NFC", decoded)
    assert decoded == "Báo cáo đánh giá tổng hợp tiếng Việt ắ ặ ể ỗ ự đ"
    assert vn.detect_legacy_font("XYZABC+VNI-Times") == "VNI-Windows"
    assert vn.detect_legacy_font("ArialMT") is None


def test_decode_span_text_routes_by_font() -> None:
    assert vn.decode_span_text("B\xb8o c\xb8o", ".VnTime") == "Báo cáo"
    assert vn.decode_span_text("Ba\xf9o ca\xf9o", "VNI-Helve") == "Báo cáo"
    nfd_vn = unicodedata.normalize("NFD", "Tiếng Việt")
    assert vn.decode_span_text(nfd_vn, "Arial") == "Tiếng Việt"


def test_chrome_key_folds_diacritics_and_masks_digits() -> None:
    k1 = vn.chrome_key("Chương 12: Giáo trình Tiếng Việt — Trang 45")
    k2 = vn.chrome_key("CHUONG 99: Giao trinh Tieng Viet - Trang 102")
    assert k1 == k2
    assert "#" in k1
    assert "đ" not in vn.chrome_key("Định nghĩa 1")


def test_score_mojibake_distinguishes_clean_vs_corrupt() -> None:
    clean = "Giáo trình Giải tích đại học bằng tiếng Việt chuẩn Unicode NFC năm 2026."
    corrupt = "\ufffd\ufffd a'b1c d^e2f \ufffd\ufffd g`h3i j~k4l \ufffd\ufffd m'n5o"
    assert vn.score_mojibake(clean) < 0.05
    assert vn.score_mojibake(corrupt) >= 0.30


def test_classify_page_text_health_all_five_modes(tmp_path: Path) -> None:
    p_clean = make_clean_unicode_pdf(tmp_path / "clean.pdf")
    p_tcvn3 = make_legacy_vn_pdf(tmp_path / "tcvn3.pdf", encoding="TCVN3", num_pages=1)
    p_vni = make_legacy_vn_pdf(tmp_path / "vni.pdf", encoding="VNI-Windows", num_pages=1)
    p_scan = make_scanned_pdf(
        tmp_path / "scan.pdf",
        page_texts=[["Trang scan tiếng Việt"], []],
        blank_pages={2},
    )
    p_corrupt = make_corrupt_ocr_pdf(tmp_path / "corrupt.pdf")

    with pymupdf.open(str(p_clean)) as d:
        mode, enc, _ = vn.classify_page_text_health(d[0])
        assert mode == "clean_unicode"
        assert enc is None

    with pymupdf.open(str(p_tcvn3)) as d:
        mode, enc, _ = vn.classify_page_text_health(d[0])
        assert mode == "legacy_vn"
        assert enc == "TCVN3"

    with pymupdf.open(str(p_vni)) as d:
        mode, enc, _ = vn.classify_page_text_health(d[0])
        assert mode == "legacy_vn"
        assert enc == "VNI-Windows"

    with pymupdf.open(str(p_scan)) as d:
        m1, e1, _ = vn.classify_page_text_health(d[0])
        m2, e2, _ = vn.classify_page_text_health(d[1])
        assert m1 == "scanned_image"
        assert e1 is None
        assert m2 == "blank"
        assert e2 is None

    with pymupdf.open(str(p_corrupt)) as d:
        mode, enc, _ = vn.classify_page_text_health(d[0])
        assert mode == "corrupt_prior_ocr"
        assert enc is None


def test_us2_geometry_anomaly_auto_routing_and_tight_margin_clean(tmp_path: Path) -> None:
    """T011 (FR-005, SC-004): Full-image scanned pages (>=0.85 coverage) with >12pt overflowing
    or >=10% out-of-bounds (>6pt) lines auto-route to corrupt_prior_ocr; tight-margin valid pages
    (<=12pt and <10% lines) remain clean_unicode.
    """
    from conftest import _render_text_to_png_bytes, _write_unicode_lines

    def _build_full_image_page(path: Path, placed_lines: list[tuple[float, float, str, float]]) -> Path:
        doc = pymupdf.open()
        page = doc.new_page(width=595.0, height=842.0)
        png = _render_text_to_png_bytes(
            [(72.0, 90.0, "Nội dung ảnh quét tiếng Việt mẫu", 12.0)],
            width=595.0,
            height=842.0,
            dpi=72,
        )
        page.insert_image(page.rect, stream=png)
        _write_unicode_lines(page, placed_lines, render_mode=3)
        doc.save(str(path), garbage=4, deflate=True)
        doc.close()
        return path

    # 1. Severe overflow (> 700 pt below page bottom) -> corrupt_prior_ocr
    p_severe = _build_full_image_page(
        tmp_path / "overflow_700.pdf",
        [
            (72.0, 90.0, "Dòng bình thường nằm trong khung trang tiếng Việt", 12.0),
            (72.0, 1580.0, "Dòng OCR ẩn tràn xa hơn bảy trăm điểm ngoài khung trang", 12.0),
        ],
    )
    with pymupdf.open(str(p_severe)) as d:
        mode, enc, metrics, lines = vn.classify_page_text_health_with_lines(d[0])
        assert len(lines) == 2
        assert metrics["full_image_coverage"] >= 0.85
        assert metrics["max_overflow_pt"] > 700.0
        assert metrics["out_of_bounds_lines"] >= 1
        assert metrics["geometry_anomaly"] is True
        assert mode == "corrupt_prior_ocr"
        assert enc is None

    # 2. Ratio overflow: 1 of 4 lines (25% >= 10%) overflows by ~8pt (<= 12pt) -> corrupt_prior_ocr
    p_ratio = _build_full_image_page(
        tmp_path / "overflow_ratio.pdf",
        [
            (72.0, 90.0, "Dòng một nằm gọn trong trang tiếng Việt", 12.0),
            (72.0, 120.0, "Dòng hai nằm gọn trong trang tiếng Việt", 12.0),
            (72.0, 150.0, "Dòng ba nằm gọn trong trang tiếng Việt", 12.0),
            (-8.0, 180.0, "Dòng bốn lệch nhẹ ra ngoài biên trái tám điểm", 12.0),
        ],
    )
    with pymupdf.open(str(p_ratio)) as d:
        mode, _enc, metrics = vn.classify_page_text_health(d[0])
        assert 6.0 < metrics["max_overflow_pt"] <= 12.0
        assert metrics["out_of_bounds_lines"] == 1
        assert metrics["geometry_anomaly"] is True
        assert mode == "corrupt_prior_ocr"

    # 3. Tight-margin valid page: 12 lines, only 1 line (8.3% < 10%) overflows by ~8pt (<= 12pt) -> clean_unicode
    tight_lines = [(72.0, 60.0 + i * 24.0, f"Dòng hợp lệ số {i + 1} nằm trong khung trang", 11.0) for i in range(11)]
    tight_lines.append((-8.0, 60.0 + 11 * 24.0, "Dòng sát lề trái tám điểm hợp lệ", 11.0))
    p_tight = _build_full_image_page(tmp_path / "tight_margin_valid.pdf", tight_lines)
    with pymupdf.open(str(p_tight)) as d:
        mode, _enc, metrics = vn.classify_page_text_health(d[0])
        assert metrics["full_image_coverage"] >= 0.85
        assert metrics["max_overflow_pt"] <= 12.0
        assert metrics["out_of_bounds_lines"] <= 1
        assert metrics["geometry_anomaly"] is False
        assert mode == "clean_unicode"

    # 4. Born-digital page (no full-page image) with overflow stays clean_unicode
    doc = pymupdf.open()
    page = doc.new_page(width=595.0, height=842.0)
    _write_unicode_lines(page, [(72.0, 90.0, "Văn bản gốc số", 12.0), (72.0, 1200.0, "Ghi chú ngoài khung", 12.0)])
    p_digital = tmp_path / "digital_overflow.pdf"
    doc.save(str(p_digital))
    doc.close()
    with pymupdf.open(str(p_digital)) as d:
        mode, _enc, metrics = vn.classify_page_text_health(d[0])
        assert metrics["full_image_coverage"] < 0.85
        assert metrics["geometry_anomaly"] is False
        assert mode == "clean_unicode"


def test_us1_v120_invisible_prior_ocr_vs_visible_full_bleed_and_texttrace_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T006 (FR-001): Distinguish full-image (>=0.85) invisible prior-OCR overlays (type==3 or
    opacity<=0.01, >=90% invisible chars) from born-digital visible text (render_mode=0) over
    full-bleed images, and skip get_texttrace() when full_image_coverage < 0.85 or char_count < 6.
    """
    from conftest import _render_text_to_png_bytes, _write_unicode_lines

    bg_png = _render_text_to_png_bytes(
        [(72.0, 100.0, "Nội dung nền ảnh quét tiếng Việt mẫu", 12.0)],
        width=595.0,
        height=842.0,
        dpi=72,
    )

    # 1. Full-image page with render_mode=3 invisible prior-OCR text -> is_invisible_text_layer True
    p_inv = tmp_path / "full_img_invisible_ocr.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=595.0, height=842.0)
        page.insert_image(page.rect, stream=bg_png)
        _write_unicode_lines(
            page,
            [(72.0, 100.0, "Lớp chữ OCR ẩn render mode ba tiếng Việt", 12.0)],
            render_mode=3,
        )
        doc.save(str(p_inv), garbage=4, deflate=True)

    with pymupdf.open(str(p_inv)) as doc:
        mode, enc, metrics, _lines = vn.classify_page_text_health_with_lines(doc[0])
        assert mode == "clean_unicode"
        assert enc is None
        assert metrics["full_image_coverage"] >= 0.85
        assert metrics["invisible_text_ratio"] >= 0.90
        assert metrics["is_invisible_text_layer"] is True
        assert vn.is_page_invisible_prior_ocr(doc[0]) is True

    # 2. Full-image page with opacity<=0.01 invisible overlay -> is_invisible_text_layer True
    p_op0 = tmp_path / "full_img_opacity_zero.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=595.0, height=842.0)
        page.insert_image(page.rect, stream=bg_png)
        tw = pymupdf.TextWriter(page.rect)
        tw.append((72.0, 100.0), "OpacityZeroHiddenPriorOcrLayer", font=pymupdf.Font("helv"), fontsize=12.0)
        tw.write_text(page, render_mode=0, opacity=0.0)
        doc.save(str(p_op0), garbage=4, deflate=True)

    with pymupdf.open(str(p_op0)) as doc:
        _m, _e, metrics, _l = vn.classify_page_text_health_with_lines(doc[0])
        assert metrics["full_image_coverage"] >= 0.85
        assert metrics["invisible_text_ratio"] >= 0.90
        assert metrics["is_invisible_text_layer"] is True
        assert vn.is_page_invisible_prior_ocr(doc[0]) is True

    # 3. Born-digital visible vector text (render_mode=0) over >=85% full-bleed background image -> False
    p_vis_bg = tmp_path / "born_digital_full_bleed.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=595.0, height=842.0)
        page.insert_image(page.rect, stream=bg_png)
        _write_unicode_lines(
            page,
            [(72.0, 200.0, "Tiêu đề bìa sách điện tử hiển thị trực tiếp trên ảnh nền", 14.0)],
            render_mode=0,
        )
        doc.save(str(p_vis_bg), garbage=4, deflate=True)

    with pymupdf.open(str(p_vis_bg)) as doc:
        mode, _enc, metrics, _lines = vn.classify_page_text_health_with_lines(doc[0])
        assert mode == "clean_unicode"
        assert metrics["full_image_coverage"] >= 0.85
        assert metrics["invisible_text_ratio"] == 0.0
        assert metrics["is_invisible_text_layer"] is False
        assert vn.is_page_invisible_prior_ocr(doc[0]) is False

    # 4. Mixed visible + invisible (<90% invisible) over full-bleed image -> False
    p_mixed = tmp_path / "full_img_mixed_visibility.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=595.0, height=842.0)
        page.insert_image(page.rect, stream=bg_png)
        _write_unicode_lines(
            page,
            [(72.0, 100.0, "Chữ hiển thị rõ ràng chiếm nửa trang", 12.0)],
            render_mode=0,
        )
        _write_unicode_lines(
            page,
            [(72.0, 140.0, "Chữ ẩn chiếm nửa trang còn lại", 12.0)],
            render_mode=3,
        )
        doc.save(str(p_mixed), garbage=4, deflate=True)

    with pymupdf.open(str(p_mixed)) as doc:
        _m, _e, metrics, _l = vn.classify_page_text_health_with_lines(doc[0])
        assert 0.20 < metrics["invisible_text_ratio"] < 0.90
        assert metrics["is_invisible_text_layer"] is False
        assert vn.is_page_invisible_prior_ocr(doc[0]) is False

    # 5. Born-digital page without full-bleed image (<0.85) MUST NOT call page.get_texttrace()
    p_born = make_clean_unicode_pdf(tmp_path / "born_no_img.pdf", pages_text=[["Trang gốc số không có ảnh nền"]])
    trace_calls = {"n": 0}
    orig_get_texttrace = pymupdf.Page.get_texttrace

    def _counting_trace(self: pymupdf.Page, *args: object, **kwargs: object) -> object:
        trace_calls["n"] += 1
        return orig_get_texttrace(self, *args, **kwargs)

    monkeypatch.setattr(pymupdf.Page, "get_texttrace", _counting_trace)
    with pymupdf.open(str(p_born)) as doc:
        mode, _enc, metrics, _lines = vn.classify_page_text_health_with_lines(doc[0])
        assert mode == "clean_unicode"
        assert metrics["invisible_text_ratio"] == 0.0
        assert metrics["is_invisible_text_layer"] is False
        assert vn.is_page_invisible_prior_ocr(doc[0]) is False
        assert trace_calls["n"] == 0


