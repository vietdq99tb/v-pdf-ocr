"""Read-only pre-flight PDF auditor: integrity checks, 3-layer /Sig detection,
--password-env encryption audit, 5-state per-page routing, 2-up detection,
runtime/GPU readiness check, 1-shot gate, and duration estimation.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import statistics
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
            try:
                if doc.xref_is_image(xref) or doc.xref_is_font(xref):
                    continue
            except Exception:
                pass
            if doc.xref_is_stream(xref):
                try:
                    raw_obj = doc.xref_object(xref, compressed=False)
                except Exception:
                    raw_obj = ""
                if (
                    "/Sig" not in raw_obj
                    and "/DocTimeStamp" not in raw_obj
                    and "/ETSI.RFC3161" not in raw_obj
                    and "/ByteRange" not in raw_obj
                ):
                    continue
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


MIN_VIETOCR_WEIGHT_BYTES = 1_000_000


def find_cached_vietocr_weight(profile: str) -> Path | None:
    """Locate a valid persistent cached VietOCR weight file (> 1 MB) for the profile."""
    weight_name = "vgg_transformer.pth" if profile == "accurate" else "vgg_seq2seq.pth"
    candidates: list[Path] = [
        cs.get_cache_root().parent / "models" / weight_name,
        Path.home() / ".cache" / "vietocr" / weight_name,
    ]
    for cand in candidates:
        try:
            if cand.is_file() and cand.stat().st_size > MIN_VIETOCR_WEIGHT_BYTES:
                return cand
        except OSError:
            continue
    return None


def _check_local_models_cached(profile: str) -> bool:
    """Check whether VietOCR model weights for the profile appear cached locally."""
    return find_cached_vietocr_weight(profile) is not None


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


_ADAPTIVE_RENDER_PROFILES: dict[str, dict[str, int]] = {
    "balanced": {"base_dpi": 200, "max_long_edge_px": 2800},
    "accurate": {"base_dpi": 280, "max_long_edge_px": 3500},
}
_MIN_RENDER_DPI_FLOOR = 96
_A4_WIDTH_PT = 595.0
_A4_HEIGHT_PT = 842.0


def get_dominant_scan_native_dpi(
    page: pymupdf.Page,
    *,
    min_coverage: float = 0.85,
) -> float | None:
    """Return effective native DPI of the dominant scan image covering >= min_coverage of page."""
    page_rect = pymupdf.Rect(page.rect)
    page_area = abs(page_rect.width * page_rect.height)
    if page_area <= 0.0:
        return None
    best_cov = 0.0
    best_dpi: float | None = None
    try:
        img_infos = page.get_image_info(xrefs=False)
    except Exception:
        return None
    for info in img_infos:
        bbox = info.get("bbox")
        if not bbox:
            continue
        raw_rect = pymupdf.Rect(bbox)
        clipped = raw_rect & page_rect
        if clipped.is_empty:
            continue
        cov = abs(clipped.width * clipped.height) / page_area
        if cov < min_coverage or cov <= best_cov:
            continue
        img_w_px = float(info.get("width") or 0.0)
        img_h_px = float(info.get("height") or 0.0)
        img_w_pt = abs(float(raw_rect.width))
        img_h_pt = abs(float(raw_rect.height))
        if img_w_px > 0.0 and img_h_px > 0.0 and img_w_pt > 0.0 and img_h_pt > 0.0:
            best_cov = cov
            best_dpi = max(img_w_px * 72.0 / img_w_pt, img_h_px * 72.0 / img_h_pt)
    return round(best_dpi, 2) if (best_dpi is not None and math.isfinite(best_dpi) and best_dpi > 0.0) else None


def compute_effective_render_dpi(
    page_w_pt: float,
    page_h_pt: float,
    profile: str,
    native_img_dpi: float | None = None,
) -> int:
    """Compute adaptive OCR render DPI capping oversize long edge and native scan upscaling."""
    cfg = _ADAPTIVE_RENDER_PROFILES.get(profile, _ADAPTIVE_RENDER_PROFILES["balanced"])
    base_dpi = cfg["base_dpi"]
    max_long_edge_px = cfg["max_long_edge_px"]

    long_edge_pt = max(1.0, float(page_w_pt), float(page_h_pt))
    dpi_cap_edge = math.floor(max_long_edge_px * 72.0 / long_edge_pt)

    if native_img_dpi is not None and math.isfinite(float(native_img_dpi)) and float(native_img_dpi) > 0.0:
        native_cap = math.ceil(float(native_img_dpi) * 1.15)
    else:
        native_cap = base_dpi

    return int(max(_MIN_RENDER_DPI_FLOOR, min(base_dpi, dpi_cap_edge, native_cap)))


def estimate_runtime(
    uncached_ocr_pages: int,
    profile: str,
    readiness: dict[str, Any],
    *,
    area_multiplier: float = 1.0,
    line_density_multiplier: float = 1.0,
) -> dict[str, Any]:
    """Estimate OCR duration scaled by adaptive rendered pixel area and dense-line multiplier."""
    if readiness.get("cuda_available"):
        device = "cuda"
        base_sec = 0.65 if profile == "balanced" else 1.35
    else:
        device = "cpu"
        base_sec = 3.2 if profile == "balanced" else 6.5
    safe_area = float(area_multiplier) if math.isfinite(float(area_multiplier)) else 1.0
    safe_ld = float(line_density_multiplier) if math.isfinite(float(line_density_multiplier)) else 1.0
    clamped_ld = max(1.0, min(2.5, safe_ld))
    clamped_mult = max(0.5, min(15.0, safe_area * clamped_ld))
    sec_per_page = round(base_sec * clamped_mult, 3)
    total = round(max(0, int(uncached_ocr_pages)) * sec_per_page, 2)
    return {
        "device": device,
        "seconds_per_ocr_page": sec_per_page,
        "estimated_total_seconds": total,
    }


def _select_stratified_indices(indices: list[int], max_samples: int = 12) -> list[int]:
    """Select up to max_samples evenly spaced items preserving ascending order."""
    n = len(indices)
    if n <= max_samples:
        return list(indices)
    if max_samples <= 1:
        return [indices[0]]
    return [indices[round(i * (n - 1) / (max_samples - 1))] for i in range(max_samples)]


def _signal_b_page_alignment_check(
    page: pymupdf.Page,
    decoded_lines: list[dict[str, Any]],
) -> tuple[bool, bool, bool]:
    """Render page at 96 DPI grayscale and evaluate Signal B alignment checks.

    Returns (b1_low_ink_hit, b2_has_qualifying_lines, b2_overhang_misaligned).
    """
    try:
        pix = page.get_pixmap(dpi=96, colorspace=pymupdf.csGRAY, alpha=False)
        samples = pix.samples
        total_px = len(samples)
        img_w = pix.width
        img_h = pix.height
        if total_px <= 0 or img_w <= 0 or img_h <= 0:
            return False, False, False

        dark_px = sum(1 for b in samples if b < 242)
        if (dark_px / total_px) < 0.002:
            return False, False, False

        rect = pymupdf.Rect(page.rect)
        pw = float(rect.width)
        ph = float(rect.height)
        if pw <= 0.0 or ph <= 0.0:
            return False, False, False
        sx = img_w / pw
        sy = img_h / ph

        # Check B1: per-page word core ink-hit rate (< 0.65 on >= 20 eligible words)
        try:
            words = page.get_text("words", clip=pymupdf.INFINITE_RECT())
        except Exception:
            words = []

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
            hit = False
            for py in range(py0, py1):
                off = py * img_w
                row_slice = samples[off + px0 : off + px1]
                if row_slice and min(row_slice) < 242:
                    hit = True
                    break
            if hit:
                hits += 1

        if eligible >= 20 and (hits / eligible) < 0.65:
            return True, False, False

        # Check B2: internal [lx0, lx1] horizontal line white-space overhang
        overhangs: list[float] = []
        for ln in decoded_lines:
            bbox = ln.get("bbox_pt")
            if not bbox or len(bbox) != 4:
                continue
            try:
                lx0, ly0, lx1, ly1 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
            except (TypeError, ValueError):
                continue
            if not all(math.isfinite(v) for v in (lx0, ly0, lx1, ly1)):
                continue
            lw = lx1 - lx0
            lh = ly1 - ly0
            if lw < 40.0 or lh <= 0.0 or lw <= lh * 1.5:
                continue

            px0 = max(0, min(img_w - 1, int(math.floor((lx0 - rect.x0) * sx))))
            px1 = max(px0 + 1, min(img_w, int(math.ceil((lx1 - rect.x0) * sx))))
            py0 = max(0, min(img_h - 1, int(math.floor((ly0 - rect.y0) * sy))))
            py1 = max(py0 + 1, min(img_h, int(math.ceil((ly1 - rect.y0) * sy))))

            first_px = img_w
            last_px = -1
            for py in range(py0, py1):
                off = py * img_w
                row = samples[off + px0 : off + px1]
                if not row or min(row) >= 242:
                    continue
                lim_l = min(len(row), first_px - px0)
                for rx in range(lim_l):
                    if row[rx] < 242:
                        first_px = px0 + rx
                        break
                start_r = max(0, last_px - px0 + 1)
                for rx in range(len(row) - 1, start_r - 1, -1):
                    if row[rx] < 242:
                        last_px = px0 + rx
                        break

            if last_px < 0:
                overhang_pt = lw
            else:
                ink_x0_pt = rect.x0 + (first_px / sx)
                ink_x1_pt = rect.x0 + ((last_px + 1) / sx)
                overhang_pt = max(0.0, ink_x0_pt - lx0, lx1 - ink_x1_pt)
            overhangs.append(overhang_pt)

        if not overhangs:
            return False, False, False

        med_overhang = float(statistics.median(overhangs))
        threshold_pt = max(18.0, 0.015 * pw)
        return False, True, (med_overhang > threshold_pt)
    except Exception:
        return False, False, False


def probe_pdf(
    pdf_path: Path | str,
    *,
    pages_spec: str | None = None,
    profile: str = "balanced",
    password_env: str | None = None,
    in_place: bool = False,
    force_ocr: bool = False,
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

        # Pass 1: collect per-page classification, metrics, decoded lines, and geometry
        raw_pages: list[dict[str, Any]] = []
        invisible_prior_ocr_pages: list[dict[str, Any]] = []

        for pnum in target_pages:
            page = doc[pnum - 1]
            mode, legacy_enc, metrics, decoded_lines = vn.classify_page_text_health_with_lines(page)
            rect = page.rect
            w_pt = float(rect.width)
            h_pt = float(rect.height)
            rot = int(page.rotation) % 360
            if rot not in (0, 90, 180, 270):
                rot = 0

            entry_raw = {
                "pnum": pnum,
                "mode": mode,
                "legacy_enc": legacy_enc,
                "metrics": metrics,
                "decoded_lines": decoded_lines,
                "w_pt": w_pt,
                "h_pt": h_pt,
                "rot": rot,
            }
            raw_pages.append(entry_raw)
            if (
                metrics.get("full_image_coverage", 0.0) >= 0.85
                and metrics.get("is_invisible_text_layer", False)
                and mode in ("clean_unicode", "corrupt_prior_ocr")
            ):
                invisible_prior_ocr_pages.append(entry_raw)

        # Evaluate book-wide misaligned hidden prior-OCR layer (default probe only; --force-ocr overrides directly)
        prior_ocr_misaligned_layer = False
        if (not force_ocr) and invisible_prior_ocr_pages:
            inv_total = len(invisible_prior_ocr_pages)
            anomalous_count = sum(
                1 for item in invisible_prior_ocr_pages if item["metrics"].get("geometry_anomaly", False)
            )
            anomalous_ratio = anomalous_count / inv_total
            # Signal A: overflow contagion (0 rasterization cost)
            if (anomalous_count >= 5 and anomalous_ratio >= 0.02) or (
                inv_total >= 2 and anomalous_ratio >= 0.10
            ):
                prior_ocr_misaligned_layer = True
            else:
                # Signal B: stratified <= 12-page 96 DPI grayscale ink-hit & line-overhang sample
                clean_inv_items = [
                    item for item in invisible_prior_ocr_pages if item["mode"] == "clean_unicode"
                ]
                if clean_inv_items:
                    sample_idxs = _select_stratified_indices(
                        list(range(len(clean_inv_items))), max_samples=12
                    )
                    qualifying_overhang_pages = 0
                    overhang_misaligned_pages = 0
                    for s_idx in sample_idxs:
                        s_item = clean_inv_items[s_idx]
                        b1_hit, b2_qual, b2_mis = _signal_b_page_alignment_check(
                            doc[s_item["pnum"] - 1], s_item["decoded_lines"]
                        )
                        if b1_hit:
                            prior_ocr_misaligned_layer = True
                            break
                        if b2_qual:
                            qualifying_overhang_pages += 1
                            if b2_mis:
                                overhang_misaligned_pages += 1
                    if not prior_ocr_misaligned_layer and (
                        overhang_misaligned_pages >= 2
                        or (qualifying_overhang_pages == 1 and overhang_misaligned_pages == 1)
                    ):
                        prior_ocr_misaligned_layer = True

        # Pass 2: single final tally loop with promotion & cache invalidation
        invisible_pnums = {item["pnum"] for item in invisible_prior_ocr_pages}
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
        ocr_render_areas_px: list[float] = []
        ocr_prior_line_counts: list[int] = []

        for item in raw_pages:
            pnum = item["pnum"]
            page = doc[pnum - 1]
            mode = item["mode"]
            legacy_enc = item["legacy_enc"]
            decoded_lines = item["decoded_lines"]
            w_pt = item["w_pt"]
            h_pt = item["h_pt"]
            rot = item["rot"]

            if force_ocr and mode in ("clean_unicode", "legacy_vn"):
                mode = "corrupt_prior_ocr"
                legacy_enc = None
            elif prior_ocr_misaligned_layer and mode == "clean_unicode" and pnum in invisible_pnums:
                mode = "corrupt_prior_ocr"
                legacy_enc = None

            counts[mode] += 1

            if h_pt > 0.0 and (w_pt / h_pt) >= 1.25:
                is_2up = detect_2up_candidate(page, decoded_lines or None)
            else:
                is_2up = False
            if is_2up:
                spread_2up_pages.append(pnum)

            is_cached = pnum in cached_set
            if is_cached and mode in ("corrupt_prior_ocr", "scanned_image"):
                cached_entry = cs.load_page_cache_entry(cache_dir, pnum)
                if cached_entry is not None and cached_entry.get("routing_mode") in ("clean_unicode", "legacy_vn"):
                    is_cached = False
            if is_cached:
                cached_pages += 1
            elif mode in ("scanned_image", "corrupt_prior_ocr"):
                uncached_ocr_pages += 1
                native_dpi = get_dominant_scan_native_dpi(page)
                eff_dpi = compute_effective_render_dpi(w_pt, h_pt, profile, native_img_dpi=native_dpi)
                ocr_render_areas_px.append((w_pt * eff_dpi / 72.0) * (h_pt * eff_dpi / 72.0))
                if decoded_lines:
                    ocr_prior_line_counts.append(len(decoded_lines))
            else:
                uncached_non_ocr_pages += 1

            page_items.append(
                {
                    "page_num": pnum,
                    "routing_mode": mode,
                    "legacy_encoding": legacy_enc,
                    "width_pt": round(w_pt, 2),
                    "height_pt": round(h_pt, 2),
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
        base_dpi = _ADAPTIVE_RENDER_PROFILES[profile]["base_dpi"]
        a4_baseline_area_px = (_A4_WIDTH_PT * base_dpi / 72.0) * (_A4_HEIGHT_PT * base_dpi / 72.0)
        area_multiplier = (
            (sum(ocr_render_areas_px) / len(ocr_render_areas_px)) / a4_baseline_area_px
            if ocr_render_areas_px and a4_baseline_area_px > 0.0
            else 1.0
        )
        if ocr_prior_line_counts:
            avg_prior_lines = sum(ocr_prior_line_counts) / len(ocr_prior_line_counts)
            line_density_multiplier = min(2.5, max(1.0, avg_prior_lines / 45.0))
        else:
            line_density_multiplier = 1.0
        estimates = estimate_runtime(
            uncached_ocr_pages,
            profile,
            runtime_readiness,
            area_multiplier=area_multiplier,
            line_density_multiplier=line_density_multiplier,
        )

        return {
            "schema_version": "1.0",
            "tool_version": cs.TOOL_VERSION,
            "source_path": str(resolved_path),
            "sha256": full_sha,
            "sha256_8": sha8,
            "sha256_16": sha16,
            "file_size_bytes": file_size_bytes,
            "page_count": page_count,
            "target_pages": target_pages,
            "profile": profile,
            "force_ocr": bool(force_ocr),
            "prior_ocr_misaligned_layer": bool(prior_ocr_misaligned_layer),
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
