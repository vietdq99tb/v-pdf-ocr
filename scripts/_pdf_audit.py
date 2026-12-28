"""Read-only pre-flight PDF auditor: integrity checks, 3-layer /Sig detection,
--password-env encryption audit, 5-state per-page routing, 2-up detection,
runtime/GPU readiness check, 1-shot gate, and duration estimation.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pymupdf

import _cache_store as cs
import _vn_text as vn


class PdfInputError(Exception):
    """Raised on missing, unreadable, non-PDF, or malformed input arguments (Exit 2)."""


class PdfAuthError(Exception):
    """Raised on missing or invalid open password (Exit 3)."""


def parse_page_spec(spec: str | None, page_count: int) -> list[int]:
    """Parse 1-based page specification like '1-12,40-50', '18-', or '-3' into sorted unique pages."""
    if page_count < 1:
        raise ValueError("Tệp PDF không có trang nào hợp lệ.")
    if spec is None:
        return list(range(1, page_count + 1))
    if not isinstance(spec, str) or not spec.strip():
        raise ValueError("Dải trang --pages không được rỗng.")

    pages: set[int] = set()
    parts = [p.strip() for p in spec.split(",")]
    if any(not p for p in parts):
        raise ValueError(f"Dải trang chứa phần tử rỗng không hợp lệ: {spec!r}")

    for part in parts:
        if "-" in part:
            pieces = part.split("-")
            if len(pieces) != 2:
                raise ValueError(f"Định dạng dải trang không hợp lệ: {part!r}")
            left_s, right_s = pieces[0].strip(), pieces[1].strip()
            if not left_s and not right_s:
                raise ValueError(f"Dải trang trần '-' không hợp lệ: {part!r}")
            if left_s and not right_s:
                raw_lo = int(left_s)
                if raw_lo < 1:
                    raise ValueError(f"Số trang phải >= 1: {part!r}")
                raw_hi = page_count
            elif not left_s and right_s:
                raw_hi = int(right_s)
                if raw_hi < 1:
                    raise ValueError(f"Số trang phải >= 1: {part!r}")
                raw_lo = 1
            else:
                raw_lo = int(left_s)
                raw_hi = int(right_s)
                if raw_lo < 1 or raw_hi < 1:
                    raise ValueError(f"Số trang phải >= 1: {part!r}")
                if raw_lo > raw_hi:
                    raise ValueError(f"Dải trang ngược không hợp lệ ({raw_lo} > {raw_hi}): {part!r}")
            lo = max(1, raw_lo)
            hi = min(page_count, raw_hi)
            if lo <= hi:
                pages.update(range(lo, hi + 1))
        else:
            p = int(part)
            if p < 1:
                raise ValueError(f"Số trang phải >= 1: {part!r}")
            if 1 <= p <= page_count:
                pages.add(p)

    if not pages:
        raise ValueError(
            f"Không có trang nào nằm trong phạm vi 1..{page_count} cho dải trang {spec!r}."
        )
    return sorted(pages)


def open_pdf_with_password(
    pdf_path: Path | str,
    password_env: str | None = None,
) -> tuple[pymupdf.Document, dict[str, Any]]:
    """Validate file header, open PDF, authenticate via ephemeral env var, and return (doc, EncryptionAudit)."""
    path = Path(pdf_path)
    if not path.is_file():
        raise PdfInputError(f"Không tìm thấy tệp PDF đầu vào: {path}")
    size = path.stat().st_size
    if size <= 0:
        raise PdfInputError(f"Tệp PDF đầu vào rỗng (0 byte): {path}")

    with open(path, "rb") as fh:
        head = fh.read(1024)
    if b"%PDF-" not in head:
        raise PdfInputError(f"Tệp đầu vào không đúng định dạng PDF (%PDF-): {path}")

    try:
        doc = pymupdf.open(str(path))
    except Exception as exc:
        raise PdfInputError(f"Không thể mở tệp PDF (tệp có thể bị hỏng hoặc cắt cụt): {exc}") from exc

    was_locked = bool(doc.is_encrypted)
    has_encryption_dict = bool((doc.metadata or {}).get("encryption"))
    is_encrypted = bool(was_locked or has_encryption_dict)
    password_supplied = False
    if password_env:
        pw_val = os.environ.get(password_env)
        if pw_val is not None and pw_val != "":
            password_supplied = True
            if is_encrypted:
                auth_result = doc.authenticate(pw_val)
                if was_locked and auth_result == 0:
                    doc.close()
                    raise PdfAuthError(
                        "Mật khẩu mở tệp PDF không đúng. Vui lòng kiểm tra lại biến môi trường mật khẩu phiên."
                    )

    if doc.is_encrypted:
        doc.close()
        raise PdfAuthError(
            "Tệp PDF được khóa bằng mật khẩu mở. Vui lòng cung cấp mật khẩu phiên tạm qua --password-env VPDF_PASSWORD."
        )

    # Re-check metadata after unlock so is_encrypted reflects original encryption status
    is_encrypted = bool(is_encrypted or bool((doc.metadata or {}).get("encryption")))

    if doc.page_count < 1:
        doc.close()
        raise PdfInputError("Tệp PDF không chứa trang nào hợp lệ (page_count == 0).")

    can_modify = True
    if is_encrypted:
        try:
            can_modify = bool(doc.permissions & pymupdf.PDF_PERM_MODIFY)
        except Exception:
            can_modify = False

    enc_audit = {
        "is_encrypted": is_encrypted,
        "needs_password": bool(doc.is_encrypted),
        "password_supplied": password_supplied,
        "can_modify": can_modify,
    }
    return doc, enc_audit


def audit_signatures(doc: pymupdf.Document) -> dict[str, Any]:
    """Perform 3-layer PDF digital signature audit per Constitution Principle I & FR-015.

    Layer 1 (catalog_perms_sig): Catalog /Perms (/DocMDP, /UR3, /UR) or /SigFlags > 0.
    Layer 2 (acroform_sig_count): Recursive AcroForm /Fields -> /Kids with /FT == /Sig.
    Layer 3 (widget_sig_pages): Page widget annotations with /FT == /Sig or signature type.
    Cross-check (byterange_sig_detected): /Type /Sig, /DocTimeStamp, or /ByteRange + /Contents.
    """
    catalog_perms_sig = False
    try:
        sf = doc.get_sigflags()
        if sf and int(sf) > 0:
            catalog_perms_sig = True
    except Exception:
        pass

    try:
        cat_xref = doc.pdf_catalog()
        pk, pv = doc.xref_get_key(cat_xref, "Perms")
        if pk == "xref":
            perms_xref = int(str(pv).split()[0])
            for lock_key in ("DocMDP", "UR3", "UR"):
                lk, _ = doc.xref_get_key(perms_xref, lock_key)
                if lk != "null":
                    catalog_perms_sig = True
                    break
        elif pk == "dict":
            for lock_key in ("DocMDP", "UR3", "UR"):
                lk, _ = doc.xref_get_key(cat_xref, f"Perms/{lock_key}")
                if lk != "null":
                    catalog_perms_sig = True
                    break
    except Exception:
        pass

    # Layer 2: Cycle-safe recursive AcroForm /Fields walk
    acroform_sig_count = 0
    try:
        cat_xref = doc.pdf_catalog()
        af_k, af_v = doc.xref_get_key(cat_xref, "AcroForm")
        fields_refs: list[int] = []
        if af_k == "xref":
            af_xref = int(str(af_v).split()[0])
            sf_k, sf_v = doc.xref_get_key(af_xref, "SigFlags")
            if sf_k == "int" and int(sf_v) > 0:
                catalog_perms_sig = True
            fk, fv = doc.xref_get_key(af_xref, "Fields")
            if fk == "array":
                fields_refs = [int(m.group(1)) for m in re.finditer(r"(\d+)\s+0\s+R", str(fv))]
            elif fk == "xref":
                arr_xref = int(str(fv).split()[0])
                fields_refs = [
                    int(m.group(1))
                    for m in re.finditer(r"(\d+)\s+0\s+R", doc.xref_object(arr_xref, compressed=False))
                ]
        elif af_k == "dict":
            fk, fv = doc.xref_get_key(cat_xref, "AcroForm/Fields")
            if fk == "array":
                fields_refs = [int(m.group(1)) for m in re.finditer(r"(\d+)\s+0\s+R", str(fv))]

        visited: set[int] = set()

        def _walk_field(fxref: int, inherited_ft: str | None) -> None:
            nonlocal acroform_sig_count
            if fxref <= 0 or fxref in visited:
                return
            visited.add(fxref)
            ft_k, ft_v = doc.xref_get_key(fxref, "FT")
            own_ft = str(ft_v) if ft_k == "name" else None
            eff_ft = own_ft or inherited_ft
            kids_k, kids_v = doc.xref_get_key(fxref, "Kids")
            kid_refs: list[int] = []
            if kids_k == "array":
                kid_refs = [int(m.group(1)) for m in re.finditer(r"(\d+)\s+0\s+R", str(kids_v))]
            elif kids_k == "xref":
                k_arr_xref = int(str(kids_v).split()[0])
                kid_refs = [
                    int(m.group(1))
                    for m in re.finditer(r"(\d+)\s+0\s+R", doc.xref_object(k_arr_xref, compressed=False))
                ]
            if kid_refs:
                for kr in kid_refs:
                    _walk_field(kr, eff_ft)
            elif eff_ft == "/Sig":
                acroform_sig_count += 1

        for ref in fields_refs:
            _walk_field(ref, None)
    except Exception:
        pass

    # Layer 3: Page widget annotations
    widget_sig_pages_set: set[int] = set()
    for p_idx in range(doc.page_count):
        page = doc[p_idx]
        found_on_page = False
        try:
            widgets = page.widgets()
            if widgets:
                for w in widgets:
                    if (
                        getattr(w, "field_type", None) == pymupdf.PDF_WIDGET_TYPE_SIGNATURE
                        or bool(getattr(w, "is_signed", False))
                    ):
                        found_on_page = True
                        break
        except Exception:
            pass
        if not found_on_page:
            try:
                ak, av = doc.xref_get_key(page.xref, "Annots")
                annot_refs: list[int] = []
                if ak == "array":
                    annot_refs = [int(m.group(1)) for m in re.finditer(r"(\d+)\s+0\s+R", str(av))]
                elif ak == "xref":
                    axref = int(str(av).split()[0])
                    annot_refs = [
                        int(m.group(1))
                        for m in re.finditer(r"(\d+)\s+0\s+R", doc.xref_object(axref, compressed=False))
                    ]
                for ar in annot_refs:
                    ft_k, ft_v = doc.xref_get_key(ar, "FT")
                    if ft_k == "name" and ft_v == "/Sig":
                        found_on_page = True
                        break
            except Exception:
                pass
        if found_on_page:
            widget_sig_pages_set.add(p_idx + 1)

    # Cross-check: /Type /Sig, /DocTimeStamp, /ByteRange + /Contents across xrefs
    byterange_sig_detected = False
    try:
        xref_len = doc.xref_length()
        for xref in range(1, xref_len):
            t_k, t_v = doc.xref_get_key(xref, "Type")
            sf_k, sf_v = doc.xref_get_key(xref, "SubFilter")
            br_k, _ = doc.xref_get_key(xref, "ByteRange")
            ct_k, _ = doc.xref_get_key(xref, "Contents")
            if (
                (t_k == "name" and t_v in ("/Sig", "/DocTimeStamp"))
                or (sf_k == "name" and sf_v == "/ETSI.RFC3161")
                or (br_k != "null" and ct_k != "null")
            ):
                byterange_sig_detected = True
                break
    except Exception:
        pass

    widget_sig_pages = sorted(widget_sig_pages_set)
    has_signature = bool(
        catalog_perms_sig
        or acroform_sig_count > 0
        or len(widget_sig_pages) > 0
        or byterange_sig_detected
    )
    return {
        "has_signature": has_signature,
        "catalog_perms_sig": catalog_perms_sig,
        "acroform_sig_count": acroform_sig_count,
        "widget_sig_pages": widget_sig_pages,
        "byterange_sig_detected": byterange_sig_detected,
    }


def detect_2up_candidate(
    page: pymupdf.Page,
    lines: list[dict[str, Any]] | None = None,
) -> bool:
    """Detect whether a page exhibits landscape 2-up spread geometry."""
    rect = page.rect
    w = float(rect.width)
    h = float(rect.height)
    if h <= 0 or w <= 0:
        return False
    aspect = w / h
    if aspect < 1.25:
        return False
    if lines:
        body = [
            ln
            for ln in lines
            if 0.12 * h <= ((ln["bbox_pt"][1] + ln["bbox_pt"][3]) * 0.5) <= 0.88 * h
        ]
        if len(body) >= 4:
            left_x = 0.45 * w
            right_x = 0.55 * w
            crossing = sum(
                1 for ln in body if ln["bbox_pt"][0] < left_x and ln["bbox_pt"][2] > right_x
            )
            left_cnt = sum(1 for ln in body if ln["bbox_pt"][2] <= 0.52 * w)
            right_cnt = sum(1 for ln in body if ln["bbox_pt"][0] >= 0.48 * w)
            if (crossing / len(body)) <= 0.10 and left_cnt >= 1 and right_cnt >= 1:
                return True
            if (crossing / len(body)) > 0.50:
                return False
    return True


def _find_uv_binary() -> str | None:
    found = shutil.which("uv")
    if found:
        return found
    home_uv = Path.home() / ".local" / "bin" / ("uv.exe" if os.name == "nt" else "uv")
    if home_uv.is_file():
        return str(home_uv)
    return None


def _probe_nvidia_gpu() -> tuple[bool, str | None, float | None]:
    """Fast GPU detection via nvidia-smi without importing torch."""
    smi = shutil.which("nvidia-smi")
    if not smi:
        return False, None, None
    try:
        res = subprocess.run(
            [smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return False, None, None
        first_line = res.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in first_line.split(",")]
        if len(parts) >= 2:
            name = parts[0]
            vram_mb = float(parts[1])
            return True, name, round(vram_mb / 1024.0, 2)
    except Exception:
        pass
    return False, None, None


def _check_local_models_cached(profile: str) -> bool:
    """Check whether VietOCR model weights for the profile appear cached locally."""
    model_name = "vgg_transformer.pth" if profile == "accurate" else "vgg_seq2seq.pth"
    candidates: list[Path] = [
        Path.home() / ".cache" / "vietocr" / model_name,
        cs.get_cache_root().parent / "models" / model_name,
        Path(os.environ.get("TEMP", "")) / model_name if os.environ.get("TEMP") else Path(""),
    ]
    # Also check standard tempfile dir where vietocr downloads weights by default
    import tempfile as _tf

    candidates.append(Path(_tf.gettempdir()) / model_name)
    for c in candidates:
        try:
            if c and c.is_file() and c.stat().st_size > 1024:
                return True
        except OSError:
            continue
    return False


def probe_runtime_readiness(profile: str = "balanced") -> dict[str, Any]:
    """Check isolated uv worker and model readiness without mutating or downloading anything."""
    mock_val = os.environ.get("VPDF_OCR_MOCK_BACKEND", "").strip()
    if mock_val and mock_val != "0":
        models_ready = os.environ.get("VPDF_MOCK_MODELS_READY", "1").strip() != "0"
        cuda_mock = os.environ.get("VPDF_MOCK_CUDA", "0").strip() == "1"
        return {
            "uv_available": True,
            "worker_env_ready": models_ready,
            "models_ready": models_ready,
            "cuda_available": cuda_mock,
            "gpu_name": "NVIDIA GeForce GTX 1660 SUPER" if cuda_mock else None,
            "vram_gb": 6.0 if cuda_mock else None,
        }

    uv_bin = _find_uv_binary()
    uv_available = uv_bin is not None
    models_ready = _check_local_models_cached(profile)
    cuda_available, gpu_name, vram_gb = _probe_nvidia_gpu()
    return {
        "uv_available": uv_available,
        "worker_env_ready": uv_available and models_ready,
        "models_ready": models_ready,
        "cuda_available": cuda_available,
        "gpu_name": gpu_name,
        "vram_gb": vram_gb,
    }


def estimate_runtime(
    uncached_ocr_pages: int,
    profile: str,
    readiness: dict[str, Any],
) -> dict[str, Any]:
    """Estimate OCR duration based on detected hardware and recognition profile."""
    if readiness.get("cuda_available"):
        device = "cuda_fp16"
        sec_per_page = 0.65 if profile == "balanced" else 1.35
    else:
        device = "cpu"
        sec_per_page = 3.2 if profile == "balanced" else 6.5
    total = round(max(0, int(uncached_ocr_pages)) * sec_per_page, 2)
    return {
        "device": device,
        "seconds_per_ocr_page": sec_per_page,
        "estimated_total_seconds": total,
    }


def probe_pdf(
    pdf_path: Path | str,
    *,
    pages_spec: str | None = None,
    profile: str = "balanced",
    password_env: str | None = None,
    in_place: bool = False,
) -> dict[str, Any]:
    """Run full read-only pre-flight inspection returning a canonical ProbeReport."""
    if profile not in ("balanced", "accurate"):
        raise PdfInputError(f"Profile không hợp lệ: {profile!r}. Chỉ hỗ trợ 'balanced' hoặc 'accurate'.")

    resolved_path = Path(pdf_path).resolve()
    doc, encryption_audit = open_pdf_with_password(resolved_path, password_env=password_env)
    try:
        file_size_bytes = resolved_path.stat().st_size
        full_sha = cs.sha256_file(resolved_path)
        sha8 = full_sha[:8]
        sha16 = full_sha[:16]
        page_count = doc.page_count

        try:
            target_pages = parse_page_spec(pages_spec, page_count)
        except ValueError as exc:
            raise PdfInputError(str(exc)) from exc

        signature_audit = audit_signatures(doc)
        cache_dir = cs.get_doc_cache_dir(sha16, profile, create=False)
        cached_set = cs.list_cached_pages(cache_dir, expected_sha256_16=sha16, expected_profile=profile)

        counts = {
            "clean_unicode": 0,
            "legacy_vn": 0,
            "scanned_image": 0,
            "corrupt_prior_ocr": 0,
            "blank": 0,
        }
        page_items: list[dict[str, Any]] = []
        spread_2up_pages: list[int] = []
        cached_pages = 0
        uncached_ocr_pages = 0
        uncached_non_ocr_pages = 0

        for pnum in target_pages:
            page = doc[pnum - 1]
            mode, legacy_enc, _metrics = vn.classify_page_text_health(page)
            counts[mode] += 1

            lines_for_2up: list[dict[str, Any]] | None = None
            if mode in ("clean_unicode", "legacy_vn"):
                lines_for_2up, _ = vn.extract_page_lines_decoded(page)
            is_2up = detect_2up_candidate(page, lines_for_2up)
            if is_2up:
                spread_2up_pages.append(pnum)

            is_cached = pnum in cached_set
            if is_cached:
                cached_pages += 1
            elif mode in ("scanned_image", "corrupt_prior_ocr"):
                uncached_ocr_pages += 1
            else:
                uncached_non_ocr_pages += 1

            rect = page.rect
            rot = int(page.rotation) % 360
            if rot not in (0, 90, 180, 270):
                rot = 0

            page_items.append(
                {
                    "page_num": pnum,
                    "routing_mode": mode,
                    "legacy_encoding": legacy_enc,
                    "width_pt": round(float(rect.width), 2),
                    "height_pt": round(float(rect.height), 2),
                    "rotation_deg": rot,
                    "is_2up_candidate": is_2up,
                    "cached": is_cached,
                }
            )

        routing_summary = {
            "clean_unicode": counts["clean_unicode"],
            "legacy_vn": counts["legacy_vn"],
            "scanned_image": counts["scanned_image"],
            "corrupt_prior_ocr": counts["corrupt_prior_ocr"],
            "blank": counts["blank"],
            "ocr_pages_total": counts["scanned_image"] + counts["corrupt_prior_ocr"],
        }

        spread_2up_detected = bool(
            target_pages and (len(spread_2up_pages) / len(target_pages)) >= 0.25
        )
        cache_status = {
            "cache_dir": str(cache_dir),
            "cached_pages": cached_pages,
            "uncached_ocr_pages": uncached_ocr_pages,
            "uncached_non_ocr_pages": uncached_non_ocr_pages,
        }
        runtime_readiness = probe_runtime_readiness(profile=profile)

        consent_reasons: list[str] = []
        if uncached_ocr_pages > 30:
            consent_reasons.append("HEAVY_OCR_OVER_30_PAGES")
        if not runtime_readiness["models_ready"]:
            consent_reasons.append("FIRST_TIME_MODEL_SETUP")
        if signature_audit["has_signature"]:
            consent_reasons.append("SIGNATURE_PRESENT")
        if encryption_audit["needs_password"] or not encryption_audit["can_modify"]:
            consent_reasons.append("MODIFY_RESTRICTED")
        if in_place:
            consent_reasons.append("IN_PLACE_REQUESTED")

        one_shot_eligible = len(consent_reasons) == 0
        estimates = estimate_runtime(uncached_ocr_pages, profile, runtime_readiness)

        return {
            "schema_version": "1.0",
            "source_path": str(resolved_path),
            "sha256": full_sha,
            "sha256_8": sha8,
            "sha256_16": sha16,
            "file_size_bytes": file_size_bytes,
            "page_count": page_count,
            "target_pages": target_pages,
            "profile": profile,
            "encryption_audit": encryption_audit,
            "signature_audit": signature_audit,
            "routing_summary": routing_summary,
            "pages": page_items,
            "spread_2up_detected": spread_2up_detected,
            "spread_2up_pages": spread_2up_pages,
            "cache_status": cache_status,
            "runtime_readiness": runtime_readiness,
            "one_shot_eligible": one_shot_eligible,
            "consent_gate_reasons": consent_reasons,
            "estimates": estimates,
        }
    finally:
        doc.close()
