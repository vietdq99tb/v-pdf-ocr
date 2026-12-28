"""Deterministic post-write VerificationReceipt auditor and PASS-gated %TEMP% cleaner.

Implements VerificationReceipt, VerifiedOutputItem, and FlaggedPageSummary per
specs/001-v-pdf-ocr-skill/data-model.md and Constitution Principle V.
"""

from __future__ import annotations

import unicodedata
from pathlib import Path
from typing import Any

import pymupdf

import _cache_store as cs
import _pdf_audit as audit
import _vn_text as vn


def _default_routing_counts() -> dict[str, int]:
    return {
        "clean_unicode": 0,
        "legacy_vn": 0,
        "scanned_image": 0,
        "corrupt_prior_ocr": 0,
        "blank": 0,
        "ocr_pages_total": 0,
    }


def _collect_cache_metadata(
    cache_dir: Path | None,
    target_pages: list[int],
    sha16: str,
    profile: str,
) -> tuple[dict[int, dict[str, Any]], list[dict[str, Any]], dict[str, int], bool]:
    entries: dict[int, dict[str, Any]] = {}
    flagged: list[dict[str, Any]] = []
    routing = _default_routing_counts()
    zero_silent_drops = True

    if cache_dir is None:
        return entries, flagged, routing, True

    for pnum in target_pages:
        entry = cs.load_page_cache_entry(cache_dir, pnum)
        if entry is None or entry.get("doc_sha256_16") != sha16 or entry.get("profile") != profile:
            zero_silent_drops = False
            continue
        entries[pnum] = entry
        mode = str(entry.get("routing_mode", "scanned_image"))
        if mode in routing:
            routing[mode] += 1
        flags = list(entry.get("complexity_flags") or [])
        if flags:
            flagged.append(
                {
                    "page_num": pnum,
                    "mean_confidence": round(float(entry.get("mean_confidence", 0.0)), 4),
                    "reasons": flags,
                }
            )

    routing["ocr_pages_total"] = routing["scanned_image"] + routing["corrupt_prior_ocr"]
    return entries, flagged, routing, zero_silent_drops


