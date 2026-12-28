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
