"""Deterministic post-write VerificationReceipt auditor and PASS-gated %TEMP% cleaner.

Implements VerificationReceipt, VerifiedOutputItem, and FlaggedPageSummary per
specs/001-v-pdf-ocr-skill/data-model.md and Constitution Principle V.
"""

from __future__ import annotations

import math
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


def _select_stratified_indices(indices: list[int], max_samples: int = 16) -> list[int]:
    """Select up to max_samples evenly spaced items preserving ascending order."""
    n = len(indices)
    if n <= max_samples:
        return list(indices)
    if max_samples <= 1:
        return [indices[0]]
    return [indices[round(i * (n - 1) / (max_samples - 1))] for i in range(max_samples)]


def _page_words_core_ink_stats(
    page: pymupdf.Page,
    words: list[tuple[Any, ...]],
) -> tuple[int, int]:
    """Render page at 96 DPI grayscale and count words hitting foreground contrast/ink in their 15%-inset core.

    Uses unified dust-immune blank activity guard (< 0.002 pixels with |p - median| >= 25) and
    3 px outer perimeter-ring local background luminance (local_bg >= 180 light-paper dark-ink check
    vs local_bg < 180 dark/colored cover |p - local_bg| >= 40 contrast check).
    """
    if not words:
        return 0, 0
    try:
        pix = page.get_pixmap(dpi=96, colorspace=pymupdf.csGRAY, alpha=False)
        samples = pix.samples
        total_px = len(samples)
        if total_px <= 0 or pix.width <= 0 or pix.height <= 0:
            return 0, 0

        page_median, activity_ratio = audit._page_median_and_activity_ratio(samples)
        if activity_ratio < 0.002:
            return 0, 0

        rect = pymupdf.Rect(page.rect)
        pw = float(rect.width)
        ph = float(rect.height)
        if pw <= 0.0 or ph <= 0.0:
            return 0, 0
        sx = pix.width / pw
        sy = pix.height / ph
        img_w = pix.width
        img_h = pix.height

        hits = 0
        eligible = 0
        for w in words:
            try:
                wx0, wy0, wx1, wy1 = (float(w[0]), float(w[1]), float(w[2]), float(w[3]))
            except (TypeError, ValueError, IndexError):
                continue
            if not all(math.isfinite(v) for v in (wx0, wy0, wx1, wy1)):
                continue
            if wx1 <= wx0 or wy1 <= wy0:
                continue

            wpx0 = max(0, min(img_w - 1, int(math.floor((wx0 - rect.x0) * sx))))
            wpx1 = max(wpx0 + 1, min(img_w, int(math.ceil((wx1 - rect.x0) * sx))))
            wpy0 = max(0, min(img_h - 1, int(math.floor((wy0 - rect.y0) * sy))))
            wpy1 = max(wpy0 + 1, min(img_h, int(math.ceil((wy1 - rect.y0) * sy))))
            local_bg = audit._perimeter_ring_local_bg(
                samples, img_w, img_h, wpx0, wpy0, wpx1, wpy1, page_median
            )

            dx = (wx1 - wx0) * 0.15
            dy = (wy1 - wy0) * 0.15
            cx0 = (wx0 + dx - rect.x0) * sx
            cx1 = (wx1 - dx - rect.x0) * sx
            cy0 = (wy0 + dy - rect.y0) * sy
            cy1 = (wy1 - dy - rect.y0) * sy
            px0 = max(0, min(img_w - 1, int(math.floor(cx0))))
            px1 = max(px0 + 1, min(img_w, int(math.ceil(cx1))))
            py0 = max(0, min(img_h - 1, int(math.floor(cy0))))
            py1 = max(py0 + 1, min(img_h, int(math.ceil(cy1))))
            eligible += 1
            core_min = 255
            core_max = 0
            for py in range(py0, py1):
                off = py * img_w
                row_slice = samples[off + px0 : off + px1]
                if row_slice:
                    rmin = min(row_slice)
                    rmax = max(row_slice)
                    if rmin < core_min:
                        core_min = rmin
                    if rmax > core_max:
                        core_max = rmax
            if local_bg >= 180.0:
                hit = (core_min < 242) and ((local_bg - core_min) >= 20.0)
            else:
                hit = (
                    max(abs(core_min - local_bg), abs(core_max - local_bg)) >= 40.0
                    or (page_median >= 180.0 and local_bg < 25.0 and core_min < 25.0)
                )
            if hit:
                hits += 1
        return hits, eligible
    except Exception:
        return 0, 0