def verify_outputs(
    *,
    source_pdf: Path | str,
    output_pdf: Path | str | None = None,
    output_texts: list[tuple[str, Path | str]] | None = None,
    profile: str = "balanced",
    target_pages: list[int] | None = None,
    cache_dir: Path | str | None = None,
    source_sha256_before: str | None = None,
    routing_counts: dict[str, int] | None = None,
    cached_pages_reused: int = 0,
    newly_ocred_pages: int = 0,
    geometry_mode: str = "preserve",
    expect_split_2up: bool = False,
    in_place_backup: Path | str | None = None,
    password_env: str | None = None,
    clean_temp_on_pass: bool = True,
) -> dict[str, Any]:
    """Audit all generated PDF/Markdown/Text deliverables and emit a canonical VerificationReceipt."""
    errors: list[str] = []
    src_path = Path(source_pdf).resolve()
    backup_path_resolved: Path | None = Path(in_place_backup).resolve() if in_place_backup else None

    # Determine original PDF to read source page count & SHA-256 baseline
    baseline_pdf = backup_path_resolved if (backup_path_resolved and backup_path_resolved.is_file()) else src_path
    src_doc, _enc = audit.open_pdf_with_password(baseline_pdf, password_env=password_env)
    try:
        page_count_before = src_doc.page_count
        resolved_targets = (
            sorted(set(target_pages))
            if target_pages is not None
            else list(range(1, page_count_before + 1))
        )

        current_src_sha = cs.sha256_file(src_path)
        expected_sha = source_sha256_before or (
            cs.sha256_file(backup_path_resolved)
            if backup_path_resolved and backup_path_resolved.is_file()
            else current_src_sha
        )
        sha8 = expected_sha[:8]
        sha16 = expected_sha[:16]

        resolved_cache_dir: Path | None = None
        if cache_dir is not None:
            resolved_cache_dir = Path(cache_dir)
        else:
            default_cdir = cs.get_doc_cache_dir(sha16, profile, create=False)
            if default_cdir.is_dir():
                resolved_cache_dir = default_cdir

        baseline_modes: dict[int, str] = {}
        baseline_routing = _default_routing_counts()
        if resolved_cache_dir is None:
            for pnum in resolved_targets:
                if 1 <= pnum <= page_count_before:
                    mode, _legacy_enc, _metrics = vn.classify_page_text_health(src_doc[pnum - 1])
                    baseline_modes[pnum] = mode
                    if mode in baseline_routing:
                        baseline_routing[mode] += 1
            baseline_routing["ocr_pages_total"] = (
                baseline_routing["scanned_image"] + baseline_routing["corrupt_prior_ocr"]
            )
    finally:
        src_doc.close()

    if backup_path_resolved is not None:
        source_untouched = False
        if not backup_path_resolved.is_file():
            errors.append(f"Không tìm thấy bản sao lưu --in-place: {backup_path_resolved}")
        elif source_sha256_before and cs.sha256_file(backup_path_resolved) != source_sha256_before:
            errors.append("Mã băm SHA-256 của tệp sao lưu .bak.pdf không khớp tệp gốc ban đầu.")
    else:
        source_untouched = current_src_sha == expected_sha
        if not source_untouched:
            errors.append("Tệp PDF gốc đã bị thay đổi ngoài ý muốn (SHA-256 không khớp).")

    entries, flagged_pages, cache_routing, zero_silent_drops = _collect_cache_metadata(
        resolved_cache_dir, resolved_targets, sha16, profile
    )
    if routing_counts is not None:
        final_routing = dict(routing_counts)
    elif resolved_cache_dir is not None:
        final_routing = cache_routing
    else:
        final_routing = baseline_routing
    if not zero_silent_drops:
        errors.append("Phát hiện thiếu bản ghi bộ nhớ đệm cho một hoặc nhiều trang đích (silent page drop).")

    outputs: list[dict[str, Any]] = []
    page_count_after = page_count_before
    all_nfc_clean = True
    searchable_text_valid = True

    if output_pdf is None and not output_texts:
        errors.append("Không có tệp đầu ra nào được chỉ định để kiểm định.")
        zero_silent_drops = False

    # 1. Verify Searchable PDF deliverable
    if output_pdf is not None:
        out_pdf_path = Path(output_pdf).resolve()
        pdf_readable = False
        pdf_nfc_clean = True
        bytes_written = 0

        if not out_pdf_path.is_file() or out_pdf_path.stat().st_size <= 0:
            errors.append(f"Tệp PDF đầu ra không tồn tại hoặc rỗng: {out_pdf_path}")
            searchable_text_valid = False
            pdf_nfc_clean = False
            zero_silent_drops = False
        else:
            bytes_written = out_pdf_path.stat().st_size
            try:
                out_doc = pymupdf.open(str(out_pdf_path))
                try:
                    actual_pages = out_doc.page_count
                    if actual_pages < 1:
                        pdf_readable = False
                        searchable_text_valid = False
                        pdf_nfc_clean = False
                        zero_silent_drops = False
                        errors.append(f"Tệp PDF đầu ra không có trang hợp lệ nào: {out_pdf_path}")
                    else:
                        pdf_readable = True
                        page_count_after = actual_pages

                        if expect_split_2up or geometry_mode == "split_2up":
                            if page_count_after < page_count_before:
                                zero_silent_drops = False
                                errors.append(
                                    f"Số trang sau khi tách 2-up ({page_count_after}) nhỏ hơn số trang gốc ({page_count_before})."
                                )
                        else:
                            if page_count_after < page_count_before or any(
                                p > page_count_after for p in resolved_targets
                            ):
                                zero_silent_drops = False
                            if page_count_after != page_count_before:
                                errors.append(
                                    f"Số trang PDF đầu ra ({page_count_after}) không khớp tệp gốc ({page_count_before})."
                                )
                            elif any(p > page_count_after for p in resolved_targets):
                                errors.append(
                                    f"Một số trang đích vượt quá số trang PDF đầu ra ({page_count_after})."
                                )

                        # Verify text NFC cleanliness and searchable text extractability
                        check_indices = (
                            list(range(page_count_after))
                            if (expect_split_2up or geometry_mode == "split_2up")
                            else [p - 1 for p in resolved_targets if 1 <= p <= page_count_after]
                        )
                        non_blank_extracted = 0
                        for idx in check_indices:
                            raw_text = out_doc[idx].get_text("text")
                            if not unicodedata.is_normalized("NFC", raw_text):
                                pdf_nfc_clean = False
                                errors.append(
                                    f"Trang {idx + 1} của PDF đầu ra chứa văn bản không chuẩn Unicode NFC."
                                )

                            if not (expect_split_2up or geometry_mode == "split_2up"):
                                pnum = idx + 1
                                entry = entries.get(pnum)
                                if entry is not None:
                                    mode = entry.get("routing_mode")
                                    expected_lines = entry.get("lines") or []
                                    if mode != "blank" and expected_lines:
                                        stripped = raw_text.strip()
                                        if not stripped:
                                            searchable_text_valid = False
                                            errors.append(
                                                f"Trang {pnum} không trích xuất được lớp chữ tìm kiếm sau khi ghi."
                                            )
                                        elif (
                                            mode in ("scanned_image", "corrupt_prior_ocr", "legacy_vn")
                                            and "\u00a0" in raw_text
                                        ):
                                            searchable_text_valid = False
                                            errors.append(
                                                f"Trang {pnum} phát hiện lỗi ký tự khoảng trắng không ngắt (\\xa0) trong CMap."
                                            )
                                        else:
                                            non_blank_extracted += 1
                                else:
                                    base_mode = baseline_modes.get(pnum, "scanned_image")
                                    if base_mode != "blank":
                                        stripped = raw_text.strip()
                                        if not stripped:
                                            searchable_text_valid = False
                                            errors.append(
                                                f"Trang {pnum} không trích xuất được lớp chữ tìm kiếm trong PDF đầu ra."
                                            )
                                        elif (
                                            base_mode in ("scanned_image", "corrupt_prior_ocr", "legacy_vn")
                                            and "\u00a0" in raw_text
                                        ):
                                            searchable_text_valid = False
                                            errors.append(
                                                f"Trang {pnum} phát hiện lỗi ký tự khoảng trắng không ngắt (\\xa0) trong CMap."
                                            )
                                        else:
                                            non_blank_extracted += 1
                            else:
                                if raw_text.strip():
                                    non_blank_extracted += 1

                        # Ensure at least some text exists if non-blank pages exist in split mode
                        if expect_split_2up or geometry_mode == "split_2up":
                            if entries:
                                any_non_blank = any(
                                    e.get("routing_mode") != "blank" and bool(e.get("lines"))
                                    for e in entries.values()
                                )
                            else:
                                any_non_blank = any(m != "blank" for m in baseline_modes.values())
                            if any_non_blank and non_blank_extracted == 0:
                                searchable_text_valid = False
                                errors.append("PDF đầu ra sau khi tách 2-up không trích xuất được văn bản.")
                finally:
                    out_doc.close()
            except Exception as exc:
                errors.append(f"Không thể mở lại PDF đầu ra để kiểm định: {exc}")
                pdf_readable = False
                searchable_text_valid = False
                pdf_nfc_clean = False
                zero_silent_drops = False

        if not pdf_nfc_clean:
            all_nfc_clean = False

        outputs.append(
            {
                "format": "pdf",
                "output_path": str(out_pdf_path),
                "bytes_written": max(1, bytes_written) if bytes_written > 0 else 1,
                "pages_covered": max(1, len(resolved_targets)),
                "geometry_mode": geometry_mode,
                "readable_verified": pdf_readable,
                "nfc_clean": pdf_nfc_clean,
            }
        )

    # 2. Verify Markdown / Plain-Text deliverables
    for fmt, text_path_raw in (output_texts or []):
        text_path = Path(text_path_raw).resolve()
        txt_readable = False
        txt_nfc_clean = True
        bytes_written = 0
        if not text_path.is_file() or text_path.stat().st_size <= 0:
            errors.append(f"Tệp văn bản đầu ra ({fmt}) không tồn tại hoặc rỗng: {text_path}")
            txt_nfc_clean = False
            zero_silent_drops = False
        else:
            try:
                raw_bytes = text_path.read_bytes()
            except OSError as exc:
                errors.append(f"Không thể đọc tệp văn bản đầu ra ({fmt}): {exc}")
                txt_nfc_clean = False
                zero_silent_drops = False
            else:
                bytes_written = len(raw_bytes)
                if raw_bytes.startswith(b"\xef\xbb\xbf"):
                    errors.append(f"Tệp {text_path.name} chứa UTF-8 BOM không hợp lệ.")
                try:
                    content = raw_bytes.decode("utf-8")
                    txt_readable = True
                    if not unicodedata.is_normalized("NFC", content):
                        txt_nfc_clean = False
                        errors.append(f"Tệp {text_path.name} chứa văn bản không chuẩn Unicode NFC.")
                except UnicodeDecodeError as exc:
                    errors.append(f"Tệp {text_path.name} không giải mã được UTF-8: {exc}")
                    txt_nfc_clean = False
                    zero_silent_drops = False

        if not txt_nfc_clean:
            all_nfc_clean = False

        outputs.append(
            {
                "format": fmt,
                "output_path": str(text_path),
                "bytes_written": max(1, bytes_written) if bytes_written > 0 else 1,
                "pages_covered": max(1, len(resolved_targets)),
                "geometry_mode": "reading_order",
                "readable_verified": txt_readable,
                "nfc_clean": txt_nfc_clean,
            }
        )

    passed = (
        len(errors) == 0
        and all_nfc_clean
        and searchable_text_valid
        and zero_silent_drops
        and all(item["readable_verified"] for item in outputs)
    )

    temp_cleaned = False
    if passed and clean_temp_on_pass:
        temp_cleaned = cs.cleanup_session_temp(sha8)

    return {
        "schema_version": "1.0",
        "status": "PASS" if passed else "FAIL",
        "exit_code": cs.EXIT_OK if passed else cs.EXIT_VERIFICATION_FAILED,
        "source_path": str(src_path),
        "source_sha256": expected_sha,
        "source_untouched": source_untouched,
        "backup_path": str(backup_path_resolved) if backup_path_resolved else None,
        "outputs": outputs,
        "page_count_before": page_count_before,
        "page_count_after": page_count_after,
        "routing_counts": final_routing,
        "cached_pages_reused": int(cached_pages_reused),
        "newly_ocred_pages": int(newly_ocred_pages),
        "nfc_clean": all_nfc_clean,
        "searchable_text_valid": searchable_text_valid,
        "zero_silent_drops": zero_silent_drops,
        "flagged_pages": flagged_pages,
        "temp_cleaned": temp_cleaned,
        "errors": errors,
    }
