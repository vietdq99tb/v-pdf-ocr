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
