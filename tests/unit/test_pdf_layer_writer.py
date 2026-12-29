"""Unit tests for scripts/_pdf_layer_writer.py (T010, extended in T021)."""

from __future__ import annotations

import unicodedata
from pathlib import Path

import pymupdf
import pytest

import _cache_store as cs
import _pdf_layer_writer as writer
from conftest import make_scanned_pdf


def test_resolve_vietnamese_font_path_returns_valid_ttf() -> None:
    fpath = writer.resolve_vietnamese_font_path()
    assert Path(fpath).is_file()
    font = pymupdf.Font(fontfile=fpath)
    # Must support stacked Vietnamese precomposed glyphs
    for ch in ("ắ", "ặ", "ể", "ỗ", "ự", "đ", "Đ"):
        assert font.has_glyph(ord(ch)) > 0


def test_word_spaced_invisible_text_no_nbsp_and_no_word_merging(tmp_path: Path) -> None:
    """Verify R4: word-spaced render_mode=3 with s_min = 0.30*fs avoids arial.ttf \\xa0 CMap bug and word merging."""
    pdf_path = make_scanned_pdf(
        tmp_path / "scan_vn.pdf",
        page_texts=[["Giáo trình về Giải tích tiếng Việt"]],
    )
    out_path = tmp_path / "scan_vn_ocr.pdf"
    src_sha = cs.sha256_file(pdf_path)

    # Deliberately tight bbox to exercise linear scaling with s_min = 0.30 * fs
    page_entries = {
        1: {
            "schema_version": "1.0",
            "doc_sha256_16": src_sha[:16],
            "profile": "balanced",
            "page_num": 1,
            "routing_mode": "scanned_image",
            "legacy_encoding": None,
            "width_pt": 595.0,
            "height_pt": 842.0,
            "rotation_deg": 0,
            "is_2up_spread": False,
            "lines": [
                {
                    "bbox_pt": [72.0, 80.0, 290.0, 96.0],
                    "quad_pt": None,
                    "angle_deg": 0.0,
                    "text_nfc": "Giáo trình về Giải tích tiếng Việt có dấu ắ ặ ể ỗ ự đ",
                    "confidence": 0.98,
                    "column_index": 0,
                },
                {
                    "bbox_pt": [72.0, 110.0, 350.0, 126.0],
                    "quad_pt": None,
                    "angle_deg": 0.0,
                    "text_nfc": "Nghiên cứu phương pháp tối ưu hóa trên tập dữ liệu thực tế",
                    "confidence": 0.96,
                    "column_index": 0,
                },
            ],
            "mean_confidence": 0.97,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        }
    }

    res = writer.write_searchable_pdf(pdf_path, out_path, page_entries)
    assert out_path.is_file()
    assert cs.sha256_file(pdf_path) == src_sha  # Non-destructive
    assert res["page_count_before"] == 1
    assert res["page_count_after"] == 1
    assert res["geometry_mode"] == "preserve"

    with pymupdf.open(str(out_path)) as doc:
        page = doc[0]
        extracted = page.get_text("text")
        assert "\u00a0" not in extracted  # Zero NBSP CMap corruption
        assert unicodedata.is_normalized("NFC", extracted)
        assert "về Giải tích" in extracted  # Zero word merging ("vềGiải")
        assert "ắ ặ ể ỗ ự đ" in extracted
        assert len(page.search_for("Giải tích")) >= 1
        assert len(page.search_for("tiếng Việt")) >= 1
        # Original raster image still intact
        assert len(page.get_images(full=True)) >= 1


def test_rotated_quad_line_placement_preserves_extractable_text(tmp_path: Path) -> None:
    pdf_path = make_scanned_pdf(tmp_path / "tilted.pdf", page_texts=[["Dòng chữ nghiêng"]])
    out_path = tmp_path / "tilted_ocr.pdf"
    src_sha = cs.sha256_file(pdf_path)

    page_entries = {
        1: {
            "schema_version": "1.0",
            "doc_sha256_16": src_sha[:16],
            "profile": "balanced",
            "page_num": 1,
            "routing_mode": "scanned_image",
            "legacy_encoding": None,
            "width_pt": 595.0,
            "height_pt": 842.0,
            "rotation_deg": 0,
            "is_2up_spread": False,
            "lines": [
                {
                    "bbox_pt": [100.0, 200.0, 380.0, 218.0],
                    "quad_pt": [[100.0, 200.0], [380.0, 212.0], [379.0, 228.0], [99.0, 216.0]],
                    "angle_deg": 4.5,
                    "text_nfc": "Văn bản nghiêng nhẹ vẫn tìm kiếm chuẩn",
                    "confidence": 0.94,
                    "column_index": 0,
                }
            ],
            "mean_confidence": 0.94,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        }
    }

    writer.write_searchable_pdf(pdf_path, out_path, page_entries)
    with pymupdf.open(str(out_path)) as doc:
        text = doc[0].get_text("text")
        assert "\u00a0" not in text
        assert unicodedata.is_normalized("NFC", text)
        assert "Văn bản nghiêng nhẹ" in text


def test_corrupt_prior_ocr_fill_false_preserves_raster_pixels_and_cleans_text(tmp_path: Path) -> None:
    """Verify R4 & US3: fill=False redaction removes broken OCR text while keeping raster RGB pixels intact."""
    from conftest import make_corrupt_ocr_pdf

    pdf_path = make_corrupt_ocr_pdf(tmp_path / "corrupt_stamp.pdf")
    out_path = tmp_path / "corrupt_stamp_ocr.pdf"
    src_sha = cs.sha256_file(pdf_path)

    # Sample red stamp center pixel (460, 100) in source PDF at 72 DPI
    with pymupdf.open(str(pdf_path)) as src_doc:
        pix_before = src_doc[0].get_pixmap(dpi=72, alpha=False)
        r_before, g_before, b_before = pix_before.pixel(460, 100)
        assert r_before > 180 and g_before < 80 and b_before < 80

    page_entries = {
        1: {
            "schema_version": "1.0",
            "doc_sha256_16": src_sha[:16],
            "profile": "balanced",
            "page_num": 1,
            "routing_mode": "corrupt_prior_ocr",
            "legacy_encoding": None,
            "width_pt": 595.0,
            "height_pt": 842.0,
            "rotation_deg": 0,
            "is_2up_spread": False,
            "lines": [
                {
                    "bbox_pt": [72.0, 80.0, 420.0, 96.0],
                    "quad_pt": None,
                    "angle_deg": 0.0,
                    "text_nfc": "CHƯƠNG 3: KIỂM ĐỊNH CHẤT LƯỢNG SẠCH",
                    "confidence": 0.96,
                    "column_index": 0,
                }
            ],
            "mean_confidence": 0.96,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        }
    }

    writer.write_searchable_pdf(pdf_path, out_path, page_entries)

    with pymupdf.open(str(out_path)) as out_doc:
        page = out_doc[0]
        pix_after = page.get_pixmap(dpi=72, alpha=False)
        r_after, g_after, b_after = pix_after.pixel(460, 100)
        # Critical fill=False assertion: red raster stamp MUST NOT be whited out!
        assert abs(r_after - r_before) <= 10
        assert abs(g_after - g_before) <= 10
        assert abs(b_after - b_before) <= 10
        assert r_after > 180 and g_after < 80

        extracted = page.get_text("text")
        assert "\ufffd" not in extracted
        assert "a'b1c" not in extracted
        assert "CHƯƠNG 3: KIỂM ĐỊNH CHẤT LƯỢNG SẠCH" in extracted