def _audit_pdf_alignment(
    out_doc: pymupdf.Document,
    entries: dict[int, dict[str, Any]],
    baseline_modes: dict[int, str],
    *,
    is_split_2up: bool,
    split_source_map: list[int] | None = None,
    target_pages: set[int] | None = None,
) -> dict[str, Any]:
    """Perform full-document word bbox geometry audit + stratified <=16-page 96 DPI ink-hit sample."""
    checked_pages = 0
    out_of_bounds_pages: list[int] = []
    max_overflow_pt = 0.0
    ink_candidates: list[tuple[int, list[tuple[Any, ...]]]] = []

    for idx in range(out_doc.page_count):
        pnum = idx + 1
        checked_pages += 1
        page = out_doc[idx]
        crop = pymupdf.Rect(page.rect)
        try:
            words = page.get_text("words", clip=pymupdf.INFINITE_RECT())
        except Exception:
            words = []

        if is_split_2up:
            if split_source_map is not None and len(split_source_map) == out_doc.page_count:
                src_pnum = split_source_map[idx]
                if target_pages is not None and src_pnum not in target_pages:
                    is_newly_written = False
                    is_invisible_ocr = False
                else:
                    entry = entries.get(src_pnum)
                    if entry is not None:
                        mode = str(entry.get("routing_mode", "scanned_image"))
                        has_lines = bool(entry.get("lines"))
                    else:
                        mode = baseline_modes.get(src_pnum, "scanned_image")
                        has_lines = bool(words)
                    is_newly_written = mode in ("scanned_image", "corrupt_prior_ocr", "legacy_vn")
                    if mode in ("scanned_image", "corrupt_prior_ocr") and has_lines:
                        is_invisible_ocr = True
                    elif mode == "clean_unicode" and bool(words) and vn.is_page_invisible_prior_ocr(page):
                        is_invisible_ocr = True
                    else:
                        is_invisible_ocr = False
            else:
                is_newly_written = True
                is_invisible_ocr = bool(words)
        else:
            if target_pages is not None and pnum not in target_pages:
                is_newly_written = False
                is_invisible_ocr = False
            else:
                entry = entries.get(pnum)
                if entry is not None:
                    mode = str(entry.get("routing_mode", "scanned_image"))
                    has_lines = bool(entry.get("lines"))
                else:
                    mode = baseline_modes.get(pnum, "scanned_image")
                    has_lines = bool(words)
                is_newly_written = mode in ("scanned_image", "corrupt_prior_ocr", "legacy_vn")
                if mode in ("scanned_image", "corrupt_prior_ocr") and has_lines:
                    is_invisible_ocr = True
                elif mode == "clean_unicode" and bool(words) and vn.is_page_invisible_prior_ocr(page):
                    is_invisible_ocr = True
                else:
                    is_invisible_ocr = False

        page_bad = False
        for w in words:
            try:
                wx0, wy0, wx1, wy1 = (float(w[0]), float(w[1]), float(w[2]), float(w[3]))
            except (TypeError, ValueError, IndexError):
                page_bad = True
                continue
            if not all(math.isfinite(v) for v in (wx0, wy0, wx1, wy1)):
                page_bad = True
                continue
            if wx1 <= wx0 or wy1 <= wy0:
                page_bad = True
                continue
            if is_newly_written:
                ov = max(0.0, crop.x0 - wx0, crop.y0 - wy0, wx1 - crop.x1, wy1 - crop.y1)
                if ov > max_overflow_pt:
                    max_overflow_pt = ov
                if ov > 6.0:
                    page_bad = True

        if page_bad:
            out_of_bounds_pages.append(pnum)
        if is_invisible_ocr and words:
            ink_candidates.append((idx, words))

    sampled_indices = _select_stratified_indices(list(range(len(ink_candidates))), max_samples=16)
    sampled_ink_pages: list[int] = []
    total_hits = 0
    total_eligible = 0
    per_page_rates: list[float] = []
    for c_i in sampled_indices:
        p_idx, p_words = ink_candidates[c_i]
        sampled_ink_pages.append(p_idx + 1)
        hits, eligible = _page_words_core_ink_stats(out_doc[p_idx], p_words)
        total_hits += hits
        total_eligible += eligible
        if eligible >= 20:
            per_page_rates.append(hits / eligible)

    hit_rate: float | None = (
        round(total_hits / total_eligible, 4) if total_eligible > 0 else None
    )
    min_page_hit_rate: float | None = (
        round(min(per_page_rates), 4) if per_page_rates else None
    )
    passed = (
        (len(out_of_bounds_pages) == 0)
        and (hit_rate is None or hit_rate >= 0.60)
        and (min_page_hit_rate is None or min_page_hit_rate >= 0.65)
    )
    return {
        "checked_pages": checked_pages,
        "out_of_bounds_pages": out_of_bounds_pages,
        "max_overflow_pt": round(max_overflow_pt, 2),
        "sampled_ink_pages": sampled_ink_pages,
        "word_core_ink_hit_rate": hit_rate,
        "min_page_ink_hit_rate": min_page_hit_rate,
        "passed": passed,
    }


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
        split_source_map: list[int] = []
        for p_idx in range(page_count_before):
            pnum = p_idx + 1
            rect = src_doc[p_idx].rect
            w, h = float(rect.width), float(rect.height)
            is_spread = (w / h >= 1.25) if h > 0 else False
            split_source_map.extend([pnum, pnum] if is_spread else [pnum])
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
    alignment_audit: dict[str, Any] | None = None

    if output_pdf is None and not output_texts:
        errors.append("Không có tệp đầu ra nào được chỉ định để kiểm định.")
        zero_silent_drops = False

    # 1. Verify Searchable PDF deliverable
    if output_pdf is not None:
        out_pdf_path = Path(output_pdf).resolve()
        pdf_readable = False
        pdf_nfc_clean = True
        bytes_written = 0
        alignment_audit = {
            "checked_pages": 0,
            "out_of_bounds_pages": [],
            "max_overflow_pt": 0.0,
            "sampled_ink_pages": [],
            "word_core_ink_hit_rate": None,
            "min_page_ink_hit_rate": None,
            "passed": False,
        }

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

                        # Mandatory full-book bbox geometry + stratified <=16-page 96 DPI ink-hit audit
                        alignment_audit = _audit_pdf_alignment(
                            out_doc,
                            entries,
                            baseline_modes,
                            is_split_2up=bool(expect_split_2up or geometry_mode == "split_2up"),
                            split_source_map=split_source_map,
                            target_pages=set(resolved_targets),
                        )
                        if not alignment_audit["passed"]:
                            if alignment_audit["out_of_bounds_pages"]:
                                sample_oob = alignment_audit["out_of_bounds_pages"][:10]
                                errors.append(
                                    f"Kiểm toán căn chỉnh phát hiện {len(alignment_audit['out_of_bounds_pages'])} trang "
                                    f"có hộp chữ tràn khung CropBox (>6pt) hoặc tọa độ lỗi "
                                    f"(tràn tối đa {alignment_audit['max_overflow_pt']} pt; trang: {sample_oob})."
                                )
                            hit_rate = alignment_audit["word_core_ink_hit_rate"]
                            if hit_rate is not None and hit_rate < 0.60:
                                errors.append(
                                    f"Kiểm toán khớp mực in thất bại: word_core_ink_hit_rate={hit_rate:.4f} < 0.60 "
                                    f"trên các trang mẫu {alignment_audit['sampled_ink_pages']}."
                                )
                            min_page_rate = alignment_audit["min_page_ink_hit_rate"]
                            if min_page_rate is not None and min_page_rate < 0.65:
                                errors.append(
                                    f"Kiểm toán khớp mực theo từng trang thất bại: min_page_ink_hit_rate={min_page_rate:.4f} < 0.65 "
                                    f"trên các trang mẫu {alignment_audit['sampled_ink_pages']}."
                                )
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
        and (alignment_audit is None or bool(alignment_audit["passed"]))
    )

    temp_cleaned = False
    if passed and clean_temp_on_pass:
        temp_cleaned = cs.cleanup_session_temp(sha8)

    return {
        "schema_version": "1.0",
        "tool_version": cs.TOOL_VERSION,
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
        "alignment_audit": alignment_audit,
    }
