# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "pymupdf>=1.24",
# ]
# ///
"""V-PDF OCR — Unified Lightweight Coordinator CLI.

Subcommands:
- probe              : Read-only pre-flight inspection (ProbeReport JSON)
- run                : End-to-end resumable chunked OCR + export + verify
- export             : Zero-re-OCR deliverable generation from %LOCALAPPDATA% cache
- verify             : Deterministic post-write VerificationReceipt audit
- render-flagged     : Opt-in Vision staging PNG renderer (%TEMP% isolated)
- apply-vision-patch : Merge user-approved VisionPatchDocument into cache & re-export
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Any, NoReturn

import pymupdf

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _cache_store as cs
import _pdf_audit as audit
import _pdf_layer_writer as writer
import _verifier as verifier
import _vn_text as vn


def _default_output_pdf(src_pdf: Path) -> Path:
    return src_pdf.with_name(f"{src_pdf.stem}_ocr.pdf")


def _default_output_text(src_pdf: Path, fmt: str) -> Path:
    ext = ".txt" if fmt == "txt" else ".md"
    return src_pdf.with_name(f"{src_pdf.stem}{ext}")


def _enforce_write_safety_gates(
    report: dict[str, Any],
    *,
    in_place: bool,
    allow_signed_copy: bool,
    allow_unlock_copy: bool,
) -> tuple[int, dict[str, Any]] | None:
    """Enforce mandatory /Sig (Exit 4) and modify-restriction (Exit 3) gates before writing."""
    sig_audit = report["signature_audit"]
    enc_audit = report["encryption_audit"]

    if sig_audit["has_signature"]:
        if in_place:
            return (
                cs.EXIT_SIGNATURE_CONSENT_REQUIRED,
                cs.make_error_envelope(
                    "SIGNATURE_IN_PLACE_FORBIDDEN",
                    cs.EXIT_SIGNATURE_CONSENT_REQUIRED,
                    "Cấm tuyệt đối ghi đè trực tiếp (--in-place) trên tệp PDF có chữ ký số (/Sig). "
                    "Hãy xuất sang bản sao mới với --allow-signed-copy sau khi người dùng xác nhận.",
                    {"signature_audit": sig_audit},
                ),
            )
        if not allow_signed_copy:
            return (
                cs.EXIT_SIGNATURE_CONSENT_REQUIRED,
                cs.make_error_envelope(
                    "SIGNATURE_CONSENT_REQUIRED",
                    cs.EXIT_SIGNATURE_CONSENT_REQUIRED,
                    "Phát hiện chữ ký số trong tệp PDF: tạo bản sao OCR sẽ làm mất hiệu lực chữ ký số "
                    "trên bản sao (tệp gốc vẫn được giữ nguyên vẹn). Truyền --allow-signed-copy sau khi "
                    "người dùng xác nhận tường minh.",
                    {"signature_audit": sig_audit},
                ),
            )

    if not enc_audit["can_modify"] and not allow_unlock_copy:
        return (
            cs.EXIT_AUTH_OR_PERMISSION_BLOCKED,
            cs.make_error_envelope(
                "MODIFY_PERMISSION_RESTRICTED",
                cs.EXIT_AUTH_OR_PERMISSION_BLOCKED,
                "Tệp PDF giới hạn quyền chỉnh sửa. Cần người dùng xác nhận và truyền --allow-unlock-copy "
                "để tạo bản sao mở khóa mới (giữ nguyên tệp gốc).",
                {"encryption_audit": enc_audit},
            ),
        )

    return None


def _populate_non_ocr_cache_entries(
    pdf_path: Path,
    report: dict[str, Any],
    cache_dir: Path,
    *,
    password_env: str | None = None,
) -> int:
    """Extract & cache uncached clean_unicode, legacy_vn (transcoded to NFC), and blank pages in-process."""
    sha16 = report["sha256_16"]
    profile = report["profile"]
    to_populate = [
        p
        for p in report["pages"]
        if (not p["cached"]) and p["routing_mode"] in ("clean_unicode", "legacy_vn", "blank")
    ]
    if not to_populate:
        return 0

    doc, _ = audit.open_pdf_with_password(pdf_path, password_env=password_env)
    populated = 0
    try:
        for p_item in to_populate:
            pnum = int(p_item["page_num"])
            mode = str(p_item["routing_mode"])
            legacy_enc = p_item["legacy_encoding"]
            page = doc[pnum - 1]
            if mode == "blank":
                lines: list[dict[str, Any]] = []
            else:
                lines, _ = vn.extract_page_lines_decoded(page)
                lines = vn.assign_columns_and_order(
                    lines, float(p_item["width_pt"]), float(p_item["height_pt"])
                )

            entry = {
                "schema_version": "1.0",
                "doc_sha256_16": sha16,
                "profile": profile,
                "page_num": pnum,
                "routing_mode": mode,
                "legacy_encoding": legacy_enc if mode == "legacy_vn" else None,
                "width_pt": p_item["width_pt"],
                "height_pt": p_item["height_pt"],
                "rotation_deg": p_item["rotation_deg"],
                "is_2up_spread": bool(p_item["is_2up_candidate"]),
                "lines": lines,
                "mean_confidence": 1.0,
                "complexity_flags": [],
                "vision_override": None,
                "updated_at_utc": cs.utc_now_iso(),
            }
            cs.save_page_cache_entry(cache_dir, entry)
            populated += 1
    finally:
        doc.close()
    return populated


_UV_OFFLINE_RETRY_MARKERS: tuple[str, ...] = (
    "network connectivity is disabled",
    "because the cache is empty",
    "no solution found when resolving",
    "failed to fetch",
    "failed to download",
    "could not connect",
    "not found in cache",
    "not found in the cache",
    "are missing from the cache",
    "needs to be downloaded",
    "offline mode",
)


def _is_uv_offline_resolution_failure(stderr: str | None, stdout: str | None) -> bool:
    """Return True only for explicit uv offline/missing-wheel resolution errors before worker execution."""
    err_blob = f"{stderr or ''}\n{stdout or ''}".lower()
    if "traceback (most recent call last)" in err_blob:
        return False
    return any(marker in err_blob for marker in _UV_OFFLINE_RETRY_MARKERS)


def _dispatch_ocr_worker_chunk(
    *,
    pdf_path: Path,
    chunk_pages: list[int],
    profile: str,
    cache_dir: Path,
    device: str,
    batch_size: int,
    password_env: str | None,
    chunk_out: Path,
    offline: bool = False,
    force_ocr: bool = False,
) -> dict[str, Any]:
    """Run scripts/ocr_engine_worker.py on a single chunk of pages."""
    worker_script = SCRIPT_DIR / "ocr_engine_worker.py"
    pages_spec = ",".join(str(p) for p in chunk_pages)

    mock_val = os.environ.get("VPDF_OCR_MOCK_BACKEND", "").strip()
    use_mock = bool(mock_val and mock_val != "0")

    common_args = [
        "--pdf",
        str(pdf_path),
        "--pages",
        pages_spec,
        "--profile",
        profile,
        "--cache-dir",
        str(cache_dir),
        "--device",
        device,
        "--batch-size",
        str(batch_size),
        "--out",
        str(chunk_out),
    ]
    if force_ocr:
        common_args.append("--force-ocr")
    if password_env:
        common_args.extend(["--password-env", password_env])

    uv_bin: str | None = None
    if use_mock:
        cmd = [sys.executable, str(worker_script), *common_args]
    else:
        uv_bin = audit._find_uv_binary()
        if not uv_bin:
            raise RuntimeError(
                "Không tìm thấy công cụ 'uv' để chạy nhánh OCR cô lập Python 3.12. "
                "Vui lòng cài đặt uv hoặc kiểm tra PATH."
            )
        base_uv = [uv_bin, "run"]
        if offline:
            base_uv.append("--offline")
        cmd = [*base_uv, "--python", "3.12", str(worker_script), *common_args]

    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    if (
        proc.returncode != 0
        and (not use_mock)
        and offline
        and uv_bin is not None
        and _is_uv_offline_resolution_failure(proc.stderr, proc.stdout)
    ):
        retry_cmd = [uv_bin, "run", "--python", "3.12", str(worker_script), *common_args]
        proc = subprocess.run(
            retry_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
    if proc.returncode != 0:
        raise RuntimeError(
            f"OCR worker thất bại (exit {proc.returncode}): {(proc.stderr or proc.stdout).strip()}"
        )
    if chunk_out.is_file():
        return cs.read_json_utf8(chunk_out)
    return json.loads(proc.stdout) if proc.stdout.strip() else {"status": "OK"}


def _load_target_cache_entries(
    cache_dir: Path,
    target_pages: list[int],
    sha16: str,
    profile: str,
) -> tuple[dict[int, dict[str, Any]], list[int]]:
    entries: dict[int, dict[str, Any]] = {}
    missing: list[int] = []
    for pnum in target_pages:
        e = cs.load_page_cache_entry(cache_dir, pnum)
        if e is None or e.get("doc_sha256_16") != sha16 or e.get("profile") != profile:
            missing.append(pnum)
        else:
            entries[pnum] = e
    return entries, missing


def _export_and_verify(
    *,
    pdf_path: Path,
    report: dict[str, Any],
    cache_dir: Path,
    fmt: str,
    out_pdf_arg: str | None,
    out_text_arg: str | None,
    in_place: bool,
    deskew: bool,
    split_2up: bool,
    password_env: str | None,
    cached_pages_reused: int,
    newly_ocred_pages: int,
    receipt_out: str | None,
) -> int:
    """Assemble requested PDF and/or MD/TXT outputs from cache and run mandatory VerificationReceipt."""
    target_pages = report["target_pages"]
    sha16 = report["sha256_16"]
    profile = report["profile"]
    source_sha_before = report["sha256"]

    entries, missing = _load_target_cache_entries(cache_dir, target_pages, sha16, profile)
    if missing:
        cs.emit_json_stdout(
            cs.make_error_envelope(
                "CACHE_INCOMPLETE",
                cs.EXIT_INVALID_INPUT,
                f"Bộ nhớ đệm chưa đầy đủ cho {len(missing)} trang (ví dụ: {missing[:10]}). "
                "Vui lòng chạy lệnh 'run' trước khi xuất bằng 'export'.",
                {"missing_pages": missing, "cache_dir": str(cache_dir)},
            )
        )
        return cs.EXIT_INVALID_INPUT

    want_pdf = fmt in ("pdf", "both")
    want_md = fmt in ("md", "both")
    want_txt = fmt == "txt"

    written_pdf_path: Path | None = None
    staged_pdf_path: Path | None = None
    backup_path: str | None = None
    geometry_mode = "preserve"
    written_texts: list[tuple[str, Path]] = []

    try:
        if want_pdf:
            dst_pdf = pdf_path if in_place else (Path(out_pdf_arg).resolve() if out_pdf_arg else _default_output_pdf(pdf_path))
            write_res = writer.write_searchable_pdf(
                pdf_path,
                dst_pdf,
                entries,
                target_pages=target_pages,
                password_env=password_env,
                in_place=in_place,
                stage_only=in_place,
                deskew=deskew,
                split_2up=split_2up,
            )
            written_pdf_path = Path(write_res["output_path"])
            if in_place and write_res.get("staged_path"):
                staged_pdf_path = Path(write_res["staged_path"])
            backup_path = write_res.get("backup_path")
            geometry_mode = str(write_res["geometry_mode"])

        if want_md or want_txt:
            import _markdown_exporter as md_exp

            ordered_entries = [entries[p] for p in target_pages]
            if want_md:
                dst_md = Path(out_text_arg).resolve() if out_text_arg else _default_output_text(pdf_path, "md")
                md_text = md_exp.assemble_document_text(ordered_entries, output_format="md")
                cs.atomic_write_text(dst_md, md_text)
                written_texts.append(("md", dst_md))
            if want_txt:
                dst_txt = Path(out_text_arg).resolve() if out_text_arg else _default_output_text(pdf_path, "txt")
                txt_text = md_exp.assemble_document_text(ordered_entries, output_format="txt")
                cs.atomic_write_text(dst_txt, txt_text)
                written_texts.append(("txt", dst_txt))
    except (ValueError, FileNotFoundError) as exc:
        cs.emit_json_stdout(
            cs.make_error_envelope(
                "INVALID_FONT",
                cs.EXIT_INVALID_INPUT,
                str(exc),
                {"vpdf_font_path": os.environ.get("VPDF_FONT_PATH", "").strip() or None},
            )
        )
        return cs.EXIT_INVALID_INPUT
    except PermissionError as exc:
        if staged_pdf_path is not None:
            try:
                staged_pdf_path.unlink(missing_ok=True)
            except OSError:
                pass
        cs.emit_json_stdout(
            cs.make_error_envelope(
                "FILE_LOCKED",
                cs.EXIT_FILE_LOCKED,
                f"Tệp đích đang bị khóa ghi (WinError 32 / đang mở trong trình đọc PDF hoặc đồng bộ DriveFS): {exc.filename or ''}. "
                "Tệp hiện có vẫn an toàn. Vui lòng đóng tệp rồi thử lại hoặc lưu sang tên khác.",
                {"locked_path": str(exc.filename or "")},
            )
        )
        return cs.EXIT_FILE_LOCKED

    verify_pdf_target = staged_pdf_path if staged_pdf_path is not None else written_pdf_path
    receipt = verifier.verify_outputs(
        source_pdf=pdf_path,
        output_pdf=verify_pdf_target,
        output_texts=written_texts,
        profile=profile,
        target_pages=target_pages,
        cache_dir=cache_dir,
        source_sha256_before=source_sha_before,
        routing_counts=report["routing_summary"],
        cached_pages_reused=cached_pages_reused,
        newly_ocred_pages=newly_ocred_pages,
        geometry_mode=geometry_mode,
        expect_split_2up=split_2up,
        in_place_backup=backup_path,
        password_env=password_env,
        clean_temp_on_pass=(staged_pdf_path is None),
    )

    if staged_pdf_path is not None:
        if receipt["status"] != "PASS":
            # Abort atomic swap on verification failure: clean staged file and keep source PDF untouched!
            try:
                staged_pdf_path.unlink(missing_ok=True)
            except OSError:
                pass
            receipt["source_untouched"] = cs.sha256_file(pdf_path) == source_sha_before
            for item in receipt.get("outputs", []):
                if item.get("format") == "pdf":
                    item["output_path"] = str(pdf_path)
            if receipt_out:
                cs.atomic_write_json(Path(receipt_out), receipt)
            cs.emit_json_stdout(receipt)
            return int(receipt["exit_code"])

        try:
            final_bytes = writer.commit_staged_in_place_pdf(staged_pdf_path, pdf_path)
        except PermissionError as exc:
            cs.emit_json_stdout(
                cs.make_error_envelope(
                    "FILE_LOCKED",
                    cs.EXIT_FILE_LOCKED,
                    f"Tệp đích đang bị khóa ghi (WinError 32 / đang mở trong trình đọc PDF hoặc đồng bộ DriveFS): {exc.filename or ''}. "
                    "Tệp hiện có vẫn an toàn. Vui lòng đóng tệp rồi thử lại hoặc lưu sang tên khác.",
                    {"locked_path": str(exc.filename or "")},
                )
            )
            return cs.EXIT_FILE_LOCKED

        for item in receipt.get("outputs", []):
            if item.get("format") == "pdf":
                item["output_path"] = str(pdf_path)
                item["bytes_written"] = max(1, final_bytes)
        receipt["source_untouched"] = False
        receipt["temp_cleaned"] = cs.cleanup_session_temp(report["sha256_8"])

    if receipt_out:
        cs.atomic_write_json(Path(receipt_out), receipt)
    cs.emit_json_stdout(receipt)
    return int(receipt["exit_code"])


def cmd_probe(args: argparse.Namespace) -> int:
    try:
        report = audit.probe_pdf(
            args.pdf,
            pages_spec=args.pages,
            profile=args.profile,
            password_env=args.password_env,
            force_ocr=args.force_ocr,
        )
    except audit.PdfAuthError as exc:
        cs.emit_json_stdout(
            cs.make_error_envelope("AUTH_OR_PERMISSION_BLOCKED", cs.EXIT_AUTH_OR_PERMISSION_BLOCKED, str(exc))
        )
        return cs.EXIT_AUTH_OR_PERMISSION_BLOCKED
    except audit.PdfInputError as exc:
        cs.emit_json_stdout(
            cs.make_error_envelope("INVALID_INPUT", cs.EXIT_INVALID_INPUT, str(exc))
        )
        return cs.EXIT_INVALID_INPUT

    if args.out:
        cs.atomic_write_json(Path(args.out), report)
    cs.emit_json_stdout(report)
    return cs.EXIT_OK


def cmd_run(args: argparse.Namespace) -> int:
    if args.chunk_size < 1:
        cs.emit_json_stdout(
            cs.make_error_envelope("INVALID_INPUT", cs.EXIT_INVALID_INPUT, "--chunk-size phải >= 1.")
        )
        return cs.EXIT_INVALID_INPUT

    pdf_path = Path(args.pdf).resolve()
    try:
        report = audit.probe_pdf(
            pdf_path,
            pages_spec=args.pages,
            profile=args.profile,
            password_env=args.password_env,
            in_place=args.in_place,
            force_ocr=args.force_ocr,
            chunk_size=args.chunk_size,
        )
    except audit.PdfAuthError as exc:
        cs.emit_json_stdout(
            cs.make_error_envelope("AUTH_OR_PERMISSION_BLOCKED", cs.EXIT_AUTH_OR_PERMISSION_BLOCKED, str(exc))
        )
        return cs.EXIT_AUTH_OR_PERMISSION_BLOCKED
    except audit.PdfInputError as exc:
        cs.emit_json_stdout(
            cs.make_error_envelope("INVALID_INPUT", cs.EXIT_INVALID_INPUT, str(exc))
        )
        return cs.EXIT_INVALID_INPUT

    # 1. Enforce /Sig (Exit 4) and modify-restricted (Exit 3) gates
    blocked = _enforce_write_safety_gates(
        report,
        in_place=args.in_place,
        allow_signed_copy=args.allow_signed_copy,
        allow_unlock_copy=args.allow_unlock_copy,
    )
    if blocked is not None:
        code, env_payload = blocked
        cs.emit_json_stdout(env_payload)
        return code

    # 2. Enforce >30 uncached OCR pages or first-time model setup gate (Exit 7)
    uncached_ocr = int(report["cache_status"]["uncached_ocr_pages"])
    models_ready = bool(report["runtime_readiness"]["models_ready"])
    if not args.confirm_heavy and (uncached_ocr > 30 or (uncached_ocr > 0 and not models_ready)):
        reasons: list[str] = []
        if uncached_ocr > 30:
            reasons.append("HEAVY_OCR_OVER_30_PAGES")
        if uncached_ocr > 0 and not models_ready:
            reasons.append("FIRST_TIME_MODEL_SETUP")
        cs.emit_json_stdout(
            cs.make_error_envelope(
                "HEAVY_OR_SETUP_CONSENT_REQUIRED",
                cs.EXIT_HEAVY_OR_SETUP_CONSENT_REQUIRED,
                f"Cần xác nhận người dùng trước khi chạy OCR nặng ({uncached_ocr} trang cần OCR, "
                f"ước tính ~{report['estimates']['estimated_total_seconds']}s trên {report['estimates']['device']}). "
                "Truyền --confirm-heavy sau khi người dùng đồng ý.",
                {
                    "reasons": reasons,
                    "probe_summary": {
                        "page_count": report["page_count"],
                        "routing_summary": report["routing_summary"],
                        "cache_status": report["cache_status"],
                        "runtime_readiness": report["runtime_readiness"],
                        "estimates": report["estimates"],
                    },
                },
            )
        )
        return cs.EXIT_HEAVY_OR_SETUP_CONSENT_REQUIRED

    # 2b. Validate Vietnamese font early before spending time on OCR chunks
    if args.format in ("pdf", "both"):
        try:
            writer.resolve_vietnamese_font_path()
        except (ValueError, FileNotFoundError) as exc:
            cs.emit_json_stdout(
                cs.make_error_envelope(
                    "INVALID_FONT",
                    cs.EXIT_INVALID_INPUT,
                    str(exc),
                    {"vpdf_font_path": os.environ.get("VPDF_FONT_PATH", "").strip() or None},
                )
            )
            return cs.EXIT_INVALID_INPUT

    cache_dir = cs.get_doc_cache_dir(report["sha256_16"], report["profile"], create=True)
    session_dir = cs.get_session_dir(report["sha256_8"], create=True)
    cs.atomic_write_json(session_dir / "probe.json", report)

    cached_pages_reused = int(report["cache_status"]["cached_pages"])

    # 3. Populate non-OCR pages (clean_unicode, legacy_vn, blank) directly in-process
    _populate_non_ocr_cache_entries(pdf_path, report, cache_dir, password_env=args.password_env)

    # 4. Dispatch isolated OCR worker strictly for uncached scanned_image / corrupt_prior_ocr pages
    uncached_ocr_list = [
        int(p["page_num"])
        for p in report["pages"]
        if (not p["cached"]) and p["routing_mode"] in ("scanned_image", "corrupt_prior_ocr")
    ]
    newly_ocred_pages = 0
    if uncached_ocr_list:
        chunks = [
            uncached_ocr_list[i : i + args.chunk_size]
            for i in range(0, len(uncached_ocr_list), args.chunk_size)
        ]
        total_chunks = len(chunks)
        for c_idx, chunk in enumerate(chunks, start=1):
            chunk_out = session_dir / f"chunk_{c_idx:04d}.json"
            try:
                _dispatch_ocr_worker_chunk(
                    pdf_path=pdf_path,
                    chunk_pages=chunk,
                    profile=report["profile"],
                    cache_dir=cache_dir,
                    device=args.device,
                    batch_size=args.batch_size,
                    password_env=args.password_env,
                    chunk_out=chunk_out,
                    offline=bool(report["runtime_readiness"]["worker_env_ready"]),
                    force_ocr=bool(args.force_ocr or report.get("prior_ocr_misaligned_layer")),
                )
            except Exception as exc:
                cs.emit_json_stdout(
                    cs.make_error_envelope(
                        "OCR_WORKER_FAILED",
                        cs.EXIT_INVALID_INPUT,
                        f"Lỗi khi xử lý chặng OCR {c_idx}/{total_chunks}: {exc}",
                        {"chunk": c_idx, "pages": chunk},
                    )
                )
                return cs.EXIT_INVALID_INPUT
            newly_ocred_pages += len(chunk)
            cs.emit_stderr_event(
                {
                    "event": "chunk_progress",
                    "chunk": c_idx,
                    "total_chunks": total_chunks,
                    "pages_done": newly_ocred_pages,
                    "pages_total": len(uncached_ocr_list),
                }
            )

    # 5. Assemble outputs + mandatory VerificationReceipt + %TEMP% cleanup on PASS
    return _export_and_verify(
        pdf_path=pdf_path,
        report=report,
        cache_dir=cache_dir,
        fmt=args.format,
        out_pdf_arg=args.out_pdf,
        out_text_arg=args.out_text,
        in_place=args.in_place,
        deskew=args.deskew,
        split_2up=args.split_2up,
        password_env=args.password_env,
        cached_pages_reused=cached_pages_reused,
        newly_ocred_pages=newly_ocred_pages,
        receipt_out=args.receipt_out,
    )


def cmd_export(args: argparse.Namespace) -> int:
    pdf_path = Path(args.pdf).resolve()
    try:
        report = audit.probe_pdf(
            pdf_path,
            pages_spec=args.pages,
            profile=args.profile,
            password_env=args.password_env,
            in_place=args.in_place,
        )
    except audit.PdfAuthError as exc:
        cs.emit_json_stdout(
            cs.make_error_envelope("AUTH_OR_PERMISSION_BLOCKED", cs.EXIT_AUTH_OR_PERMISSION_BLOCKED, str(exc))
        )
        return cs.EXIT_AUTH_OR_PERMISSION_BLOCKED
    except audit.PdfInputError as exc:
        cs.emit_json_stdout(
            cs.make_error_envelope("INVALID_INPUT", cs.EXIT_INVALID_INPUT, str(exc))
        )
        return cs.EXIT_INVALID_INPUT

    blocked = _enforce_write_safety_gates(
        report,
        in_place=args.in_place,
        allow_signed_copy=args.allow_signed_copy,
        allow_unlock_copy=args.allow_unlock_copy,
    )
    if blocked is not None:
        code, env_payload = blocked
        cs.emit_json_stdout(env_payload)
        return code

    # 2b. Validate Vietnamese font early before spending time on OCR chunks
    if args.format in ("pdf", "both"):
        try:
            writer.resolve_vietnamese_font_path()
        except (ValueError, FileNotFoundError) as exc:
            cs.emit_json_stdout(
                cs.make_error_envelope(
                    "INVALID_FONT",
                    cs.EXIT_INVALID_INPUT,
                    str(exc),
                    {"vpdf_font_path": os.environ.get("VPDF_FONT_PATH", "").strip() or None},
                )
            )
            return cs.EXIT_INVALID_INPUT

    cache_dir = cs.get_doc_cache_dir(report["sha256_16"], report["profile"], create=True)

    # Non-OCR pages can always be populated deterministically in-process without optical OCR
    _populate_non_ocr_cache_entries(pdf_path, report, cache_dir, password_env=args.password_env)

    return _export_and_verify(
        pdf_path=pdf_path,
        report=report,
        cache_dir=cache_dir,
        fmt=args.format,
        out_pdf_arg=args.out_pdf,
        out_text_arg=args.out_text,
        in_place=args.in_place,
        deskew=args.deskew,
        split_2up=args.split_2up,
        password_env=args.password_env,
        cached_pages_reused=int(report["cache_status"]["cached_pages"]),
        newly_ocred_pages=0,
        receipt_out=args.receipt_out,
    )


def cmd_verify(args: argparse.Namespace) -> int:
    src_pdf = Path(args.source_pdf).resolve()
    backup_pdf = Path(args.in_place_backup).resolve() if args.in_place_backup else None
    baseline_pdf = backup_pdf if (backup_pdf is not None and backup_pdf.is_file()) else src_pdf
    try:
        doc, _ = audit.open_pdf_with_password(baseline_pdf, password_env=args.password_env)
        try:
            target_pages = audit.parse_page_spec(args.pages, doc.page_count)
        finally:
            doc.close()
    except audit.PdfAuthError as exc:
        cs.emit_json_stdout(
            cs.make_error_envelope("AUTH_OR_PERMISSION_BLOCKED", cs.EXIT_AUTH_OR_PERMISSION_BLOCKED, str(exc))
        )
        return cs.EXIT_AUTH_OR_PERMISSION_BLOCKED
    except (audit.PdfInputError, ValueError) as exc:
        cs.emit_json_stdout(
            cs.make_error_envelope("INVALID_INPUT", cs.EXIT_INVALID_INPUT, str(exc))
        )
        return cs.EXIT_INVALID_INPUT

    output_texts: list[tuple[str, Path]] = []
    if args.output_text:
        tp = Path(args.output_text).resolve()
        fmt = "txt" if tp.suffix.lower() == ".txt" else "md"
        output_texts.append((fmt, tp))

    receipt = verifier.verify_outputs(
        source_pdf=src_pdf,
        output_pdf=args.output_pdf,
        output_texts=output_texts,
        profile=args.profile,
        target_pages=target_pages,
        geometry_mode="split_2up" if args.expect_split_2up else "preserve",
        expect_split_2up=args.expect_split_2up,
        in_place_backup=args.in_place_backup,
        password_env=args.password_env,
        clean_temp_on_pass=False,
    )
    if args.out:
        cs.atomic_write_json(Path(args.out), receipt)
    cs.emit_json_stdout(receipt)
    return int(receipt["exit_code"])


def _strip_markdown_to_plain_text(md_text: str) -> str:
    """Deterministic Markdown -> plain text NFC fallback when VisionPagePatch.plain_text_nfc is null."""
    lines_out: list[str] = []
    for raw_line in md_text.splitlines():
        line = raw_line.strip()
        if not line:
            lines_out.append("")
            continue
        # Strip ATX headings
        line = re.sub(r"^#{1,6}\s+", "", line)
        # Strip blockquotes
        line = re.sub(r"^>\s*", "", line)
        # Skip pure Markdown table separator lines (| --- | --- |)
        if re.fullmatch(r"\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?", line):
            continue
        # Flatten pipe table rows into tab/space separated text
        if line.startswith("|") and line.endswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            line = " | ".join(cells)
        # Links [label](url) -> label
        line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line)
        # Inline code, bold, italic, strikethrough
        line = re.sub(r"`([^`]+)`", r"\1", line)
        line = re.sub(r"\*\*([^*]+)\*\*", r"\1", line)
        line = re.sub(r"__([^_]+)__", r"\1", line)
        line = re.sub(r"\*([^*]+)\*", r"\1", line)
        line = re.sub(r"~~([^~]+)~~", r"\1", line)
        # LaTeX math delimiters $...$ / $$...$$
        line = line.replace("$$", "").replace("$", "")
        lines_out.append(line.strip())

    plain = vn.normalize_nfc("\n".join(lines_out)).strip()
    if not plain:
        return vn.normalize_nfc(md_text).strip()
    return plain


def cmd_render_flagged(args: argparse.Namespace) -> int:
    pdf_path = Path(args.pdf).resolve()
    try:
        doc, _ = audit.open_pdf_with_password(pdf_path, password_env=args.password_env)
    except audit.PdfAuthError as exc:
        cs.emit_json_stdout(
            cs.make_error_envelope("AUTH_OR_PERMISSION_BLOCKED", cs.EXIT_AUTH_OR_PERMISSION_BLOCKED, str(exc))
        )
        return cs.EXIT_AUTH_OR_PERMISSION_BLOCKED
    except audit.PdfInputError as exc:
        cs.emit_json_stdout(
            cs.make_error_envelope("INVALID_INPUT", cs.EXIT_INVALID_INPUT, str(exc))
        )
        return cs.EXIT_INVALID_INPUT

    try:
        sha8 = cs.sha256_file(pdf_path)[:8]
        try:
            pages = audit.parse_page_spec(args.pages, doc.page_count)
        except ValueError as exc:
            cs.emit_json_stdout(cs.make_error_envelope("INVALID_INPUT", cs.EXIT_INVALID_INPUT, str(exc)))
            return cs.EXIT_INVALID_INPUT

        if args.dpi < 72 or args.dpi > 400:
            cs.emit_json_stdout(
                cs.make_error_envelope("INVALID_INPUT", cs.EXIT_INVALID_INPUT, "--dpi phải nằm trong [72, 400].")
            )
            return cs.EXIT_INVALID_INPUT

        if args.out_dir:
            out_dir = Path(args.out_dir).resolve()
            if not cs.is_within_temp_root(out_dir):
                cs.emit_json_stdout(
                    cs.make_error_envelope(
                        "INVALID_INPUT",
                        cs.EXIT_INVALID_INPUT,
                        f"--out-dir phải nằm bên trong thư mục tạm cô lập ({cs.get_temp_root()}). "
                        f"Từ chối đường dẫn ngoài vùng tạm: {out_dir}",
                        {"temp_root": str(cs.get_temp_root()), "requested_out_dir": str(out_dir)},
                    )
                )
                return cs.EXIT_INVALID_INPUT
            out_dir.mkdir(parents=True, exist_ok=True)
        else:
            out_dir = cs.get_vision_staging_dir(sha8, create=True)

        rendered: list[dict[str, Any]] = []
        for pnum in pages:
            page = doc[pnum - 1]
            pix = page.get_pixmap(dpi=args.dpi, alpha=False)
            png_path = out_dir / f"page_{pnum:04d}.png"
            cs.atomic_write_bytes(png_path, pix.tobytes("png"))
            rendered.append(
                {
                    "page_num": pnum,
                    "png_path": str(png_path),
                    "width_px": pix.width,
                    "height_px": pix.height,
                    "dpi": args.dpi,
                }
            )

        cs.emit_json_stdout(
            {
                "status": "OK",
                "source_path": str(pdf_path),
                "sha256_8": sha8,
                "out_dir": str(out_dir),
                "rendered_pages": rendered,
            }
        )
        return cs.EXIT_OK
    finally:
        doc.close()


def cmd_apply_vision_patch(args: argparse.Namespace) -> int:
    pdf_path = Path(args.pdf).resolve()
    patch_path = Path(args.patch).resolve()

    if not patch_path.is_file():
        cs.emit_json_stdout(
            cs.make_error_envelope("INVALID_INPUT", cs.EXIT_INVALID_INPUT, f"Không tìm thấy tệp patch: {patch_path}")
        )
        return cs.EXIT_INVALID_INPUT

    try:
        patch_doc = cs.read_json_utf8(patch_path)
    except Exception as exc:
        cs.emit_json_stdout(
            cs.make_error_envelope("INVALID_INPUT", cs.EXIT_INVALID_INPUT, f"Tệp patch JSON không hợp lệ: {exc}")
        )
        return cs.EXIT_INVALID_INPUT

    if not isinstance(patch_doc, dict):
        cs.emit_json_stdout(
            cs.make_error_envelope("INVALID_INPUT", cs.EXIT_INVALID_INPUT, "VisionPatchDocument phải là JSON object.")
        )
        return cs.EXIT_INVALID_INPUT

    required_root = {"schema_version", "doc_sha256_16", "profile", "patches"}
    missing_root = sorted(required_root - set(patch_doc.keys()))
    if missing_root:
        cs.emit_json_stdout(
            cs.make_error_envelope(
                "INVALID_INPUT",
                cs.EXIT_INVALID_INPUT,
                f"VisionPatchDocument thiếu trường bắt buộc: {', '.join(missing_root)}.",
            )
        )
        return cs.EXIT_INVALID_INPUT

    extra_root = sorted(set(patch_doc.keys()) - required_root)
    if extra_root:
        cs.emit_json_stdout(
            cs.make_error_envelope(
                "INVALID_INPUT",
                cs.EXIT_INVALID_INPUT,
                f"VisionPatchDocument chứa trường không hợp lệ (additionalProperties=false): {', '.join(extra_root)}.",
            )
        )
        return cs.EXIT_INVALID_INPUT

    if patch_doc.get("schema_version") != "1.0":
        cs.emit_json_stdout(
            cs.make_error_envelope("INVALID_INPUT", cs.EXIT_INVALID_INPUT, "VisionPatchDocument yêu cầu schema_version='1.0'.")
        )
        return cs.EXIT_INVALID_INPUT

    patch_sha16 = patch_doc.get("doc_sha256_16")
    if not isinstance(patch_sha16, str) or not re.fullmatch(r"[0-9a-f]{16}", patch_sha16):
        cs.emit_json_stdout(
            cs.make_error_envelope(
                "INVALID_INPUT",
                cs.EXIT_INVALID_INPUT,
                f"Trường doc_sha256_16 không đúng định dạng 16 ký tự hex thường: {patch_sha16!r}.",
            )
        )
        return cs.EXIT_INVALID_INPUT

    patch_profile = patch_doc.get("profile")
    if not isinstance(patch_profile, str) or patch_profile not in ("balanced", "accurate"):
        cs.emit_json_stdout(
            cs.make_error_envelope(
                "INVALID_INPUT",
                cs.EXIT_INVALID_INPUT,
                f"Trường profile trong VisionPatchDocument không hợp lệ: {patch_profile!r} (chỉ hỗ trợ 'balanced' hoặc 'accurate').",
            )
        )
        return cs.EXIT_INVALID_INPUT

    if args.profile is not None and args.profile != patch_profile:
        cs.emit_json_stdout(
            cs.make_error_envelope(
                "INVALID_INPUT",
                cs.EXIT_INVALID_INPUT,
                f"Tham số --profile ({args.profile!r}) không khớp với profile trong tệp patch ({patch_profile!r}).",
            )
        )
        return cs.EXIT_INVALID_INPUT

    profile = patch_profile

    try:
        report = audit.probe_pdf(
            pdf_path,
            profile=profile,
            password_env=args.password_env,
        )
    except audit.PdfAuthError as exc:
        cs.emit_json_stdout(
            cs.make_error_envelope("AUTH_OR_PERMISSION_BLOCKED", cs.EXIT_AUTH_OR_PERMISSION_BLOCKED, str(exc))
        )
        return cs.EXIT_AUTH_OR_PERMISSION_BLOCKED
    except audit.PdfInputError as exc:
        cs.emit_json_stdout(
            cs.make_error_envelope("INVALID_INPUT", cs.EXIT_INVALID_INPUT, str(exc))
        )
        return cs.EXIT_INVALID_INPUT

    if patch_sha16 != report["sha256_16"]:
        cs.emit_json_stdout(
            cs.make_error_envelope(
                "PATCH_HASH_MISMATCH",
                cs.EXIT_INVALID_INPUT,
                f"Mã băm doc_sha256_16 trong patch ({patch_sha16}) không khớp "
                f"tệp PDF đích ({report['sha256_16']}). Từ chối áp dụng chéo tài liệu.",
            )
        )
        return cs.EXIT_INVALID_INPUT

    patches = patch_doc.get("patches")
    if not isinstance(patches, list) or len(patches) == 0:
        cs.emit_json_stdout(
            cs.make_error_envelope("INVALID_INPUT", cs.EXIT_INVALID_INPUT, "Danh sách patches không được rỗng.")
        )
        return cs.EXIT_INVALID_INPUT

    allowed_patch_keys = {"page_num", "markdown_nfc", "plain_text_nfc", "notes"}
    validated_patches: list[tuple[int, str, str, str | None]] = []
    seen_pages: set[int] = set()
    for item in patches:
        if not isinstance(item, dict):
            cs.emit_json_stdout(cs.make_error_envelope("INVALID_INPUT", cs.EXIT_INVALID_INPUT, "Phần tử patch không hợp lệ."))
            return cs.EXIT_INVALID_INPUT

        extra_item = sorted(set(item.keys()) - allowed_patch_keys)
        if extra_item:
            cs.emit_json_stdout(
                cs.make_error_envelope(
                    "INVALID_INPUT",
                    cs.EXIT_INVALID_INPUT,
                    f"Phần tử patch chứa trường không hợp lệ (additionalProperties=false): {', '.join(extra_item)}.",
                )
            )
            return cs.EXIT_INVALID_INPUT

        pnum = item.get("page_num")
        if type(pnum) is not int or pnum < 1 or pnum > report["page_count"] or pnum in seen_pages:
            cs.emit_json_stdout(
                cs.make_error_envelope(
                    "INVALID_INPUT",
                    cs.EXIT_INVALID_INPUT,
                    f"Số trang patch không hợp lệ hoặc bị trùng: {pnum!r}.",
                )
            )
            return cs.EXIT_INVALID_INPUT
        seen_pages.add(pnum)

        md_raw = item.get("markdown_nfc")
        if not isinstance(md_raw, str) or not md_raw.strip():
            cs.emit_json_stdout(
                cs.make_error_envelope("INVALID_INPUT", cs.EXIT_INVALID_INPUT, f"markdown_nfc rỗng ở trang {pnum}.")
            )
            return cs.EXIT_INVALID_INPUT
        md_nfc = vn.normalize_nfc(md_raw).strip()

        pt_raw = item.get("plain_text_nfc")
        if pt_raw is not None and not isinstance(pt_raw, str):
            cs.emit_json_stdout(
                cs.make_error_envelope(
                    "INVALID_INPUT",
                    cs.EXIT_INVALID_INPUT,
                    f"plain_text_nfc ở trang {pnum} phải là chuỗi hoặc null.",
                )
            )
            return cs.EXIT_INVALID_INPUT
        if isinstance(pt_raw, str) and pt_raw.strip():
            plain_nfc = vn.normalize_nfc(pt_raw).strip()
        else:
            plain_nfc = _strip_markdown_to_plain_text(md_nfc)

        notes = item.get("notes")
        if notes is not None and not isinstance(notes, str):
            cs.emit_json_stdout(
                cs.make_error_envelope(
                    "INVALID_INPUT",
                    cs.EXIT_INVALID_INPUT,
                    f"notes ở trang {pnum} phải là chuỗi hoặc null.",
                )
            )
            return cs.EXIT_INVALID_INPUT
        notes_nfc = vn.normalize_nfc(notes).strip() if isinstance(notes, str) and notes.strip() else None

        validated_patches.append((pnum, md_nfc, plain_nfc, notes_nfc))

    target_pages = report["target_pages"]
    check_pages = sorted(set(target_pages) | {p for p, _, _, _ in validated_patches})
    non_ocr_pages = {
        int(p["page_num"])
        for p in report["pages"]
        if p["routing_mode"] in ("clean_unicode", "legacy_vn", "blank")
    }
    cache_dir = cs.get_doc_cache_dir(report["sha256_16"], profile, create=False)

    # Pre-validate that ALL OCR pages (both target_pages and patched pages) exist in cache
    # BEFORE writing ANY non-OCR entry or vision_override file to disk (zero partial mutation on Exit 2).
    pre_entries, pre_missing = _load_target_cache_entries(
        cache_dir, check_pages, report["sha256_16"], profile
    )
    missing_ocr = [p for p in pre_missing if p not in non_ocr_pages]
    if missing_ocr:
        cs.emit_json_stdout(
            cs.make_error_envelope(
                "CACHE_INCOMPLETE",
                cs.EXIT_INVALID_INPUT,
                f"Bộ nhớ đệm chưa đầy đủ cho {len(missing_ocr)} trang OCR (ví dụ: {missing_ocr[:10]}). "
                "Chưa thay đổi bản ghi bộ nhớ đệm nào; vui lòng chạy 'run' trước khi áp dụng Vision patch.",
                {"missing_pages": missing_ocr, "cache_dir": str(cache_dir)},
            )
        )
        return cs.EXIT_INVALID_INPUT

    cache_dir.mkdir(parents=True, exist_ok=True)
    _populate_non_ocr_cache_entries(pdf_path, report, cache_dir, password_env=args.password_env)

    # Verify 100% cache completeness for ALL target_pages and ALL patched pages BEFORE saving any override
    entries, missing = _load_target_cache_entries(cache_dir, check_pages, report["sha256_16"], profile)
    if missing:
        cs.emit_json_stdout(
            cs.make_error_envelope(
                "CACHE_INCOMPLETE",
                cs.EXIT_INVALID_INPUT,
                f"Bộ nhớ đệm chưa đủ trang để áp dụng Vision patch và tái xuất: {missing[:10]}",
                {"missing_pages": missing, "cache_dir": str(cache_dir)},
            )
        )
        return cs.EXIT_INVALID_INPUT

    now_iso = cs.utc_now_iso()
    for pnum, md_nfc, plain_nfc, notes_nfc in validated_patches:
        entry = entries[pnum]
        entry["vision_override"] = {
            "markdown_nfc": md_nfc,
            "plain_text_nfc": plain_nfc,
            "applied_at_utc": now_iso,
            "notes": notes_nfc,
        }
        entry["updated_at_utc"] = now_iso
        cs.save_page_cache_entry(cache_dir, entry)

    import _markdown_exporter as md_exp

    ordered_entries = [entries[p] for p in target_pages]
    written_texts: list[tuple[str, Path]] = []
    re_export = args.re_export
    try:
        if re_export in ("md", "both"):
            if args.out_text:
                out_t = Path(args.out_text).resolve()
                dst_md = out_t if re_export == "md" else out_t.with_suffix(".md")
            else:
                dst_md = _default_output_text(pdf_path, "md")
            cs.atomic_write_text(dst_md, md_exp.assemble_document_text(ordered_entries, output_format="md"))
            written_texts.append(("md", dst_md))
        if re_export in ("txt", "both"):
            if args.out_text:
                out_t = Path(args.out_text).resolve()
                dst_txt = out_t if re_export == "txt" else out_t.with_suffix(".txt")
            else:
                dst_txt = _default_output_text(pdf_path, "txt")
            cs.atomic_write_text(dst_txt, md_exp.assemble_document_text(ordered_entries, output_format="txt"))
            written_texts.append(("txt", dst_txt))
    except PermissionError as exc:
        cs.emit_json_stdout(
            cs.make_error_envelope(
                "FILE_LOCKED",
                cs.EXIT_FILE_LOCKED,
                f"Tệp văn bản đích đang bị khóa ghi: {exc.filename or ''}.",
                {"locked_path": str(exc.filename or "")},
            )
        )
        return cs.EXIT_FILE_LOCKED

    receipt = verifier.verify_outputs(
        source_pdf=pdf_path,
        output_pdf=None,
        output_texts=written_texts,
        profile=profile,
        target_pages=target_pages,
        cache_dir=cache_dir,
        source_sha256_before=report["sha256"],
        routing_counts=report["routing_summary"],
        cached_pages_reused=int(report["cache_status"]["cached_pages"]),
        newly_ocred_pages=0,
        password_env=args.password_env,
        clean_temp_on_pass=True,
    )
    if args.receipt_out:
        cs.atomic_write_json(Path(args.receipt_out), receipt)
    cs.emit_json_stdout(receipt)
    return int(receipt["exit_code"])


class _JsonVersionAction(argparse.Action):
    """Emit canonical CliVersionInfo JSON and exit 0 before subcommand validation."""

    def __init__(
        self,
        option_strings: list[str],
        dest: str = argparse.SUPPRESS,
        default: Any = argparse.SUPPRESS,
        help: str = "Show CLI version information as JSON and exit",
    ) -> None:
        super().__init__(
            option_strings=option_strings,
            dest=dest,
            default=default,
            nargs=0,
            help=help,
        )

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> NoReturn:
        cs.emit_json_stdout(
            {
                "schema_version": "1.0",
                "tool": "v-pdf-ocr",
                "tool_version": cs.TOOL_VERSION,
            }
        )
        parser.exit(cs.EXIT_OK)


class _JsonArgumentParser(argparse.ArgumentParser):
    """ArgumentParser subclass emitting canonical CliErrorEnvelope JSON on stdout for CLI arg errors."""

    def error(self, message: str) -> NoReturn:
        cs.emit_json_stdout(
            cs.make_error_envelope(
                "INVALID_INPUT",
                cs.EXIT_INVALID_INPUT,
                f"Tham số dòng lệnh không hợp lệ: {message}",
                {"prog": self.prog, "argparse_error": message},
            )
        )
        self.exit(cs.EXIT_INVALID_INPUT)


def build_parser() -> argparse.ArgumentParser:
    parser = _JsonArgumentParser(
        prog="vpdf_ocr.py",
        description="V-PDF OCR — Vietnamese Scanned Book & Document PDF OCR CLI",
    )
    parser.add_argument(
        "-V",
        "--version",
        action=_JsonVersionAction,
    )
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_JsonArgumentParser)

    # probe
    p_probe = sub.add_parser("probe", help="Read-only pre-flight inspection (ProbeReport JSON)")
    p_probe.add_argument("--pdf", required=True)
    p_probe.add_argument("--pages", default=None)
    p_probe.add_argument("--profile", choices=["balanced", "accurate"], default="balanced")
    p_probe.add_argument("--password-env", default=None)
    p_probe.add_argument("--force-ocr", action="store_true")
    p_probe.add_argument("--out", default=None)
    p_probe.set_defaults(func=cmd_probe)

    # run
    p_run = sub.add_parser("run", help="End-to-end resumable chunked OCR + export + verify")
    p_run.add_argument("--pdf", required=True)
    p_run.add_argument("--format", choices=["pdf", "md", "txt", "both"], default="pdf")
    p_run.add_argument("--out-pdf", default=None)
    p_run.add_argument("--out-text", default=None)
    p_run.add_argument("--profile", choices=["balanced", "accurate"], default="balanced")
    p_run.add_argument("--pages", default=None)
    p_run.add_argument("--chunk-size", type=int, default=80)
    p_run.add_argument("--device", choices=["auto", "cuda", "cpu"], default="auto")
    p_run.add_argument("--batch-size", type=int, default=24)
    p_run.add_argument("--confirm-heavy", action="store_true")
    p_run.add_argument("--in-place", action="store_true")
    p_run.add_argument("--allow-signed-copy", action="store_true")
    p_run.add_argument("--allow-unlock-copy", action="store_true")
    p_run.add_argument("--deskew", action="store_true")
    p_run.add_argument("--split-2up", action="store_true")
    p_run.add_argument("--force-ocr", action="store_true")
    p_run.add_argument("--password-env", default=None)
    p_run.add_argument("--receipt-out", default=None)
    p_run.set_defaults(func=cmd_run)

    # export
    p_exp = sub.add_parser("export", help="Zero-re-OCR deliverable generation from cache")
    p_exp.add_argument("--pdf", required=True)
    p_exp.add_argument("--format", choices=["pdf", "md", "txt", "both"], required=True)
    p_exp.add_argument("--profile", choices=["balanced", "accurate"], default="balanced")
    p_exp.add_argument("--pages", default=None)
    p_exp.add_argument("--out-pdf", default=None)
    p_exp.add_argument("--out-text", default=None)
    p_exp.add_argument("--in-place", action="store_true")
    p_exp.add_argument("--allow-signed-copy", action="store_true")
    p_exp.add_argument("--allow-unlock-copy", action="store_true")
    p_exp.add_argument("--deskew", action="store_true")
    p_exp.add_argument("--split-2up", action="store_true")
    p_exp.add_argument("--password-env", default=None)
    p_exp.add_argument("--receipt-out", default=None)
    p_exp.set_defaults(func=cmd_export)

    # verify
    p_ver = sub.add_parser("verify", help="Deterministic post-write VerificationReceipt audit")
    p_ver.add_argument("--source-pdf", required=True)
    p_ver.add_argument("--output-pdf", default=None)
    p_ver.add_argument("--output-text", default=None)
    p_ver.add_argument("--profile", choices=["balanced", "accurate"], default="balanced")
    p_ver.add_argument("--pages", default=None)
    p_ver.add_argument("--expect-split-2up", action="store_true")
    p_ver.add_argument("--in-place-backup", default=None)
    p_ver.add_argument("--password-env", default=None)
    p_ver.add_argument("--out", default=None)
    p_ver.set_defaults(func=cmd_verify)

    # render-flagged
    p_rf = sub.add_parser("render-flagged", help="Opt-in Vision staging PNG renders inside %%TEMP%%")
    p_rf.add_argument("--pdf", required=True)
    p_rf.add_argument("--pages", required=True)
    p_rf.add_argument("--out-dir", default=None)
    p_rf.add_argument("--dpi", type=int, default=200)
    p_rf.add_argument("--password-env", default=None)
    p_rf.set_defaults(func=cmd_render_flagged)

    # apply-vision-patch
    p_vp = sub.add_parser("apply-vision-patch", help="Merge user-approved VisionPatchDocument into cache")
    p_vp.add_argument("--pdf", required=True)
    p_vp.add_argument("--patch", required=True)
    p_vp.add_argument("--profile", choices=["balanced", "accurate"], default=None)
    p_vp.add_argument("--re-export", choices=["md", "txt", "both"], default="md")
    p_vp.add_argument("--out-text", default=None)
    p_vp.add_argument("--password-env", default=None)
    p_vp.add_argument("--receipt-out", default=None)
    p_vp.set_defaults(func=cmd_apply_vision_patch)

    return parser


def main(argv: list[str] | None = None) -> int:
    cs.configure_utf8_stdio()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else cs.EXIT_INVALID_INPUT
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
