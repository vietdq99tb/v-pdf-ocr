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

    # Area ratio clamping [0.5, 10.0]
    r_base = audit.estimate_runtime(10, "balanced", {"cuda_available": True}, area_multiplier=1.0)
    r_small = audit.estimate_runtime(10, "balanced", {"cuda_available": True}, area_multiplier=0.1)
    r_huge = audit.estimate_runtime(10, "balanced", {"cuda_available": True}, area_multiplier=50.0)
    assert r_small["seconds_per_ocr_page"] == pytest.approx(r_base["seconds_per_ocr_page"] * 0.5, rel=1e-2)
    assert r_huge["seconds_per_ocr_page"] == pytest.approx(r_base["seconds_per_ocr_page"] * 10.0, rel=1e-2)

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