def test_clean_unicode_untouched_and_legacy_vn_transcoded_in_pdf(tmp_path: Path) -> None:
    import _vn_text as vn
    from conftest import make_clean_unicode_pdf, make_legacy_vn_pdf

    clean_pdf = make_clean_unicode_pdf(tmp_path / "clean.pdf")
    clean_out = tmp_path / "clean_ocr.pdf"
    clean_sha = cs.sha256_file(clean_pdf)
    with pymupdf.open(str(clean_pdf)) as d:
        orig_text_p1 = d[0].get_text("text")
        orig_fonts_p1 = d[0].get_fonts(full=True)

    clean_entries = {
        1: {
            "schema_version": "1.0",
            "doc_sha256_16": clean_sha[:16],
            "profile": "balanced",
            "page_num": 1,
            "routing_mode": "clean_unicode",
            "legacy_encoding": None,
            "width_pt": 595.0,
            "height_pt": 842.0,
            "rotation_deg": 0,
            "is_2up_spread": False,
            "lines": [],
            "mean_confidence": 1.0,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        }
    }
    writer.write_searchable_pdf(clean_pdf, clean_out, clean_entries, target_pages=[1])
    with pymupdf.open(str(clean_out)) as d:
        assert d[0].get_text("text") == orig_text_p1
        assert len(d[0].get_fonts(full=True)) == len(orig_fonts_p1)

    # Legacy TCVN3 replacement yields clean searchable & visually readable Unicode NFC text
    tcvn_pdf = make_legacy_vn_pdf(tmp_path / "tcvn3.pdf", encoding="TCVN3", num_pages=1)
    tcvn_out = tmp_path / "tcvn3_ocr.pdf"
    tcvn_sha = cs.sha256_file(tcvn_pdf)
    with pymupdf.open(str(tcvn_pdf)) as d:
        decoded_lines, _ = vn.extract_page_lines_decoded(d[0])

    legacy_entries = {
        1: {
            "schema_version": "1.0",
            "doc_sha256_16": tcvn_sha[:16],
            "profile": "balanced",
            "page_num": 1,
            "routing_mode": "legacy_vn",
            "legacy_encoding": "TCVN3",
            "width_pt": 595.0,
            "height_pt": 842.0,
            "rotation_deg": 0,
            "is_2up_spread": False,
            "lines": decoded_lines,
            "mean_confidence": 1.0,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        }
    }
    writer.write_searchable_pdf(tcvn_pdf, tcvn_out, legacy_entries)
    with pymupdf.open(str(tcvn_out)) as d:
        txt = d[0].get_text("text")
        assert unicodedata.is_normalized("NFC", txt)
        assert "Báo cáo tổng hợp" in txt
        assert "đánh giá" in txt
        # Born-digital legacy replacement must remain visually readable (non-white ink present)
        pix = d[0].get_pixmap(dpi=72, colorspace=pymupdf.csGRAY, alpha=False)
        assert any(b < 200 for b in pix.samples)


def test_t040_split_2up_preserves_visual_readability_on_portrait_legacy_vn_page(
    tmp_path: Path,
) -> None:
    """T040: Non-spread portrait legacy_vn pages inside --split-2up MUST use _write_mode_text_to_page
    so born-digital legacy pages remain visually readable (render_mode=0) AND NFC-searchable.
    """
    import _vn_text as vn
    from conftest import make_2up_spread_pdf, make_legacy_vn_pdf

    # Build a 2-page PDF: Page 1 = portrait born-digital TCVN3 legacy_vn, Page 2 = landscape 2-up scanned spread
    p_legacy = make_legacy_vn_pdf(tmp_path / "portrait_tcvn3.pdf", encoding="TCVN3", num_pages=1)
    p_spread = make_2up_spread_pdf(tmp_path / "spread_1.pdf", num_spreads=1, as_scanned=True)
    combined = tmp_path / "mixed_portrait_legacy_and_spread.pdf"
    out_pdf = tmp_path / "mixed_split_ocr.pdf"

    with pymupdf.open() as merged:
        with pymupdf.open(str(p_legacy)) as d1:
            merged.insert_pdf(d1)
        with pymupdf.open(str(p_spread)) as d2:
            merged.insert_pdf(d2)
        merged.save(str(combined), garbage=4, deflate=True)

    src_sha = cs.sha256_file(combined)
    with pymupdf.open(str(combined)) as d:
        decoded_lines, _ = vn.extract_page_lines_decoded(d[0])

    entries = {
        1: {
            "schema_version": "1.0",
            "doc_sha256_16": src_sha[:16],
            "profile": "balanced",
            "page_num": 1,
            "routing_mode": "legacy_vn",
            "legacy_encoding": "TCVN3",
            "width_pt": 595.0,
            "height_pt": 842.0,
            "rotation_deg": 0,
            "is_2up_spread": False,
            "lines": decoded_lines,
            "mean_confidence": 1.0,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        },
        2: {
            "schema_version": "1.0",
            "doc_sha256_16": src_sha[:16],
            "profile": "balanced",
            "page_num": 2,
            "routing_mode": "scanned_image",
            "legacy_encoding": None,
            "width_pt": 842.0,
            "height_pt": 595.0,
            "rotation_deg": 0,
            "is_2up_spread": True,
            "lines": [
                {
                    "bbox_pt": [70.0, 100.0, 260.0, 118.0],
                    "quad_pt": None,
                    "angle_deg": 0.0,
                    "text_nfc": "TRANG TRÁI TIẾNG VIỆT",
                    "confidence": 0.96,
                    "column_index": 1,
                },
                {
                    "bbox_pt": [470.0, 100.0, 660.0, 118.0],
                    "quad_pt": None,
                    "angle_deg": 0.0,
                    "text_nfc": "TRANG PHẢI TIẾNG VIỆT",
                    "confidence": 0.96,
                    "column_index": 2,
                },
            ],
            "mean_confidence": 0.96,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        },
    }

    res = writer.write_searchable_pdf(combined, out_pdf, entries, split_2up=True)
    assert res["geometry_mode"] == "split_2up"
    assert res["page_count_before"] == 2
    assert res["page_count_after"] == 3  # 1 portrait + 2 split halves

    with pymupdf.open(str(out_pdf)) as out_doc:
        assert out_doc.page_count == 3
        p0 = out_doc[0]
        txt = p0.get_text("text")
        assert "\u00a0" not in txt
        assert unicodedata.is_normalized("NFC", txt)
        assert "Báo cáo tổng hợp" in txt
        assert "đánh giá" in txt
        # Visual readability check: portrait legacy_vn page MUST render visible black ink (not blank white!)
        pix = p0.get_pixmap(dpi=72, colorspace=pymupdf.csGRAY, alpha=False)
        dark_pixels = sum(1 for b in pix.samples if b < 200)
        assert dark_pixels > 100, f"Expected visible text ink on portrait legacy_vn page, got {dark_pixels} dark pixels"
        assert "TRANG TRÁI TIẾNG VIỆT" in out_doc[1].get_text("text")
        assert "TRANG PHẢI TIẾNG VIỆT" in out_doc[2].get_text("text")


def _make_tilted_quad_and_bbox(
    cx: float,
    cy: float,
    length_pt: float,
    height_pt: float,
    angle_deg: float,
) -> tuple[list[list[float]], list[float]]:
    """Construct exact reading-order [tl, tr, br, bl] quad & axis-aligned bbox for CCW-positive angle_deg."""
    import math

    rad = math.radians(angle_deg)
    ux, uy = math.cos(rad), -math.sin(rad)
    vx, vy = math.sin(rad), math.cos(rad)
    tl = [round(cx - 0.5 * length_pt * ux - 0.5 * height_pt * vx, 2), round(cy - 0.5 * length_pt * uy - 0.5 * height_pt * vy, 2)]
    tr = [round(cx + 0.5 * length_pt * ux - 0.5 * height_pt * vx, 2), round(cy + 0.5 * length_pt * uy - 0.5 * height_pt * vy, 2)]
    br = [round(cx + 0.5 * length_pt * ux + 0.5 * height_pt * vx, 2), round(cy + 0.5 * length_pt * uy + 0.5 * height_pt * vy, 2)]
    bl = [round(cx - 0.5 * length_pt * ux + 0.5 * height_pt * vx, 2), round(cy - 0.5 * length_pt * uy + 0.5 * height_pt * vy, 2)]
    quad = [tl, tr, br, bl]
    xs = [p[0] for p in quad]
    ys = [p[1] for p in quad]
    bbox = [round(min(xs), 2), round(min(ys), 2), round(max(xs), 2), round(max(ys), 2)]
    return quad, bbox


def _make_tilted_bar_scanned_pdf(
    path: Path,
    quads: list[list[list[float]]],
    *,
    width: float = 595.0,
    height: float = 842.0,
    dpi: int = 150,
) -> Path:
    """Create a rasterized scanned PDF displaying solid dark tilted quads at exact PDF coordinates."""
    tmp_vec = pymupdf.open()
    vp = tmp_vec.new_page(width=width, height=height)
    for q in quads:
        tl, tr, br, bl = (pymupdf.Point(p[0], p[1]) for p in q)
        vp.draw_quad(pymupdf.Quad(tl, tr, bl, br), color=(0.05, 0.05, 0.05), fill=(0.05, 0.05, 0.05))
    pix = vp.get_pixmap(dpi=dpi, alpha=False)
    tmp_vec.close()

    scan_doc = pymupdf.open()
    sp = scan_doc.new_page(width=width, height=height)
    sp.insert_image(sp.rect, stream=pix.tobytes("png"))
    scan_doc.save(str(path), garbage=4, deflate=True)
    scan_doc.close()
    return path


