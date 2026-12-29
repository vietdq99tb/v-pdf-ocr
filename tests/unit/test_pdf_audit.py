"""Unit tests for scripts/_pdf_audit.py (T005)."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

import _pdf_audit as audit
from conftest import (
    make_2up_spread_pdf,
    make_clean_unicode_pdf,
    make_encrypted_pdf,
    make_hybrid_12_pdf,
    make_scanned_pdf,
    make_signed_pdf,
    validate_against_schema,
)


def test_parse_page_spec_valid_and_invalid() -> None:
    assert audit.parse_page_spec(None, 5) == [1, 2, 3, 4, 5]
    assert audit.parse_page_spec("1-3,5,2", 10) == [1, 2, 3, 5]
    assert audit.parse_page_spec("-3,9-", 10) == [1, 2, 3, 9, 10]

    for bad in ("", " ", "-", "5-2", "0", "1,,3", "1-2-3", "99"):
        with pytest.raises(ValueError):
            audit.parse_page_spec(bad, 10)


@pytest.mark.parametrize("layer", ["catalog_perms", "acroform", "widget", "byterange", "all"])
def test_three_layer_signature_detection(tmp_path: Path, layer: str) -> None:
    signed_pdf = make_signed_pdf(tmp_path / f"signed_{layer}.pdf", layer=layer)
    with pymupdf.open(str(signed_pdf)) as doc:
        sig = audit.audit_signatures(doc)
    validate_against_schema(sig, "SignatureAudit")
    assert sig["has_signature"] is True
    if layer == "catalog_perms":
        assert sig["catalog_perms_sig"] is True
    elif layer == "acroform":
        assert sig["acroform_sig_count"] >= 1
    elif layer == "widget":
        assert 1 in sig["widget_sig_pages"]
    elif layer == "byterange":
        assert sig["byterange_sig_detected"] is True
    else:
        assert sig["catalog_perms_sig"] is True
        assert sig["acroform_sig_count"] >= 1
        assert 1 in sig["widget_sig_pages"]
        assert sig["byterange_sig_detected"] is True


def test_encryption_audit_and_password_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_vpdf_env: dict[str, Path]
) -> None:
    enc_pdf = make_encrypted_pdf(
        tmp_path / "locked.pdf", user_pw="MatKhau2026!", allow_modify=False
    )
    # Missing password must raise PdfAuthError
    with pytest.raises(audit.PdfAuthError):
        audit.probe_pdf(enc_pdf)

    # Wrong password must raise PdfAuthError
    monkeypatch.setenv("VPDF_PASSWORD", "wrong-pw")
    with pytest.raises(audit.PdfAuthError):
        audit.probe_pdf(enc_pdf, password_env="VPDF_PASSWORD")

    # Correct password succeeds, never leaks secret, marks MODIFY_RESTRICTED
    monkeypatch.setenv("VPDF_PASSWORD", "MatKhau2026!")
    report = audit.probe_pdf(enc_pdf, password_env="VPDF_PASSWORD")
    validate_against_schema(report, "ProbeReport")
    assert report["encryption_audit"]["is_encrypted"] is True
    assert report["encryption_audit"]["needs_password"] is False
    assert report["encryption_audit"]["password_supplied"] is True
    assert report["encryption_audit"]["can_modify"] is False
    assert report["one_shot_eligible"] is False
    assert "MODIFY_RESTRICTED" in report["consent_gate_reasons"]
    assert "MatKhau2026!" not in str(report)


def test_hybrid_12_page_routing_and_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_vpdf_env: dict[str, Path]
) -> None:
    monkeypatch.setenv("VPDF_OCR_MOCK_BACKEND", "1")
    hybrid_pdf = make_hybrid_12_pdf(tmp_path / "hybrid_12.pdf")
    report = audit.probe_pdf(hybrid_pdf)
    validate_against_schema(report, "ProbeReport")

    summary = report["routing_summary"]
    assert report["page_count"] == 12
    assert summary["clean_unicode"] == 3
    assert summary["legacy_vn"] == 3
    assert summary["scanned_image"] == 3
    assert summary["corrupt_prior_ocr"] == 3
    assert summary["ocr_pages_total"] == 6
    assert report["one_shot_eligible"] is True
    assert report["consent_gate_reasons"] == []


def test_2up_spread_detection_and_bracketed_path_safety(
    bracketed_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolated_vpdf_env: dict[str, Path],
) -> None:
    monkeypatch.setenv("VPDF_OCR_MOCK_BACKEND", "1")
    pdf_path = make_2up_spread_pdf(
        bracketed_workspace / "Sách [2-up] Tiếng Việt.pdf", num_spreads=4, as_scanned=False
    )
    report = audit.probe_pdf(pdf_path)
    validate_against_schema(report, "ProbeReport")
    assert report["spread_2up_detected"] is True
    assert report["spread_2up_pages"] == [1, 2, 3, 4]
    assert "[Skill]" in report["source_path"]


def test_one_shot_gate_blocks_over_30_ocr_pages_and_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_vpdf_env: dict[str, Path]
) -> None:
    monkeypatch.setenv("VPDF_OCR_MOCK_BACKEND", "1")
    scan35 = make_scanned_pdf(
        tmp_path / "scan35.pdf",
        page_texts=[[f"Trang số {i} có nội dung tiếng Việt."] for i in range(1, 36)],
        dpi=72,
    )
    report = audit.probe_pdf(scan35)
    validate_against_schema(report, "ProbeReport")
    assert report["cache_status"]["uncached_ocr_pages"] == 35
    assert report["one_shot_eligible"] is False
    assert "HEAVY_OCR_OVER_30_PAGES" in report["consent_gate_reasons"]

    clean_pdf = make_clean_unicode_pdf(tmp_path / "short.pdf")
    report_in_place = audit.probe_pdf(clean_pdf, in_place=True)
    assert report_in_place["one_shot_eligible"] is False
    assert "IN_PLACE_REQUESTED" in report_in_place["consent_gate_reasons"]


def test_us3_adaptive_render_dpi_area_eta_single_pass_probe_and_sig_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_vpdf_env: dict[str, Path]
) -> None:
    """T017 (FR-007, FR-008, FR-009, SC-005):
    - Standard A4 keeps full 200/280 DPI
    - Oversize 1576x2050 pt (1 px = 1 pt) renders with >= 3x fewer pixels than fixed 200/280 DPI
    - Area-aware estimate_runtime scales proportionally relative to A4 (clamped [0.5, 10.0])
    - probe_pdf calls extract_page_lines_decoded strictly ONCE per page and skips portrait 2-up line sweeps
    - 3-layer /Sig detection retains 100% parity even with image/font xrefs present
    """
    import _vn_text as vn

    monkeypatch.setenv("VPDF_OCR_MOCK_BACKEND", "1")
    monkeypatch.setenv("VPDF_MOCK_CUDA", "1")

    # 1. A4 retains full baseline DPI
    assert audit.compute_effective_render_dpi(595.0, 842.0, "balanced") == 200
    assert audit.compute_effective_render_dpi(595.0, 842.0, "accurate") == 280

    # 2. Oversize 1576x2050 pt (1 px = 1 pt) reduces pixel count >= 3x
    for prof, base_dpi in (("balanced", 200), ("accurate", 280)):
        eff_native = audit.compute_effective_render_dpi(1576.0, 2050.0, prof, native_img_dpi=72.0)
        eff_edge = audit.compute_effective_render_dpi(1576.0, 2050.0, prof, native_img_dpi=None)
        assert 96 <= eff_native <= eff_edge < base_dpi
        naive_px = (1576.0 * base_dpi / 72.0) * (2050.0 * base_dpi / 72.0)
        opt_px_native = (1576.0 * eff_native / 72.0) * (2050.0 * eff_native / 72.0)
        opt_px_edge = (1576.0 * eff_edge / 72.0) * (2050.0 * eff_edge / 72.0)
        assert (naive_px / opt_px_native) >= 3.0
        assert (naive_px / opt_px_edge) >= 3.0

    # 3. Synthetic oversize 1576x2050 pt 1 px = 1 pt scanned PDF -> native DPI ~ 72 & area-aware ETA > A4
    oversize_pdf = make_scanned_pdf(
        tmp_path / "oversize_1576x2050.pdf",
        page_texts=[["Trang sách khổ lớn 1 px = 1 pt"]],
        page_size=(1576.0, 2050.0),
        dpi=72,
    )
    a4_pdf = make_scanned_pdf(
        tmp_path / "standard_a4.pdf",
        page_texts=[["Trang sách khổ A4 chuẩn"]],
        page_size=(595.0, 842.0),
        dpi=150,
    )
    with pymupdf.open(str(oversize_pdf)) as d:
        native_dpi = audit.get_dominant_scan_native_dpi(d[0])
        assert native_dpi is not None and 70.0 <= native_dpi <= 74.0

    rep_a4 = audit.probe_pdf(a4_pdf, profile="accurate")
    rep_ov = audit.probe_pdf(oversize_pdf, profile="accurate")
    validate_against_schema(rep_a4, "ProbeReport")
    validate_against_schema(rep_ov, "ProbeReport")
    assert rep_ov["estimates"]["seconds_per_ocr_page"] > rep_a4["estimates"]["seconds_per_ocr_page"]

    # Area ratio clamping [0.5, 15.0]
    r_base = audit.estimate_runtime(10, "balanced", {"cuda_available": True}, area_multiplier=1.0)
    r_small = audit.estimate_runtime(10, "balanced", {"cuda_available": True}, area_multiplier=0.1)
    r_huge = audit.estimate_runtime(10, "balanced", {"cuda_available": True}, area_multiplier=50.0)
    assert r_small["seconds_per_ocr_page"] == pytest.approx(r_base["seconds_per_ocr_page"] * 0.5, rel=1e-2)
    assert r_huge["seconds_per_ocr_page"] == pytest.approx(r_base["seconds_per_ocr_page"] * 15.0, rel=1e-2)

    # 4. Single-pass probe: extract_page_lines_decoded called strictly ONCE per page (not twice!)
    clean_pdf = make_clean_unicode_pdf(
        tmp_path / "single_pass_clean.pdf",
        pages_text=[["Trang 1 unicode sạch"], ["Trang 2 unicode sạch"], ["Trang 3 unicode sạch"]],
    )
    orig_extract = vn.extract_page_lines_decoded
    call_count = {"n": 0}

    def _counting_extract(page: pymupdf.Page):
        call_count["n"] += 1
        return orig_extract(page)

    monkeypatch.setattr(vn, "extract_page_lines_decoded", _counting_extract)
    rep_sp = audit.probe_pdf(clean_pdf)
    assert rep_sp["page_count"] == 3
    assert call_count["n"] == 3, f"Expected single-pass (3 calls), got {call_count['n']} calls"

    # Portrait pages MUST return False for 2-up without calling line sweep
    with pymupdf.open(str(clean_pdf)) as d:
        assert audit.detect_2up_candidate(d[0], lines=[]) is False

    # 5. Fast audit_signatures preserves /Sig detection even on scanned PDFs containing image & font xrefs
    sig_pdf = make_signed_pdf(tmp_path / "signed_with_img.pdf", layer="byterange")
    with pymupdf.open(str(sig_pdf)) as d:
        sig_res = audit.audit_signatures(d)
        assert sig_res["has_signature"] is True
        assert sig_res["byterange_sig_detected"] is True


def test_us1_v120_bookwide_prior_ocr_signal_a_signal_b_cache_and_hybrid_immunity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_vpdf_env: dict[str, Path]
) -> None:
    """T007 (FR-002, FR-003, FR-004, SC-001, SC-002, SC-004):
    - Signal A (overflow contagion): 5% overflowing (>=5 pages, >=2%) and >=10% on small books
      promote 100% of invisible-OCR full-image target pages to corrupt_prior_ocr (0 Signal B raster cost)
    - Signal B (stratified <=12-page 96 DPI sample): catches 0%-overflow books via B1 (<0.65 ink hit on >=20 words)
      and B2 (median internal horizontal line overhang > max(18.0, 0.015 * page_w_pt))
    - Invalidates stale clean_unicode/legacy_vn cache hits while preserving scanned_image/corrupt_prior_ocr hits
    - Leaves well-aligned Searchable PDFs, full-bleed born-digital PDFs, and born-digital pages in hybrid PDFs
      strictly untouched as clean_unicode.
    """
    import _cache_store as cs
    from conftest import _render_text_to_png_bytes, _write_unicode_lines

    monkeypatch.setenv("VPDF_OCR_MOCK_BACKEND", "1")
    pw, ph = 595.0, 842.0

    # Reusable aligned raster page with crisp dark Vietnamese lines at y=100..260, x=72..340
    ink_lines_spec = [
        (72.0, 100.0 + i * 24.0, f"Dòng văn bản mực in chuẩn số {i + 1} tiếng Việt ắ ặ ể ỗ ự đ", 12.0)
        for i in range(6)
    ]
    aligned_png = _render_text_to_png_bytes(ink_lines_spec, width=pw, height=ph, dpi=96)

    # 1. Signal A (large-book branch: 5 overflowing / 100 = 5% >= 2% and count == 5 >= 5)
    sig_a_100 = tmp_path / "signal_a_5pct_100p.pdf"
    with pymupdf.open() as doc:
        for i in range(100):
            page = doc.new_page(width=pw, height=ph)
            page.insert_image(page.rect, stream=aligned_png)
            if i < 5:
                # Overflowing invisible OCR page
                _write_unicode_lines(
                    page,
                    [
                        (72.0, 100.0, "Dòng bình thường nằm trong khung", 12.0),
                        (72.0, 1450.0, "Dòng tràn biên xa hơn sáu trăm điểm", 12.0),
                    ],
                    render_mode=3,
                )
            else:
                # Remaining 95% stay strictly inside margins
                _write_unicode_lines(page, ink_lines_spec[:2], render_mode=3)
        doc.save(str(sig_a_100), garbage=4, deflate=True)

    # Ensure Signal A triggers with ZERO page.get_pixmap calls (0 Signal B raster cost)
    pixmap_calls = {"n": 0}
    orig_get_pixmap = pymupdf.Page.get_pixmap

    def _counting_pixmap(self: pymupdf.Page, *args: object, **kwargs: object) -> object:
        pixmap_calls["n"] += 1
        return orig_get_pixmap(self, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(pymupdf.Page, "get_pixmap", _counting_pixmap)
        rep_a100 = audit.probe_pdf(sig_a_100)
    validate_against_schema(rep_a100, "ProbeReport")
    assert pixmap_calls["n"] == 0, f"Signal A should skip Signal B rasterization, got {pixmap_calls['n']} pixmaps"
    assert rep_a100["prior_ocr_misaligned_layer"] is True
    assert rep_a100["routing_summary"]["corrupt_prior_ocr"] == 100
    assert rep_a100["routing_summary"]["clean_unicode"] == 0
    assert rep_a100["cache_status"]["uncached_ocr_pages"] == 100
    assert "HEAVY_OCR_OVER_30_PAGES" in rep_a100["consent_gate_reasons"]

    # 2. Signal A (small-book branch: 1 overflowing / 10 = 10% >= 10%) + cache invalidation vs resume hits
    sig_a_10 = tmp_path / "signal_a_small_10p.pdf"
    with pymupdf.open() as doc:
        for i in range(10):
            page = doc.new_page(width=pw, height=ph)
            page.insert_image(page.rect, stream=aligned_png)
            if i == 0:
                _write_unicode_lines(
                    page,
                    [(72.0, 100.0, "Dòng đầu tiên", 12.0), (72.0, 1100.0, "Dòng tràn biên", 12.0)],
                    render_mode=3,
                )
            else:
                _write_unicode_lines(page, ink_lines_spec[:2], render_mode=3)
        doc.save(str(sig_a_10), garbage=4, deflate=True)

    sha16_a10 = cs.sha256_file(sig_a_10)[:16]
    cdir_a10 = cs.get_doc_cache_dir(sha16_a10, "balanced", create=True)
    for pnum, rmode in ((2, "clean_unicode"), (3, "legacy_vn"), (4, "corrupt_prior_ocr"), (5, "scanned_image")):
        cs.save_page_cache_entry(
            cdir_a10,
            {
                "schema_version": "1.0",
                "doc_sha256_16": sha16_a10,
                "profile": "balanced",
                "page_num": pnum,
                "routing_mode": rmode,
                "legacy_encoding": "TCVN3" if rmode == "legacy_vn" else None,
                "width_pt": pw,
                "height_pt": ph,
                "rotation_deg": 0,
                "is_2up_spread": False,
                "lines": [],
                "mean_confidence": 0.95,
                "complexity_flags": [],
                "vision_override": None,
                "updated_at_utc": cs.utc_now_iso(),
            },
        )

    rep_a10 = audit.probe_pdf(sig_a_10)
    validate_against_schema(rep_a10, "ProbeReport")
    assert rep_a10["prior_ocr_misaligned_layer"] is True
    assert rep_a10["routing_summary"]["corrupt_prior_ocr"] == 10
    by_p = {p["page_num"]: p for p in rep_a10["pages"]}
    assert by_p[2]["cached"] is False  # stale clean_unicode invalidated
    assert by_p[3]["cached"] is False  # stale legacy_vn invalidated
    assert by_p[4]["cached"] is True   # corrupt_prior_ocr resume hit preserved
    assert by_p[5]["cached"] is True   # scanned_image resume hit preserved
    assert rep_a10["cache_status"]["cached_pages"] == 2
    assert rep_a10["cache_status"]["uncached_ocr_pages"] == 8

    # 3. Signal B1 (0% overflow, >= 20 words placed over white bottom half -> ink hit < 0.65)
    sig_b1 = tmp_path / "signal_b1_shifted_words.pdf"
    with pymupdf.open() as doc:
        for _ in range(4):
            page = doc.new_page(width=pw, height=ph)
            page.insert_image(page.rect, stream=aligned_png)
            shifted_24_words = [
                (72.0, 560.0, "Một hai ba bốn năm sáu bảy tám chín mười mười một mười hai", 12.0),
                (72.0, 590.0, "Văn bản ẩn đặt lệch hoàn toàn xuống nửa dưới trắng sạch không có mực", 12.0),
            ]
            _write_unicode_lines(page, shifted_24_words, render_mode=3)
        doc.save(str(sig_b1), garbage=4, deflate=True)

    rep_b1 = audit.probe_pdf(sig_b1)
    validate_against_schema(rep_b1, "ProbeReport")
    assert rep_b1["prior_ocr_misaligned_layer"] is True
    assert rep_b1["routing_summary"]["corrupt_prior_ocr"] == 4
    assert rep_b1["routing_summary"]["clean_unicode"] == 0

    # 4. Signal B2 (0% overflow, high word ink-hit, but horizontal lines stretched/shifted with > 25pt overhang)
    # Ink spans x=72..245 at y=100..220; invisible lines cover x=72..440 (trailing ~195pt white overhang >> 18pt)
    short_ink_spec = [
        (72.0, 100.0 + i * 24.0, f"Dòng mực ngắn {i + 1} tiếng Việt", 12.0)
        for i in range(5)
    ]
    short_ink_png = _render_text_to_png_bytes(short_ink_spec, width=pw, height=ph, dpi=96)
    sig_b2 = tmp_path / "signal_b2_line_overhang.pdf"
    with pymupdf.open() as doc:
        for _ in range(4):
            page = doc.new_page(width=pw, height=ph)
            page.insert_image(page.rect, stream=short_ink_png)
            # Each line starts on ink (x=72) so many words hit ink, yet line box extends far right into white margin
            stretched_lines = [
                (72.0, 100.0 + i * 24.0, f"Dòng mực ngắn {i + 1} tiếng Việt kéo dài vượt biên mực rất nhiều", 12.0)
                for i in range(5)
            ]
            _write_unicode_lines(page, stretched_lines, render_mode=3)
        doc.save(str(sig_b2), garbage=4, deflate=True)

    rep_b2 = audit.probe_pdf(sig_b2)
    validate_against_schema(rep_b2, "ProbeReport")
    assert rep_b2["prior_ocr_misaligned_layer"] is True
    assert rep_b2["routing_summary"]["corrupt_prior_ocr"] == 4
    assert rep_b2["routing_summary"]["clean_unicode"] == 0

    # 5. Well-aligned Searchable PDF (20 pages) -> Signal B caps at <= 12 renders & keeps 100% clean_unicode
    aligned_20 = tmp_path / "aligned_searchable_20p.pdf"
    with pymupdf.open() as doc:
        for _ in range(20):
            page = doc.new_page(width=pw, height=ph)
            page.insert_image(page.rect, stream=aligned_png)
            _write_unicode_lines(page, ink_lines_spec, render_mode=3)
        doc.save(str(aligned_20), garbage=4, deflate=True)

    pixmap_calls["n"] = 0
    with monkeypatch.context() as mp:
        mp.setattr(pymupdf.Page, "get_pixmap", _counting_pixmap)
        rep_al20 = audit.probe_pdf(aligned_20)
    validate_against_schema(rep_al20, "ProbeReport")
    assert pixmap_calls["n"] <= 12, f"Signal B exceeded 12-page cap: rendered {pixmap_calls['n']} pages"
    assert rep_al20["prior_ocr_misaligned_layer"] is False
    assert rep_al20["routing_summary"]["clean_unicode"] == 20
    assert rep_al20["routing_summary"]["corrupt_prior_ocr"] == 0

    # 6. Born-digital visible text over >=85% full-bleed background image -> 0% false positives
    full_bleed_vis = tmp_path / "full_bleed_born_digital.pdf"
    with pymupdf.open() as doc:
        for i in range(3):
            page = doc.new_page(width=pw, height=ph)
            page.insert_image(page.rect, stream=aligned_png)
            # Visible text placed in bottom area (not over the top ink) — MUST still stay clean_unicode!
            _write_unicode_lines(
                page,
                [(72.0, 620.0, f"Trang bìa kỹ thuật số số {i + 1} hiển thị trực tiếp trên nền ảnh", 14.0)],
                render_mode=0,
            )
        doc.save(str(full_bleed_vis), garbage=4, deflate=True)

    rep_fb = audit.probe_pdf(full_bleed_vis)
    validate_against_schema(rep_fb, "ProbeReport")
    assert rep_fb["prior_ocr_misaligned_layer"] is False
    assert rep_fb["routing_summary"]["clean_unicode"] == 3
    assert rep_fb["routing_summary"]["corrupt_prior_ocr"] == 0

    # 7. Hybrid PDF: 2 born-digital front-matter pages + 4 misaligned invisible-OCR scan body pages
    #    ONLY the 4 scan body pages are promoted; born-digital front-matter stays clean_unicode!
    hybrid_mis = tmp_path / "hybrid_frontmatter_plus_misaligned_scans.pdf"
    with pymupdf.open() as doc:
        # Page 1: standard born-digital TOC
        p1 = doc.new_page(width=pw, height=ph)
        _write_unicode_lines(p1, [(72.0, 90.0, "MỤC LỤC GỐC ĐIỆN TỬ CHUẨN UNICODE", 15.0)], render_mode=0)
        # Page 2: born-digital cover with visible text over >=85% full-bleed image
        p2 = doc.new_page(width=pw, height=ph)
        p2.insert_image(p2.rect, stream=aligned_png)
        _write_unicode_lines(p2, [(72.0, 640.0, "TRANG BÌA HIỂN THỊ TRÊN ẢNH NỀN", 14.0)], render_mode=0)
        # Pages 3-6: misaligned invisible prior-OCR scanned chapters (1 overflowing + 3 internally shifted)
        for j in range(4):
            pg = doc.new_page(width=pw, height=ph)
            pg.insert_image(pg.rect, stream=aligned_png)
            if j == 0:
                _write_unicode_lines(
                    pg,
                    [(72.0, 100.0, "Chương quét tràn khung", 12.0), (72.0, 1300.0, "Tràn dưới", 12.0)],
                    render_mode=3,
                )
            else:
                _write_unicode_lines(pg, [(72.0, 600.0, "Chữ ẩn đặt lệch trên vùng trắng", 12.0)], render_mode=3)
        doc.save(str(hybrid_mis), garbage=4, deflate=True)

    rep_hyb = audit.probe_pdf(hybrid_mis)
    validate_against_schema(rep_hyb, "ProbeReport")
    assert rep_hyb["prior_ocr_misaligned_layer"] is True
    assert rep_hyb["routing_summary"]["clean_unicode"] == 2
    assert rep_hyb["routing_summary"]["corrupt_prior_ocr"] == 4
    hyb_modes = {p["page_num"]: p["routing_mode"] for p in rep_hyb["pages"]}
    assert hyb_modes[1] == "clean_unicode"
    assert hyb_modes[2] == "clean_unicode"
    assert all(hyb_modes[k] == "corrupt_prior_ocr" for k in (3, 4, 5, 6))

    # 8. Explicit --force-ocr overrides routing directly with prior_ocr_misaligned_layer == False
    rep_forced = audit.probe_pdf(sig_a_10, force_ocr=True)
    validate_against_schema(rep_forced, "ProbeReport")
    assert rep_forced["force_ocr"] is True
    assert rep_forced["prior_ocr_misaligned_layer"] is False
    assert rep_forced["routing_summary"]["corrupt_prior_ocr"] == 10


def test_us3_v120_cuda_device_label_and_dense_line_eta_calibration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_vpdf_env: dict[str, Path]
) -> None:
    """T015 (FR-008, SC-006): estimate_runtime() and probe_pdf() emit device=='cuda' (never 'cuda_fp16')
    when CUDA is available, and apply bounded line_density_multiplier = clamp(avg_prior_lines / 45.0, 1.0, 2.5)
    inside overall [0.5, 15.0] clamp on dense >45-line/page books.
    """
    from conftest import _render_text_to_png_bytes, _write_unicode_lines

    # 1. Direct estimate_runtime() device label & bounded line_density_multiplier checks
    est_cuda = audit.estimate_runtime(10, "balanced", {"cuda_available": True})
    est_cpu = audit.estimate_runtime(10, "balanced", {"cuda_available": False})
    assert est_cuda["device"] == "cuda"
    assert est_cuda["device"] != "cuda_fp16"
    assert est_cpu["device"] == "cpu"

    est_dense_2x = audit.estimate_runtime(
        10, "balanced", {"cuda_available": True}, area_multiplier=1.0, line_density_multiplier=2.0
    )
    assert est_dense_2x["seconds_per_ocr_page"] == pytest.approx(
        est_cuda["seconds_per_ocr_page"] * 2.0, rel=1e-2
    )
    assert est_dense_2x["estimated_total_seconds"] == pytest.approx(
        est_dense_2x["seconds_per_ocr_page"] * 10.0, rel=1e-2
    )

    # line_density_multiplier clamped to [1.0, 2.5]; combined clamped to [0.5, 15.0]
    est_ld_low = audit.estimate_runtime(
        10, "balanced", {"cuda_available": True}, area_multiplier=1.0, line_density_multiplier=0.2
    )
    est_ld_cap = audit.estimate_runtime(
        10, "balanced", {"cuda_available": True}, area_multiplier=1.0, line_density_multiplier=5.0
    )
    est_comb_cap = audit.estimate_runtime(
        10, "balanced", {"cuda_available": True}, area_multiplier=10.0, line_density_multiplier=2.5
    )
    assert est_ld_low["seconds_per_ocr_page"] == pytest.approx(est_cuda["seconds_per_ocr_page"], rel=1e-2)
    assert est_ld_cap["seconds_per_ocr_page"] == pytest.approx(est_cuda["seconds_per_ocr_page"] * 2.5, rel=1e-2)
    assert est_comb_cap["seconds_per_ocr_page"] == pytest.approx(est_cuda["seconds_per_ocr_page"] * 15.0, rel=1e-2)

    # 2. End-to-end probe_pdf() comparison: normal (<=45 lines/page) vs dense (~90 lines/page) equal-A4 books
    monkeypatch.setenv("VPDF_OCR_MOCK_BACKEND", "1")
    monkeypatch.setenv("VPDF_MOCK_CUDA", "1")
    pw, ph = 595.0, 842.0
    scan_png = _render_text_to_png_bytes(
        [(72.0, 80.0, "Nội dung ảnh quét A4 kiểm định ETA", 12.0)],
        width=pw,
        height=ph,
        dpi=200,
    )

    normal_pdf = tmp_path / "eta_normal_20lines.pdf"
    dense_pdf = tmp_path / "eta_dense_90lines.pdf"
    with pymupdf.open() as doc_n, pymupdf.open() as doc_d:
        for _ in range(2):
            pn = doc_n.new_page(width=pw, height=ph)
            pn.insert_image(pn.rect, stream=scan_png)
            _write_unicode_lines(
                pn,
                [(72.0, 1200.0 + i * 12.0, f"Dòng thường số {i + 1}", 8.0) for i in range(20)],
                render_mode=3,
            )

            pd = doc_d.new_page(width=pw, height=ph)
            pd.insert_image(pd.rect, stream=scan_png)
            # 90 lines/page (2x the 45-line baseline -> line_density_multiplier == 2.0)
            _write_unicode_lines(
                pd,
                [(72.0, 1200.0 + i * 10.0, f"Dòng dày đặc số {i + 1}", 7.0) for i in range(90)],
                render_mode=3,
            )
        doc_n.save(str(normal_pdf), garbage=4, deflate=True)
        doc_d.save(str(dense_pdf), garbage=4, deflate=True)

    rep_n = audit.probe_pdf(normal_pdf)
    rep_d = audit.probe_pdf(dense_pdf)
    validate_against_schema(rep_n, "ProbeReport")
    validate_against_schema(rep_d, "ProbeReport")
    assert rep_n["estimates"]["device"] == "cuda"
    assert rep_d["estimates"]["device"] == "cuda"
    ratio = rep_d["estimates"]["seconds_per_ocr_page"] / rep_n["estimates"]["seconds_per_ocr_page"]
    assert 1.85 <= ratio <= 2.15, f"Expected ~2.0x dense-line ETA ratio for 90 vs 20 lines, got {ratio:.3f}"


def test_us3_v130_pure_scan_visual_line_density_eta_and_caps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_vpdf_env: dict[str, Path]
) -> None:
    """T013 (FR-007, SC-004): Verify _estimate_scanned_page_visual_lines() (<= 8 stratified
    72 DPI grayscale renders on pure scanned_image pages, 0 pixmaps on Signal A corrupt_prior_ocr),
    1-col vs dense 2-col separation, blank/illustration plate immunity, 3-term calibrated
    estimate_runtime() (±25% on T01/T03 benchmarks + chunk_size sensitivity), and legacy fallback.
    """
    from conftest import _render_text_to_png_bytes

    monkeypatch.setenv("VPDF_OCR_MOCK_BACKEND", "1")
    monkeypatch.setenv("VPDF_MOCK_CUDA", "1")
    pw, ph = 595.0, 842.0

    # 1. Sparse 1-column pure scan (18 lines/page, 12 pages)
    sparse_specs = [
        (60.0, 90.0 + i * 32.0, f"Dòng văn bản thưa số {i + 1} tiếng Việt chuẩn dấu", 11.0)
        for i in range(18)
    ]
    sparse_png = _render_text_to_png_bytes(sparse_specs, width=pw, height=ph, dpi=100)
    sparse_pdf = tmp_path / "pure_scan_sparse_12p.pdf"
    with pymupdf.open() as doc:
        for _ in range(12):
            p = doc.new_page(width=pw, height=ph)
            p.insert_image(p.rect, stream=sparse_png)
        doc.save(str(sparse_pdf), garbage=4, deflate=True)

    # 2. Dense 2-column pure scan (~96 visual lines/page = 48 rows x 2 columns, 12 pages)
    dense_specs: list[tuple[float, float, str, float]] = []
    for r in range(48):
        y = 75.0 + r * 14.5
        dense_specs.append((42.0, y, f"Cột trái dòng {r + 1} mô tả thực vật", 8.5))
        dense_specs.append((318.0, y, f"Cột phải dòng {r + 1} sinh thái học", 8.5))
    dense_png = _render_text_to_png_bytes(dense_specs, width=pw, height=ph, dpi=100)
    dense_pdf = tmp_path / "pure_scan_dense_2col_12p.pdf"
    with pymupdf.open() as doc:
        for _ in range(12):
            p = doc.new_page(width=pw, height=ph)
            p.insert_image(p.rect, stream=dense_png)
        doc.save(str(dense_pdf), garbage=4, deflate=True)

    # 3. Solid illustration plate (giant dark block > 12% page height) -> 0 visual lines, safe fallback
    plate_png = _render_text_to_png_bytes(
        [],
        width=pw,
        height=ph,
        dpi=72,
        accent_box=(80.0, 140.0, 515.0, 680.0),
        accent_color=(0.15, 0.15, 0.15),
    )
    plate_pdf = tmp_path / "pure_scan_plate.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=pw, height=ph)
        p.insert_image(p.rect, stream=plate_png)
        doc.save(str(plate_pdf), garbage=4, deflate=True)

    with pymupdf.open(str(sparse_pdf)) as ds, pymupdf.open(str(dense_pdf)) as dd, pymupdf.open(str(plate_pdf)) as dp:
        v_sparse = audit._estimate_scanned_page_visual_lines(ds[0])
        v_dense = audit._estimate_scanned_page_visual_lines(dd[0])
        v_plate = audit._estimate_scanned_page_visual_lines(dp[0])
        assert 12 <= v_sparse <= 24, f"Expected ~18 sparse lines, got {v_sparse}"
        assert 75 <= v_dense <= 115, f"Expected ~96 dense 2-col lines, got {v_dense}"
        assert v_dense >= v_sparse * 3.5
        assert v_plate == 0

    # Verify probe_pdf caps 72 DPI visual line sampling at <= 8 pages on 12-page pure-scan book
    # (note classify_page_text_health uses 24 DPI for _page_has_visible_ink, so count dpi==72 calls!)
    dpi72_calls = {"n": 0}
    orig_get_pixmap = pymupdf.Page.get_pixmap

    def _counting_pixmap(self: pymupdf.Page, *args: object, **kwargs: object) -> object:
        if kwargs.get("dpi") == 72:
            dpi72_calls["n"] += 1
        return orig_get_pixmap(self, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(pymupdf.Page, "get_pixmap", _counting_pixmap)
        rep_dense_80 = audit.probe_pdf(dense_pdf, profile="accurate", chunk_size=80)
    assert dpi72_calls["n"] <= 8, f"Visual line density exceeded 8-page cap: {dpi72_calls['n']}"
    validate_against_schema(rep_dense_80, "ProbeReport")

    rep_sparse_80 = audit.probe_pdf(sparse_pdf, profile="accurate", chunk_size=80)
    rep_dense_40 = audit.probe_pdf(dense_pdf, profile="accurate", chunk_size=40)
    rep_plate = audit.probe_pdf(plate_pdf, profile="accurate", chunk_size=80)
    validate_against_schema(rep_sparse_80, "ProbeReport")
    validate_against_schema(rep_dense_40, "ProbeReport")
    validate_against_schema(rep_plate, "ProbeReport")

    assert rep_dense_80["estimates"]["seconds_per_ocr_page"] > rep_sparse_80["estimates"]["seconds_per_ocr_page"] * 2.0
    assert rep_dense_40["estimates"]["seconds_per_ocr_page"] > rep_dense_80["estimates"]["seconds_per_ocr_page"]
    assert rep_plate["estimates"]["seconds_per_ocr_page"] > 0.35

    # 4. Calibrated 3-term estimate_runtime() matches T01 (85.6 l/p -> 7.35 s/p) & T03 (105.1 l/p -> 9.02 s/p) within ±25%
    est_t01 = audit.estimate_runtime(
        1676, "accurate", {"cuda_available": True}, area_multiplier=1.0, estimated_lines_per_page=85.6, chunk_size=80
    )
    est_t03 = audit.estimate_runtime(
        654, "accurate", {"cuda_available": True}, area_multiplier=1.0, estimated_lines_per_page=105.1, chunk_size=80
    )
    assert abs(est_t01["seconds_per_ocr_page"] - 7.35) / 7.35 <= 0.25
    assert abs(est_t03["seconds_per_ocr_page"] - 9.02) / 9.02 <= 0.25

    # CPU profiles also scale cleanly & clamp inside [0.35, 30.0]
    est_cpu = audit.estimate_runtime(
        10, "accurate", {"cuda_available": False}, area_multiplier=1.0, estimated_lines_per_page=50.0, chunk_size=80
    )
    assert est_cpu["device"] == "cpu"
    assert 0.35 <= est_cpu["seconds_per_ocr_page"] <= 30.0

    # 5. Signal A corrupt_prior_ocr book (6 pages: full-bleed raster scan + >=20 decoded invisible
    #    render_mode=3 lines/page overflowing > 12 pt on >= 5 pages) MUST incur 0 get_pixmap calls
    #    (zero Signal B renders AND zero visual line-density renders).
    from conftest import _write_unicode_lines

    sig_a_pdf = tmp_path / "signal_a_corrupt_6p.pdf"
    with pymupdf.open() as doc:
        for p_idx in range(6):
            p = doc.new_page(width=pw, height=ph)
            p.insert_image(p.rect, stream=sparse_png)
            prior_lines = [
                (60.0, 80.0 + li * 22.0, f"Dòng chữ ẩn trang {p_idx + 1} mục {li + 1} tiếng Việt", 10.0)
                for li in range(21)
            ]
            if p_idx < 5:
                prior_lines.append((60.0, ph + 35.0, f"Dòng tràn biên trên 12pt trang {p_idx + 1}", 10.0))
            else:
                prior_lines.append((60.0, 80.0 + 21 * 22.0, "Dòng hợp lệ trong khung trang sáu", 10.0))
            _write_unicode_lines(p, prior_lines, render_mode=3)
        doc.save(str(sig_a_pdf), garbage=4, deflate=True)

    all_pixmap_calls = {"n": 0}

    def _counting_all_pixmaps(self: pymupdf.Page, *args: object, **kwargs: object) -> object:
        all_pixmap_calls["n"] += 1
        return orig_get_pixmap(self, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(pymupdf.Page, "get_pixmap", _counting_all_pixmaps)
        rep_sig_a = audit.probe_pdf(sig_a_pdf, profile="accurate", chunk_size=80)
    validate_against_schema(rep_sig_a, "ProbeReport")
    assert rep_sig_a["prior_ocr_misaligned_layer"] is True
    assert rep_sig_a["routing_summary"]["corrupt_prior_ocr"] == 6
    assert all_pixmap_calls["n"] == 0, (
        f"Signal A corrupt_prior_ocr book must perform 0 pixmap renders, got {all_pixmap_calls['n']}"
    )


def test_us3_v130_signal_b_dark_crimson_cover_local_contrast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_vpdf_env: dict[str, Path]
) -> None:
    """T013 (FR-010): Signal B (_signal_b_page_alignment_check) MUST use 3 px perimeter-ring
    local contrast for BOTH Check B1 (word ink hit) and Check B2 (line overhang) on dark crimson
    covers (RGB(134, 25, 31)), plus solid-dark blank immunity.
    """
    from conftest import _write_unicode_lines

    monkeypatch.setenv("VPDF_OCR_MOCK_BACKEND", "1")
    pw, ph = 595.0, 842.0
    crimson = (134.0 / 255.0, 25.0 / 255.0, 31.0 / 255.0)
    white = (1.0, 1.0, 1.0)

    title_specs = [
        (72.0, 140.0, "TỪ ĐIỂN THỰC VẬT HỌC VIỆT NAM TẬP MỘT", 15.0),
        (72.0, 175.0, "NHÀ XUẤT BẢN KHOA HỌC VÀ KỸ THUẬT HÀ NỘI", 14.0),
        (72.0, 210.0, "CÔNG TRÌNH NGHIÊN CỨU PHÂN LOẠI THỰC VẬT", 13.0),
    ]

    # Render dark crimson cover with bright white title into a raster PNG
    vec = pymupdf.open()
    vp = vec.new_page(width=pw, height=ph)
    vp.draw_rect(vp.rect, color=None, fill=crimson)
    _write_unicode_lines(vp, title_specs, render_mode=0, color=white)
    cover_png = vp.get_pixmap(dpi=120, alpha=False).tobytes("png")
    vec.close()

    # 1. Aligned invisible OCR layer over bright white title on dark crimson cover -> PASS (not misaligned)
    p_aligned = tmp_path / "dark_cover_aligned.pdf"
    with pymupdf.open() as doc:
        pg = doc.new_page(width=pw, height=ph)
        pg.insert_image(pg.rect, stream=cover_png)
        _write_unicode_lines(pg, title_specs, render_mode=3)
        doc.save(str(p_aligned), garbage=4, deflate=True)

    rep_al = audit.probe_pdf(p_aligned)
    validate_against_schema(rep_al, "ProbeReport")
    assert rep_al["prior_ocr_misaligned_layer"] is False
    assert rep_al["routing_summary"]["clean_unicode"] == 1

    # 2. Misaligned >= 20-word invisible OCR placed on uniform empty dark crimson bottom half -> Signal B1 catches it!
    p_mis_b1 = tmp_path / "dark_cover_misaligned_b1.pdf"
    with pymupdf.open() as doc:
        pg = doc.new_page(width=pw, height=ph)
        pg.insert_image(pg.rect, stream=cover_png)
        _write_unicode_lines(
            pg,
            [
                (72.0, 560.0, "Một hai ba bốn năm sáu bảy tám chín mười mười một mười hai", 12.0),
                (72.0, 595.0, "Văn bản ẩn đặt lệch hoàn toàn trên vùng bìa đỏ sẫm trống không có chữ", 12.0),
            ],
            render_mode=3,
        )
        doc.save(str(p_mis_b1), garbage=4, deflate=True)

    rep_b1 = audit.probe_pdf(p_mis_b1)
    validate_against_schema(rep_b1, "ProbeReport")
    assert rep_b1["prior_ocr_misaligned_layer"] is True
    assert rep_b1["routing_summary"]["corrupt_prior_ocr"] == 1

    # 3. Signal B2 on dark crimson cover: short white title on left, invisible line stretched far right into dark empty area
    short_title = [
        (72.0, 140.0 + i * 32.0, f"TIÊU ĐỀ NGẮN {i + 1}", 14.0)
        for i in range(4)
    ]
    vec2 = pymupdf.open()
    vp2 = vec2.new_page(width=pw, height=ph)
    vp2.draw_rect(vp2.rect, color=None, fill=crimson)
    _write_unicode_lines(vp2, short_title, render_mode=0, color=white)
    short_cover_png = vp2.get_pixmap(dpi=120, alpha=False).tobytes("png")
    vec2.close()

    p_mis_b2 = tmp_path / "dark_cover_misaligned_b2.pdf"
    with pymupdf.open() as doc:
        pg = doc.new_page(width=pw, height=ph)
        pg.insert_image(pg.rect, stream=short_cover_png)
        _write_unicode_lines(
            pg,
            [
                (72.0, 140.0 + i * 32.0, f"TIÊU ĐỀ NGẮN {i + 1} KÉO DÀI QUÁ XA SANG VÙNG NỀN ĐỎ SẪM TRỐNG", 14.0)
                for i in range(4)
            ],
            render_mode=3,
        )
        doc.save(str(p_mis_b2), garbage=4, deflate=True)

    rep_b2 = audit.probe_pdf(p_mis_b2)
    validate_against_schema(rep_b2, "ProbeReport")
    assert rep_b2["prior_ocr_misaligned_layer"] is True
    assert rep_b2["routing_summary"]["corrupt_prior_ocr"] == 1

    # 4. Solid uniform dark crimson blank page -> blank guard returns (False, False, False)
    vec3 = pymupdf.open()
    vp3 = vec3.new_page(width=pw, height=ph)
    vp3.draw_rect(vp3.rect, color=None, fill=crimson)
    solid_dark_png = vp3.get_pixmap(dpi=72, alpha=False).tobytes("png")
    vec3.close()
    with pymupdf.open() as doc:
        pg = doc.new_page(width=pw, height=ph)
        pg.insert_image(pg.rect, stream=solid_dark_png)
        assert audit._signal_b_page_alignment_check(pg, []) == (False, False, False)