@pytest.mark.parametrize("angle_deg", [-5.0, 5.0])
@pytest.mark.parametrize("include_quad", [True, False])
def test_t044_moderately_skewed_cw_and_ccw_lines_overlap_visible_quads(
    tmp_path: Path,
    angle_deg: float,
    include_quad: bool,
) -> None:
    """T044 (FR-005): Moderately skewed ~5° CW (-5.0) and ~5° CCW (+5.0) lines MUST place invisible
    Unicode NFC words tightly overlapping their visible tilted quad, both with and without quad_pt.
    """
    import math

    cx, cy, length_pt, height_pt = 300.0, 320.0, 300.0, 16.0
    quad, bbox = _make_tilted_quad_and_bbox(cx, cy, length_pt, height_pt, angle_deg)
    tag = f"{'ccw' if angle_deg > 0 else 'cw'}_{'quad' if include_quad else 'bbox'}"
    src_pdf = _make_tilted_bar_scanned_pdf(tmp_path / f"skew_{tag}.pdf", [quad], dpi=100)
    out_pdf = tmp_path / f"skew_{tag}_ocr.pdf"
    src_sha = cs.sha256_file(src_pdf)

    text_line = "Giáo trình tiếng Việt chuẩn xác"
    entries = {
        1: {
            "schema_version": "1.0",
            "doc_sha256_16": src_sha[:16],
            "profile": "balanced",
            "page_num": 1,
            "routing_mode": "scanned_image",
            "legacy_encoding": None,
            "width_pt": 595.0,
            "height_pt": 842.0,
            "rotation_deg": 0,
            "is_2up_spread": False,
            "lines": [
                {
                    "bbox_pt": bbox,
                    "quad_pt": quad if include_quad else None,
                    "angle_deg": angle_deg,
                    "text_nfc": text_line,
                    "confidence": 0.96,
                    "column_index": 0,
                }
            ],
            "mean_confidence": 0.96,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        }
    }

    writer.write_searchable_pdf(src_pdf, out_pdf, entries)

    rad = math.radians(angle_deg)
    ux, uy = math.cos(rad), -math.sin(rad)
    vx, vy = math.sin(rad), math.cos(rad)

    with pymupdf.open(str(out_pdf)) as doc:
        page = doc[0]
        full_text = page.get_text("text")
        assert "\u00a0" not in full_text
        assert unicodedata.is_normalized("NFC", full_text)

        words = sorted(page.get_text("words"), key=lambda w: w[0])
        assert [w[4] for w in words] == text_line.split()

        # Verify slope direction matches CW (down-right, dy > 0) vs CCW (up-right, dy < 0)
        first_cy = (words[0][1] + words[0][3]) * 0.5
        last_cy = (words[-1][1] + words[-1][3]) * 0.5
        if angle_deg < 0.0:
            assert last_cy - first_cy > 14.0, f"Expected CW down-right slope, got dy={last_cy - first_cy:.2f}"
        else:
            assert first_cy - last_cy > 14.0, f"Expected CCW up-right slope, got dy={last_cy - first_cy:.2f}"

        # Every extracted word center MUST sit tightly inside the visible tilted quad strip
        for wx0, wy0, wx1, wy1, token, *_ in words:
            wcx, wcy = (wx0 + wx1) * 0.5, (wy0 + wy1) * 0.5
            along = (wcx - cx) * ux + (wcy - cy) * uy
            perp = abs((wcx - cx) * vx + (wcy - cy) * vy)
            assert abs(along) <= (length_pt * 0.5) + 4.0, f"Word {token!r} escaped along axis: {along:.2f}"
            assert perp <= 3.0, f"Word {token!r} drifted off tilted baseline by {perp:.2f}pt (angle={angle_deg})"


@pytest.mark.parametrize("angle_deg", [-5.0, 5.0])
@pytest.mark.parametrize("include_quad", [True, False])
def test_t045_deskew_nonzero_cw_and_ccw_aligns_ink_and_extracted_words(
    tmp_path: Path,
    angle_deg: float,
    include_quad: bool,
) -> None:
    """T045 (FR-006): --deskew on a nonzero-skew (-5.0° CW and +5.0° CCW) page MUST straighten the
    visible raster ink horizontally around page center with 1:1 scale/offset AND place extracted
    Unicode NFC words directly on top of the straightened ink (with or without quad_pt).
    """
    cx_line, cy_line, length_pt, height_pt = 295.0, 240.0, 320.0, 18.0
    quad, bbox = _make_tilted_quad_and_bbox(cx_line, cy_line, length_pt, height_pt, angle_deg)
    tag = f"{'cw5' if angle_deg < 0 else 'ccw5'}_{'quad' if include_quad else 'bbox'}"
    src_pdf = _make_tilted_bar_scanned_pdf(tmp_path / f"deskew_{tag}.pdf", [quad], dpi=150)
    out_pdf = tmp_path / f"deskew_{tag}_ocr.pdf"
    src_sha = cs.sha256_file(src_pdf)

    text_line = "Tài liệu tiếng Việt đã căn thẳng"
    entries = {
        1: {
            "schema_version": "1.0",
            "doc_sha256_16": src_sha[:16],
            "profile": "balanced",
            "page_num": 1,
            "routing_mode": "scanned_image",
            "legacy_encoding": None,
            "width_pt": 595.0,
            "height_pt": 842.0,
            "rotation_deg": 0,
            "is_2up_spread": False,
            "lines": [
                {
                    "bbox_pt": bbox,
                    "quad_pt": quad if include_quad else None,
                    "angle_deg": angle_deg,
                    "text_nfc": text_line,
                    "confidence": 0.97,
                    "column_index": 0,
                }
            ],
            "mean_confidence": 0.97,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        }
    }

    res = writer.write_searchable_pdf(src_pdf, out_pdf, entries, deskew=True)
    assert res["geometry_mode"] == "deskew"
    assert res["page_count_before"] == 1
    assert res["page_count_after"] == 1

    # Compute exact expected straightened bbox from centered rotation Matrix(angle_deg)
    page_cx, page_cy = 595.0 * 0.5, 842.0 * 0.5
    m_rot = (
        pymupdf.Matrix(1, 0, 0, 1, -page_cx, -page_cy)
        * pymupdf.Matrix(angle_deg)
        * pymupdf.Matrix(1, 0, 0, 1, page_cx, page_cy)
    )
    exp_pts = [pymupdf.Point(p[0], p[1]) * m_rot for p in quad]
    exp_x0 = min(p.x for p in exp_pts)
    exp_y0 = min(p.y for p in exp_pts)
    exp_x1 = max(p.x for p in exp_pts)
    exp_y1 = max(p.y for p in exp_pts)
    exp_cy = (exp_y0 + exp_y1) * 0.5

    with pymupdf.open(str(out_pdf)) as doc:
        page = doc[0]
        assert abs(page.rect.width - 595.0) < 0.5
        assert abs(page.rect.height - 842.0) < 0.5

        # 1. Measure straightened raster ink at 72 DPI (1 px == 1 pt)
        pix = page.get_pixmap(dpi=72, colorspace=pymupdf.csGRAY, alpha=False)
        samples = pix.samples
        pw = pix.width
        dark_xs: list[int] = []
        dark_ys: list[int] = []
        left_ys: list[int] = []
        right_ys: list[int] = []
        left_band_max = exp_x0 + 90.0
        right_band_min = exp_x1 - 90.0
        for y in range(pix.height):
            row_off = y * pw
            for x in range(pw):
                if samples[row_off + x] < 128:
                    dark_xs.append(x)
                    dark_ys.append(y)
                    if x <= left_band_max:
                        left_ys.append(y)
                    if x >= right_band_min:
                        right_ys.append(y)

        assert dark_xs and left_ys and right_ys, "Expected visible straightened dark ink band"
        ink_x0, ink_x1 = min(dark_xs), max(dark_xs)
        ink_y0, ink_y1 = min(dark_ys), max(dark_ys)
        left_mean_y = sum(left_ys) / len(left_ys)
        right_mean_y = sum(right_ys) / len(right_ys)

        # Ink MUST be horizontal (previously tilted by ~28pt end-to-end!)
        assert abs(right_mean_y - left_mean_y) <= 1.5, (
            f"Deskewed ink is still tilted: left_y={left_mean_y:.2f}, right_y={right_mean_y:.2f}"
        )
        # Ink MUST match 1:1 centered rotation bbox (zero scale drift / zero offset shift)
        assert abs(ink_x0 - exp_x0) <= 2.5
        assert abs(ink_x1 - exp_x1) <= 2.5
        assert abs(ink_y0 - exp_y0) <= 2.5
        assert abs(ink_y1 - exp_y1) <= 2.5

        # 2. Extracted Unicode NFC words MUST be horizontal and directly overlap the straightened ink
        txt = page.get_text("text")
        assert "\u00a0" not in txt
        assert unicodedata.is_normalized("NFC", txt)

        words = sorted(page.get_text("words"), key=lambda w: w[0])
        assert [w[4] for w in words] == text_line.split()
        first_w_cy = (words[0][1] + words[0][3]) * 0.5
        last_w_cy = (words[-1][1] + words[-1][3]) * 0.5
        assert abs(last_w_cy - first_w_cy) <= 1.5

        for wx0, wy0, wx1, wy1, token, *_ in words:
            wcx = (wx0 + wx1) * 0.5
            wcy = (wy0 + wy1) * 0.5
            assert exp_x0 - 3.0 <= wcx <= exp_x1 + 3.0, f"Word {token!r} x-center {wcx:.2f} outside ink [{exp_x0:.2f}, {exp_x1:.2f}]"
            assert abs(wcy - exp_cy) <= 3.0, f"Word {token!r} y-center {wcy:.2f} drifted from ink y={exp_cy:.2f}"


def test_t047_split_2up_skewed_quad_aligns_words_on_both_left_and_right_pages(
    tmp_path: Path,
) -> None:
    """T047 (FR-006): --split-2up on a skewed (angle_deg=-5.0, non-null quad_pt) 2-up spread MUST
    rigidly translate right-half quad_pt vertices by (-half_w, 0.0) so both left and right split
    pages extract aligned Unicode NFC words overlapping their respective visible tilted quads.
    """
    import copy
    import math

    spread_w, spread_h = 842.0, 595.0
    half_w = spread_w * 0.5
    angle_deg = -5.0
    length_pt, height_pt = 260.0, 16.0

    cx_left, cy_left = 210.0, 220.0
    cx_right_spread, cy_right = half_w + 210.0, 310.0
    left_quad, left_bbox = _make_tilted_quad_and_bbox(cx_left, cy_left, length_pt, height_pt, angle_deg)
    right_quad, right_bbox = _make_tilted_quad_and_bbox(
        cx_right_spread, cy_right, length_pt, height_pt, angle_deg
    )

    src_pdf = _make_tilted_bar_scanned_pdf(
        tmp_path / "skew_2up_spread.pdf",
        [left_quad, right_quad],
        width=spread_w,
        height=spread_h,
        dpi=120,
    )
    out_pdf = tmp_path / "skew_2up_spread_split_ocr.pdf"
    src_sha = cs.sha256_file(src_pdf)

    left_text = "Trang trái nghiêng chuẩn tiếng Việt"
    right_text = "Trang phải nghiêng giữ chuẩn dấu ắ ự"
    right_quad_snapshot = copy.deepcopy(right_quad)

    entries = {
        1: {
            "schema_version": "1.0",
            "doc_sha256_16": src_sha[:16],
            "profile": "balanced",
            "page_num": 1,
            "routing_mode": "scanned_image",
            "legacy_encoding": None,
            "width_pt": spread_w,
            "height_pt": spread_h,
            "rotation_deg": 0,
            "is_2up_spread": True,
            "lines": [
                {
                    "bbox_pt": left_bbox,
                    "quad_pt": left_quad,
                    "angle_deg": angle_deg,
                    "text_nfc": left_text,
                    "confidence": 0.96,
                    "column_index": 1,
                },
                {
                    "bbox_pt": right_bbox,
                    "quad_pt": right_quad,
                    "angle_deg": angle_deg,
                    "text_nfc": right_text,
                    "confidence": 0.96,
                    "column_index": 2,
                },
            ],
            "mean_confidence": 0.96,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        }
    }

    res = writer.write_searchable_pdf(src_pdf, out_pdf, entries, split_2up=True)
    assert res["geometry_mode"] == "split_2up"
    assert res["page_count_before"] == 1
    assert res["page_count_after"] == 2
    # Must not mutate caller's original quad_pt in place
    assert entries[1]["lines"][1]["quad_pt"] == right_quad_snapshot

    rad = math.radians(angle_deg)
    ux, uy = math.cos(rad), -math.sin(rad)
    vx, vy = math.sin(rad), math.cos(rad)

    expected_pages = [
        (0, left_text, cx_left, cy_left, "left"),
        (1, right_text, cx_right_spread - half_w, cy_right, "right"),
    ]
    with pymupdf.open(str(out_pdf)) as doc:
        assert doc.page_count == 2
        for p_idx, expected_text, exp_cx, exp_cy, side in expected_pages:
            page = doc[p_idx]
            assert abs(page.rect.width - half_w) < 0.5
            assert abs(page.rect.height - spread_h) < 0.5

            full_text = page.get_text("text")
            assert "\u00a0" not in full_text
            assert unicodedata.is_normalized("NFC", full_text)

            words = sorted(page.get_text("words"), key=lambda w: w[0])
            assert [w[4] for w in words] == expected_text.split(), (
                f"{side} split page extracted unexpected words: {words!r}"
            )

            # Confirm CW (-5.0°) down-right slope preserved on both halves
            first_cy = (words[0][1] + words[0][3]) * 0.5
            last_cy = (words[-1][1] + words[-1][3]) * 0.5
            assert last_cy - first_cy > 10.0, (
                f"{side} split page lost CW slope: dy={last_cy - first_cy:.2f}"
            )

            # Confirm every extracted word lies inside split page bounds & overlaps visible tilted bar
            for wx0, wy0, wx1, wy1, token, *_ in words:
                assert 0.0 <= wx0 and wx1 <= half_w, (
                    f"{side} word {token!r} escaped split page width [0, {half_w}]: [{wx0:.2f}, {wx1:.2f}]"
                )
                wcx, wcy = (wx0 + wx1) * 0.5, (wy0 + wy1) * 0.5
                along = (wcx - exp_cx) * ux + (wcy - exp_cy) * uy
                perp = abs((wcx - exp_cx) * vx + (wcy - exp_cy) * vy)
                assert abs(along) <= (length_pt * 0.5) + 4.0, (
                    f"{side} word {token!r} escaped along axis: {along:.2f}"
                )
                assert perp <= 3.0, (
                    f"{side} word {token!r} drifted off tilted baseline by {perp:.2f}pt"
                )


def test_us1_windows_font_priority_and_nfc_semicolon_roundtrip_self_test(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T006 (FR-002, FR-003, SC-002): Auto-discovery MUST prioritize NFC/punctuation-safe Windows
    fonts ahead of arial.ttf/tahoma.ttf/times.ttf, pass cached semicolon/NFC round-trip self-test
    (zero U+037E and zero U+00A0), and reject failing explicit VPDF_FONT_PATH with ValueError.
    """
    import inspect
    import sys

    # Verify Windows candidate order directly inside resolve_vietnamese_font_path source
    src = inspect.getsource(writer.resolve_vietnamese_font_path)
    idx_segoe = src.find('"segoeui.ttf"')
    idx_calibri = src.find('"calibri.ttf"')
    idx_consola = src.find('"consola.ttf"')
    idx_arial = src.find('"arial.ttf"')
    idx_tahoma = src.find('"tahoma.ttf"')
    idx_times = src.find('"times.ttf"')
    assert min(idx_segoe, idx_calibri, idx_consola) > 0
    assert idx_segoe < idx_calibri < idx_consola < idx_arial < idx_tahoma < idx_times

    # Resolved font MUST pass round-trip self-test cleanly (including semicolon ';' vs U+037E and NFC)
    resolved = writer.resolve_vietnamese_font_path()
    passed, reason = writer._font_passes_nfc_cmap_self_test(resolved)
    assert passed is True, f"Resolved font failed self-test: {resolved} -> {reason}"
    assert reason == ""

    # Confirm lru_cache is active on _font_passes_nfc_cmap_self_test
    assert hasattr(writer._font_passes_nfc_cmap_self_test, "cache_info")
    ci_before = writer._font_passes_nfc_cmap_self_test.cache_info()
    assert writer._font_passes_nfc_cmap_self_test(resolved) == (True, "")
    ci_after = writer._font_passes_nfc_cmap_self_test.cache_info()
    assert ci_after.hits == ci_before.hits + 1

    # On Windows where arial.ttf maps ';' -> U+037E, verify self-test catches it and explicit VPDF_FONT_PATH rejects it
    if sys.platform == "win32":
        arial_path = Path(r"C:\Windows\Fonts\arial.ttf")
        if arial_path.is_file():
            ok_arial, reason_arial = writer._font_passes_nfc_cmap_self_test(str(arial_path))
            if not ok_arial:
                assert reason_arial
                assert Path(resolved).name.lower() not in ("arial.ttf", "tahoma.ttf", "times.ttf")
                monkeypatch.setenv("VPDF_FONT_PATH", str(arial_path))
                with pytest.raises(ValueError) as exc_info:
                    writer.resolve_vietnamese_font_path()
                assert "VPDF_FONT_PATH" in str(exc_info.value)

    # Full embed/extract round-trip check with ASCII punctuation & Vietnamese stacked diacritics
    doc = pymupdf.open()
    page = doc.new_page(width=595.0, height=200.0)
    sample = "Tiếng Việt ắ ặ ể ỗ ự đ ; : , . - ( ) / 0123"
    writer.embed_invisible_text_lines(
        page,
        [{"bbox_pt": [40.0, 60.0, 520.0, 78.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": sample}],
        font_path=resolved,
    )
    extracted = page.get_text("text")
    doc.close()
    assert unicodedata.is_normalized("NFC", extracted)
    assert ";" in extracted
    assert "\u037e" not in extracted
    assert "\u00a0" not in extracted
    assert "Tiếng Việt" in extracted
    assert "ắ ặ ể ỗ ự đ" in extracted


def test_us2_strip_page_text_removes_over_700pt_oob_spans_preserving_pixels(tmp_path: Path) -> None:
    """T012 (FR-004, SC-003): Full-extent redaction MUST eliminate 100% of hidden and visible
    text spans overflowing > 700 pt outside page bounds while keeping raster pixels 100% identical.
    """
    from conftest import _render_text_to_png_bytes, _write_unicode_lines

    pdf_path = tmp_path / "oob_750pt.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=595.0, height=842.0)
    png = _render_text_to_png_bytes(
        [(72.0, 100.0, "Nội dung ảnh scan gốc cần giữ nguyên vẹn", 12.0)],
        width=595.0,
        height=842.0,
        dpi=96,
        accent_box=(380.0, 80.0, 510.0, 170.0),
        accent_color=(0.85, 0.12, 0.12),
    )
    page.insert_image(page.rect, stream=png)
    # Place hidden and visible spans far outside every edge (> 700 pt overflow)
    _write_unicode_lines(
        page,
        [
            (72.0, 100.0, "CHỮ CŨ TRONG TRANG", 12.0),
            (72.0, 1590.0, "CHỮ ẨN TRÀN DƯỚI 748 ĐIỂM", 12.0),
            (72.0, -720.0, "CHỮ ẨN TRÀN TRÊN 720 ĐIỂM", 12.0),
            (1320.0, 200.0, "CHỮ HIỂN THỊ TRÀN PHẢI 725 ĐIỂM", 12.0),
            (-710.0, 200.0, "CHỮ HIỂN THỊ TRÀN TRÁI 710 ĐIỂM", 12.0),
        ],
        render_mode=3,
    )
    _write_unicode_lines(
        page,
        [(72.0, 1610.0, "VISIBLE OOB OVER 760 PT", 12.0)],
        render_mode=0,
    )
    doc.save(str(pdf_path), garbage=4, deflate=True)
    doc.close()

    with pymupdf.open(str(pdf_path)) as doc:
        page = doc[0]
        pix_before = page.get_pixmap(dpi=96, alpha=False)
        bytes_before = pix_before.samples
        raw_before = page.get_text("text", clip=pymupdf.INFINITE_RECT())
        assert "TRÀN DƯỚI 748 ĐIỂM" in raw_before
        assert "VISIBLE OOB OVER 760 PT" in raw_before

        writer.strip_page_text_preserving_images(page)

        raw_after = page.get_text("text", clip=pymupdf.INFINITE_RECT())
        assert raw_after.strip() == "", f"Residual text remained after full-extent strip: {raw_after!r}"
        dict_after = page.get_text("dict", clip=pymupdf.INFINITE_RECT())
        remaining_spans = [
            sp.get("text", "")
            for b in dict_after.get("blocks", [])
            if b.get("type") == 0
            for ln in b.get("lines", [])
            for sp in ln.get("spans", [])
            if sp.get("text", "").strip()
        ]
        assert remaining_spans == [], f"Residual spans remained: {remaining_spans!r}"

        pix_after = page.get_pixmap(dpi=96, alpha=False)
        assert pix_after.samples == bytes_before, "Raster scan pixels changed during full-extent fill=False strip!"


_VIETNAMESE_134_LETTERS = (
    "àÀảẢãÃáÁạẠăĂằẰẳẲẵẴắẮặẶâÂầẦẩẨẫẪấẤậẬ"
    "đĐ"
    "èÈẻẺẽẼéÉẹẸêÊềỀểỂễỄếẾệỆ"
    "ìÌỉỈĩĨíÍịỊ"
    "òÒỏỎõÕóÓọỌôÔồỒổỔỗỖốỐộỘơƠờỜởỞỡỠớỚợỢ"
    "ùÙủỦũŨúÚụỤưƯừỪửỬữỮứỨựỰ"
    "ỳỲỷỶỹỸýÝỵỴ"
)
_ASCII_94_PRINTABLE = "".join(chr(cp) for cp in range(0x21, 0x7F))


def test_us1_v130_two_column_pdf_reading_order_and_first_line_indent_blocks(
    tmp_path: Path,
) -> None:
    """T005 (FR-001, FR-002): 2-column Searchable PDF MUST emit Column 1 before Column 2
    (0 cross-column interleaving) and split first-line-indented paragraphs (e.g. 'Sinh thái:')
    with 0 pt extra vertical gap into independent BT...ET text blocks.
    """
    pdf_path = make_scanned_pdf(tmp_path / "two_col_v130.pdf", page_texts=[["Trang 2 cột mẫu"]], dpi=72)
    out_path = tmp_path / "two_col_v130_ocr.pdf"
    src_sha = cs.sha256_file(pdf_path)

    # Interleaved raw lines (all initially column_index=0) across left [40..275] & right [315..550]
    raw_lines = [
        {"bbox_pt": [40.0, 120.0, 275.0, 132.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "Cột trái đoạn một dòng một dài đủ biên phải", "confidence": 0.96, "column_index": 0},
        {"bbox_pt": [315.0, 120.0, 550.0, 132.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "Cột phải đoạn một dòng một bắt đầu sau", "confidence": 0.96, "column_index": 0},
        # >= 88% fill terminal line (width 235, ends at 272 -> fill = 232/235 = 0.987)
        {"bbox_pt": [40.0, 136.0, 272.0, 148.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "kết thúc câu hoàn chỉnh sát lề phải cột trái.", "confidence": 0.96, "column_index": 0},
        {"bbox_pt": [315.0, 136.0, 548.0, 148.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "nội dung cột phải tiếp tục dòng thứ hai.", "confidence": 0.96, "column_index": 0},
        # Identical gap_y = 4.0 pt (0 pt extra vertical gap!), marked ONLY by first-line indent (x0=54 vs 40)
        {"bbox_pt": [54.0, 152.0, 275.0, 164.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "Sinh thái: Cây mọc hoang ở vùng núi cao", "confidence": 0.96, "column_index": 0},
        {"bbox_pt": [315.0, 152.0, 535.0, 164.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "Cột phải kết thúc ở cuối cột bên phải.", "confidence": 0.96, "column_index": 0},
        {"bbox_pt": [40.0, 168.0, 220.0, 180.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "và ra hoa vào mùa hè hàng năm.", "confidence": 0.96, "column_index": 0},
    ]

    entries = {
        1: {
            "schema_version": "1.0",
            "doc_sha256_16": src_sha[:16],
            "profile": "accurate",
            "page_num": 1,
            "routing_mode": "scanned_image",
            "legacy_encoding": None,
            "width_pt": 595.0,
            "height_pt": 842.0,
            "rotation_deg": 0,
            "is_2up_spread": False,
            "lines": raw_lines,
            "mean_confidence": 0.96,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        }
    }

    writer.write_searchable_pdf(pdf_path, out_path, entries)
    with pymupdf.open(str(out_path)) as doc:
        page = doc[0]
        extracted = page.get_text("text")
        assert extracted.index("mùa hè hàng năm.") < extracted.index("Cột phải đoạn một"), (
            f"2-column text interleaved horizontally:\n{extracted}"
        )

        # Verify BT...ET streams split first-line-indented 'Sinh thái:' into a separate block/stream
        stream_bytes = page.read_contents().decode("latin-1", errors="ignore")
        bt_count = stream_bytes.count("\nBT\n") + (1 if stream_bytes.startswith("BT\n") else 0)
        assert bt_count >= 3, f"Expected >= 3 independent BT...ET blocks (2 left paragraphs + 1 right), got {bt_count}"

        blocks = [b[4].strip() for b in page.get_text("blocks") if b[6] == 0 and b[4].strip()]
        idx_para1 = next(i for i, t in enumerate(blocks) if "sát lề phải cột trái." in t)
        idx_sinhthai = next(i for i, t in enumerate(blocks) if "Sinh thái:" in t)
        idx_right = next(i for i, t in enumerate(blocks) if "Cột phải đoạn một" in t)
        assert idx_para1 < idx_sinhthai < idx_right, f"Unexpected block segmentation: {blocks!r}"
        assert "Sinh thái:" not in blocks[idx_para1]


def test_us1_v130_two_stage_hybrid_228_char_roundtrip_and_arial_rejection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T005 (FR-003): Hybrid Base-14 helv + Vietnamese TrueType MUST round-trip all 94 printable ASCII
    chars and all 134 Vietnamese NFC letters 1:1 with zero CMap leaks, while Stage A still rejects
    broken legacy arial.ttf when passed via VPDF_FONT_PATH.
    """
    import sys

    assert len(_ASCII_94_PRINTABLE) == 94
    assert len(_VIETNAMESE_134_LETTERS) == 134

    resolved = writer.resolve_vietnamese_font_path()
    ok, reason = writer._font_passes_nfc_cmap_self_test(resolved)
    assert ok is True, f"Two-stage self-test failed for {resolved}: {reason}"

    if sys.platform == "win32":
        arial_path = Path(r"C:\Windows\Fonts\arial.ttf")
        if arial_path.is_file():
            ok_arial, _ = writer._font_passes_nfc_cmap_self_test(str(arial_path))
            if not ok_arial:
                monkeypatch.setenv("VPDF_FONT_PATH", str(arial_path))
                with pytest.raises(ValueError, match="VPDF_FONT_PATH"):
                    writer.resolve_vietnamese_font_path()
                monkeypatch.delenv("VPDF_FONT_PATH", raising=False)

    doc = pymupdf.open()
    page = doc.new_page(width=700.0, height=300.0)
    probe_lines = [
        {"bbox_pt": [20.0, 40.0, 660.0, 56.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": _ASCII_94_PRINTABLE[:47]},
        {"bbox_pt": [20.0, 70.0, 660.0, 86.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": _ASCII_94_PRINTABLE[47:]},
        {"bbox_pt": [20.0, 100.0, 660.0, 116.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": _VIETNAMESE_134_LETTERS[:67]},
        {"bbox_pt": [20.0, 130.0, 660.0, 146.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": _VIETNAMESE_134_LETTERS[67:]},
        {"bbox_pt": [20.0, 165.0, 660.0, 181.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "(4-5 đôi); (Ảnh số 765); 5-7mm; 15-20mm."},
    ]
    writer.embed_invisible_text_lines(page, probe_lines, font_path=resolved)
    extracted = page.get_text("text")
    doc.close()

    assert unicodedata.is_normalized("NFC", extracted)
    for bad_ch in ("\ufd3e", "\ufd3f", "\u2010", "\u2011", "\u00ad", "\u037e", "\u00a0"):
        assert bad_ch not in extracted, f"CMap corruption character U+{ord(bad_ch):04X} leaked into PDF text"

    extracted_nospace = "".join(extracted.split())
    for ch in _ASCII_94_PRINTABLE:
        assert ch in extracted_nospace, f"ASCII char {ch!r} (0x{ord(ch):02X}) lost in PDF round-trip"
    for ch in _VIETNAMESE_134_LETTERS:
        assert ch in extracted_nospace, f"Vietnamese char {ch!r} (U+{ord(ch):04X}) lost in PDF round-trip"
    assert "(4-5 đôi); (Ảnh số 765); 5-7mm; 15-20mm." in extracted


def test_us1_v130_single_space_justified_placement_and_ink_hit(tmp_path: Path) -> None:
    """T005 / T025 (FR-004, SC-002): Independently rasterized full-width justified Vietnamese lines
    (distributing true uncapped raw_gap from x0 to x1, including realistic sparse lines whose raw_gap
    exceeds sp_w + 0.44 * fs by 1–3 pt, plus a separate ultra-sparse line) MUST extract 0 duplicate
    spaces ('  ') and 0 U+00A0 while keeping >= 98% word-to-ink alignment hit rate non-circularly.
    """
    import _verifier as verifier

    pw, ph = 595.0, 842.0
    resolved = writer.resolve_vietnamese_font_path()
    render_font = pymupdf.Font(fontfile=resolved)
    ascii_font = pymupdf.Font("helv")

    # Normalize the independent renderer's printed font size to realistic proportional book width
    # across Windows (segoeui.ttf) and Linux CI (DejaVuSans.ttf) without calling writer helpers.
    fs_line = 14.0
    probe_ascii = "Cay go nho cao khoang nam met thang"
    metric_ratio = ascii_font.text_length(probe_ascii, fontsize=fs_line) / max(
        1.0, render_font.text_length(probe_ascii, fontsize=fs_line)
    )
    fs_render_base = max(0.75 * fs_line, min(1.08 * fs_line, fs_line * metric_ratio))

    def _render_independent_justified_page_png(
        line_specs: list[tuple[str, list[float]]],
        *,
        width: float,
        height: float,
        dpi: int = 120,
    ) -> bytes:
        """Independently typeset full-width justified lines directly with pymupdf.TextWriter
        (render_mode=0, black ink on white) using exact uncapped raw_gap = (w_t - w_words) / (k - 1).
        """
        vec = pymupdf.open()
        vp = vec.new_page(width=width, height=height)
        vp.draw_rect(vp.rect, color=None, fill=(1.0, 1.0, 1.0))
        tw = pymupdf.TextWriter(vp.rect)
        for txt, bbox in line_specs:
            words = txt.split()
            x0, y0, x1, y1 = bbox
            w_t = x1 - x0
            h = y1 - y0
            fs = min(fs_render_base, h * 1.08)
            word_widths = [render_font.text_length(w, fontsize=fs) for w in words]
            w_words = sum(word_widths)
            k = len(words)
            if k > 1 and (w_words + (k - 1) * 0.25 * fs) > w_t:
                scale = w_t / (w_words + (k - 1) * 0.25 * fs)
                fs = max(1.0, fs * scale)
                word_widths = [render_font.text_length(w, fontsize=fs) for w in words]
                w_words = sum(word_widths)
            raw_gap = (w_t - w_words) / (k - 1) if k > 1 else 0.0
            baseline_y = y1 - 0.15 * h
            cur_x = x0
            for idx, (w, w_len) in enumerate(zip(words, word_widths)):
                tw.append((cur_x, baseline_y), w, font=render_font, fontsize=fs)
                if idx < k - 1:
                    cur_x += w_len + raw_gap
        tw.write_text(vp, render_mode=0, color=(0.0, 0.0, 0.0))
        png_bytes = vp.get_pixmap(dpi=dpi, alpha=False).tobytes("png")
        vec.close()
        return png_bytes

    # Build 10 realistic justified Vietnamese lines across [x0..x1] with explicit target excess
    # over cap = sp_w + 0.44 * fs: 6 typical justified lines (<= cap) + 4 moderately sparse
    # justified lines where true uncapped raw_gap exceeds cap by 1.3–2.5 pt (exercising the cap!).
    sp_w = ascii_font.text_length(" ", fontsize=fs_line)
    cap_gap = sp_w + 0.44 * fs_line

    raw_spec_inputs: list[tuple[str, float, float]] = [
        ("Cây gỗ nhỏ cao khoảng năm mét thẳng", 80.0, -2.5),
        ("Lá mọc cách hình bầu dục nhọn đều", 104.0, -2.0),
        ("Đài hoa có năm thùy nhỏ màu trắng", 128.0, -1.8),
        ("Tràng hợp thành ống ngắn đều quanh", 152.0, -1.5),
        ("Nhụy ngắn hơn cánh hoa rất rõ ràng", 176.0, -1.0),
        ("Quả mọng hình cầu nhỏ màu đỏ thẫm", 200.0, -0.5),
        ("Hạt nhiều góc cạnh màu nâu", 224.0, 1.3),
        ("Sinh thái rừng núi phương bắc", 248.0, 1.7),
        ("Ra hoa tháng tư khoảng sáu", 272.0, 2.1),
        ("Cành non mang lông thưa mịn", 296.0, 2.5),
    ]

    sample_lines: list[tuple[str, list[float]]] = []
    capped_lines_verified = 0
    for txt, y0, excess_over_cap in raw_spec_inputs:
        words = txt.split()
        k = len(words)
        w_words_hybrid = sum(writer._hybrid_word_length(w, ascii_font, render_font, fs_line) for w in words)
        target_raw_gap = cap_gap + excess_over_cap
        w_t = w_words_hybrid + (k - 1) * target_raw_gap
        x0 = 50.0
        x1 = round(x0 + w_t, 2)
        sample_lines.append((txt, [x0, y0, x1, y0 + fs_line]))

        hybrid_raw_gap = (x1 - x0 - w_words_hybrid) / (k - 1)
        if excess_over_cap > 0.0:
            assert 1.0 <= (hybrid_raw_gap - cap_gap) <= 3.0, (
                f"Line {txt!r} expected raw_gap excess in [1, 3] pt, got {hybrid_raw_gap - cap_gap:.2f} pt"
            )
            capped_lines_verified += 1
    assert capped_lines_verified == 4

    # Separate ultra-sparse justified line on Page 2 (raw_gap >> cap) verified for 0 "  " extraction
    ultra_sparse_lines: list[tuple[str, list[float]]] = [
        ("Bốn từ rất thưa", [50.0, 120.0, 260.0, 134.0]),
    ]
    sparse_words = ultra_sparse_lines[0][0].split()
    sparse_w_words = sum(render_font.text_length(w, fontsize=fs_render_base) for w in sparse_words)
    assert ((210.0 - sparse_w_words) / (len(sparse_words) - 1)) > cap_gap + 15.0

    png_page1 = _render_independent_justified_page_png(sample_lines, width=pw, height=ph, dpi=120)
    png_page2 = _render_independent_justified_page_png(ultra_sparse_lines, width=pw, height=ph, dpi=120)

    scan_pdf = tmp_path / "justified_scan.pdf"
    out_pdf = tmp_path / "justified_scan_ocr.pdf"
    with pymupdf.open() as d:
        p1 = d.new_page(width=pw, height=ph)
        p1.insert_image(p1.rect, stream=png_page1)
        p2 = d.new_page(width=pw, height=ph)
        p2.insert_image(p2.rect, stream=png_page2)
        d.save(str(scan_pdf), garbage=4, deflate=True)

    src_sha = cs.sha256_file(scan_pdf)
    entries = {
        1: {
            "schema_version": "1.0",
            "doc_sha256_16": src_sha[:16],
            "profile": "accurate",
            "page_num": 1,
            "routing_mode": "scanned_image",
            "legacy_encoding": None,
            "width_pt": pw,
            "height_pt": ph,
            "rotation_deg": 0,
            "is_2up_spread": False,
            "lines": [
                {
                    "bbox_pt": bbox,
                    "quad_pt": None,
                    "angle_deg": 0.0,
                    "text_nfc": txt,
                    "confidence": 0.98,
                    "column_index": 0,
                }
                for txt, bbox in sample_lines
            ],
            "mean_confidence": 0.98,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        },
        2: {
            "schema_version": "1.0",
            "doc_sha256_16": src_sha[:16],
            "profile": "accurate",
            "page_num": 2,
            "routing_mode": "scanned_image",
            "legacy_encoding": None,
            "width_pt": pw,
            "height_pt": ph,
            "rotation_deg": 0,
            "is_2up_spread": False,
            "lines": [
                {
                    "bbox_pt": bbox,
                    "quad_pt": None,
                    "angle_deg": 0.0,
                    "text_nfc": txt,
                    "confidence": 0.98,
                    "column_index": 0,
                }
                for txt, bbox in ultra_sparse_lines
            ],
            "mean_confidence": 0.98,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        },
    }
    writer.write_searchable_pdf(scan_pdf, out_pdf, entries, font_path=resolved)

    with pymupdf.open(str(out_pdf)) as doc:
        # Page 1: realistic full-width justified lines (including 1–3 pt excess over cap)
        page1 = doc[0]
        extracted1 = page1.get_text("text")
        assert "  " not in extracted1, f"Duplicate space found in justified extraction:\n{extracted1!r}"
        assert "\u00a0" not in extracted1
        assert unicodedata.is_normalized("NFC", extracted1)
        for txt, _bbox in sample_lines:
            assert txt in extracted1

        words1 = page1.get_text("words", clip=pymupdf.INFINITE_RECT())
        # Non-circularity check: confirm raster ink on the sparsest Page 1 line (y=296..310)
        # reaches flush to x1 (uncapped), while the writer's rightmost placed word stops left of x1 (capped).
        gray72 = page1.get_pixmap(dpi=72, colorspace=pymupdf.csGRAY, alpha=False)
        last_x0, last_y0, last_x1, last_y1 = sample_lines[-1][1]
        dark_xs = [
            x
            for y in range(int(last_y0), int(last_y1) + 2)
            for x in range(int(last_x0), gray72.width)
            if gray72.samples[y * gray72.width + x] < 200
        ]
        assert dark_xs and abs(max(dark_xs) - last_x1) <= 4.0, (
            f"Expected uncapped justified raster ink reaching x1={last_x1:.1f}, got max_x={max(dark_xs) if dark_xs else None}"
        )
        last_line_words = [w for w in words1 if w[1] >= last_y0 - 4.0]
        assert max(w[2] for w in last_line_words) <= last_x1 - 5.0, (
            "Expected capped writer placement to sit noticeably left of uncapped x1"
        )

        hits, eligible = verifier._page_words_core_ink_stats(page1, words1)
        assert eligible >= 60
        assert (hits / eligible) >= 0.98, (
            f"Expected >= 98% ink hit against independently justified ink, got {hits}/{eligible} ({hits/eligible:.4f})"
        )

        # Page 2: ultra-sparse justified line MUST extract with 0 duplicate spaces & 0 NBSP
        page2 = doc[1]
        extracted2 = page2.get_text("text")
        assert "  " not in extracted2, f"Duplicate space found in ultra-sparse extraction:\n{extracted2!r}"
        assert "\u00a0" not in extracted2
        assert unicodedata.is_normalized("NFC", extracted2)
        assert "Bốn từ rất thưa" in extracted2


def test_us1_v130_legacy_cache_export_repair_in_pdf_layer_writer(tmp_path: Path) -> None:
    """T005 (FR-006): Writing a PDF from legacy cache lines repairs CMap leaks, double spaces,
    'nhuy' -> 'nhụy', '(ánh số N)' -> '(Ảnh số N)', and 2-column reading order automatically.
    """
    pdf_path = make_scanned_pdf(tmp_path / "legacy_repair.pdf", page_texts=[["Trang mẫu"]], dpi=72)
    out_path = tmp_path / "legacy_repair_ocr.pdf"
    src_sha = cs.sha256_file(pdf_path)

    legacy_lines = [
        {"bbox_pt": [40.0, 120.0, 270.0, 132.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "Gân bên ﴾4‐5 đôi﴿  nhuy ngắn.", "confidence": 0.95, "column_index": 0},
        {"bbox_pt": [310.0, 120.0, 540.0, 132.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "Cột phải Ma trá Wight  5-7mm.", "confidence": 0.95, "column_index": 0},
        {"bbox_pt": [40.0, 138.0, 270.0, 150.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "Xem hình ﴾ánh số 765﴿ ; chuỳ vẩy.", "confidence": 0.95, "column_index": 0},
        {"bbox_pt": [310.0, 138.0, 540.0, 150.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "Cột phải thoái hoá  15-20mm.", "confidence": 0.95, "column_index": 0},
    ]
    entries = {
        1: {
            "schema_version": "1.0",
            "doc_sha256_16": src_sha[:16],
            "profile": "accurate",
            "page_num": 1,
            "routing_mode": "scanned_image",
            "legacy_encoding": None,
            "width_pt": 595.0,
            "height_pt": 842.0,
            "rotation_deg": 0,
            "is_2up_spread": False,
            "lines": legacy_lines,
            "mean_confidence": 0.95,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        }
    }
    writer.write_searchable_pdf(pdf_path, out_path, entries)
    with pymupdf.open(str(out_path)) as doc:
        extracted = doc[0].get_text("text")
        assert "(4-5 đôi)" in extracted
        assert "nhụy ngắn." in extracted
        assert "(Ảnh số 765); chuỳ vẩy." in extracted
        assert "Ma trá Wight 5-7mm." in extracted
        assert "thoái hoá 15-20mm." in extracted
        assert "  " not in extracted
        for leak in ("\ufd3e", "\ufd3f", "\u2010", "\u037e", "\u00a0"):
            assert leak not in extracted
        assert extracted.index("(Ảnh số 765)") < extracted.index("Cột phải Ma trá")


def test_t022_structural_headings_at_body_size_flush_isolated_bt_et_blocks(
    tmp_path: Path,
) -> None:
    """T022 (FR-002 / data-model.md §1): Structural headings at body size (CHƯƠNG, MỤC,
    1.2 ..., 1.2.1 ...) and >= 1.18 * median_h headings with 0 pt extra vertical gap MUST
    flush into isolated BT...ET text blocks via shared vn.heading_level() without merging
    into adjacent body paragraphs, while ordinary multi-line body paragraphs stay merged.
    """
    import re
    import _markdown_exporter as md_exp
    import _vn_text as vn

    # Verify centralized heading_level in _vn_text shared with _markdown_exporter
    assert hasattr(vn, "heading_level")
    assert md_exp._heading_level is vn.heading_level
    assert vn.heading_level("CHƯƠNG 1: ĐẠI CƯƠNG THỰC VẬT HỌC", 12.0, 12.0) == 1
    assert vn.heading_level("MỤC 1.2: HÌNH THÁI CƠ QUAN SINH DƯỠNG", 12.0, 12.0) == 2
    assert vn.heading_level("1.2 Phân loại thực vật", 12.0, 12.0) == 2
    assert vn.heading_level("1.2.1 Chi Maesa", 12.0, 12.0) == 3
    assert vn.heading_level("Tổng quan sinh học thực vật", 14.5, 12.0) == 2
    assert vn.heading_level("Đoạn văn bình thường ở cỡ chữ thân bài", 12.0, 12.0) == 0

    pdf_path = make_scanned_pdf(tmp_path / "headings_body_size.pdf", page_texts=[["Trang tiêu đề"]], dpi=72)
    out_path = tmp_path / "headings_body_size_ocr.pdf"
    src_sha = cs.sha256_file(pdf_path)

    # All body/heading lines share 12.0 pt height (except one 14.5 pt = 1.21x heading) and 3.0 pt
    # uniform vertical spacing (0 pt extra gap) with full-width non-terminal preceding lines so
    # ONLY structural heading detection can isolate the headings into dedicated BT...ET blocks.
    lines = [
        {"bbox_pt": [40.0, 100.0, 540.0, 112.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "Đoạn văn mở đầu trước tiêu đề chương kéo dài sát lề phải trang", "confidence": 0.96, "column_index": 0},
        {"bbox_pt": [40.0, 115.0, 320.0, 127.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "CHƯƠNG 1: ĐẠI CƯƠNG THỰC VẬT HỌC", "confidence": 0.96, "column_index": 0},
        {"bbox_pt": [40.0, 130.0, 540.0, 142.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "Nội dung trình bày ngay sau chương một kéo dài sát lề phải trang", "confidence": 0.96, "column_index": 0},
        {"bbox_pt": [40.0, 145.0, 340.0, 157.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "MỤC 1.2: HÌNH THÁI CƠ QUAN SINH DƯỠNG", "confidence": 0.96, "column_index": 0},
        {"bbox_pt": [40.0, 160.0, 540.0, 172.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "Chi tiết mô tả lá và thân kéo dài tới sát biên phải của trang", "confidence": 0.96, "column_index": 0},
        {"bbox_pt": [40.0, 175.0, 290.0, 187.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "1.2 Phân loại thực vật", "confidence": 0.96, "column_index": 0},
        {"bbox_pt": [40.0, 190.0, 260.0, 202.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "1.2.1 Chi Maesa", "confidence": 0.96, "column_index": 0},
        {"bbox_pt": [40.0, 205.0, 540.0, 217.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "Loài cây gỗ nhỏ phân bố rộng khắp các vùng núi phía bắc và", "confidence": 0.96, "column_index": 0},
        {"bbox_pt": [40.0, 220.0, 540.0, 232.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "ra hoa kết quả ổn định vào mùa hè hằng năm trên núi cao", "confidence": 0.96, "column_index": 0},
        {"bbox_pt": [40.0, 235.0, 310.0, 249.5], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "Tổng quan sinh học thực vật", "confidence": 0.96, "column_index": 0},
        {"bbox_pt": [40.0, 252.5, 520.0, 264.5], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "Mô tả chi tiết tiếp nối ngay sau tiêu đề cỡ lớn hơn.", "confidence": 0.96, "column_index": 0},
    ]
    entries = {
        1: {
            "schema_version": "1.0",
            "doc_sha256_16": src_sha[:16],
            "profile": "accurate",
            "page_num": 1,
            "routing_mode": "scanned_image",
            "legacy_encoding": None,
            "width_pt": 595.0,
            "height_pt": 842.0,
            "rotation_deg": 0,
            "is_2up_spread": False,
            "lines": lines,
            "mean_confidence": 0.96,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        }
    }

    writer.write_searchable_pdf(pdf_path, out_path, entries)
    with pymupdf.open(str(out_path)) as doc:
        page = doc[0]
        stream_text = page.read_contents().decode("latin-1", errors="ignore")
        bt_blocks = re.findall(r"(?:^|\n)BT\n(.*?)\nET(?:\n|$)", stream_text, flags=re.DOTALL)
        # Expected 10 isolated BT...ET blocks:
        # [0]=body1, [1]=CHƯƠNG 1, [2]=body2, [3]=MỤC 1.2, [4]=body3, [5]=1.2, [6]=1.2.1,
        # [7]=body4+body5 (merged 2-line paragraph), [8]=1.21x heading, [9]=body6
        assert len(bt_blocks) == 10, f"Expected 10 BT...ET blocks, got {len(bt_blocks)}"

        # Verify distinct baseline Y coordinates inside each BT...ET stream:
        # every heading block MUST contain exactly 1 baseline Y, while the 2-line body paragraph
        # at index 7 MUST contain 2 distinct baseline Y values.
        tm_y_re = re.compile(r"[-+]?\d+(?:\.\d+)?\s+([-+]?\d+(?:\.\d+)?)\s+Tm\b")
        y_counts = [len({round(float(y), 1) for y in tm_y_re.findall(blk)}) for blk in bt_blocks]
        assert y_counts == [1, 1, 1, 1, 1, 1, 1, 2, 1, 1], f"Unexpected lines per BT...ET block: {y_counts}"

        extracted = page.get_text("text")
        assert "CHƯƠNG 1: ĐẠI CƯƠNG THỰC VẬT HỌC" in extracted
        assert "MỤC 1.2: HÌNH THÁI CƠ QUAN SINH DƯỠNG" in extracted
        assert "1.2 Phân loại thực vật" in extracted
        assert "1.2.1 Chi Maesa" in extracted
        assert "Tổng quan sinh học thực vật" in extracted





