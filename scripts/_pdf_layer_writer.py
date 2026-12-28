"""Non-destructive PyMuPDF Searchable PDF layer writer.

Implements verified R4 rules:
- Mandatory fill=False text-only redaction (preserving 100% raster images & line art).
- Word-spaced TextWriter (render_mode=3) with s_min = 0.30 * fs linear scaling to prevent
  arial.ttf glyph-3 \\xa0 CMap corruption and word merging.
- Rotated quad morph transforms when abs(angle_deg) > 1.5.
- Atomic sibling file write with WinError 32 lock protection & verified unsigned .bak.pdf swap.
- Explicit opt-in --deskew and --split-2up transforms only.
"""

from __future__ import annotations

import functools
import math
import os
import shutil
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import Any

import pymupdf

import _cache_store as cs
import _pdf_audit as audit
import _vn_text as vn


_FONT_SELF_TEST_PROBE = "Tiếng Việt ắ ặ ể ỗ ự đ ; : , . - ( ) / 0123"


@functools.lru_cache(maxsize=32)
def _font_passes_nfc_cmap_self_test(font_path: str) -> tuple[bool, str]:
    """Verify via in-memory TextWriter round-trip that font preserves NFC, ';' (U+003B), and zero U+037E/\\xa0."""
    doc: pymupdf.Document | None = None
    try:
        font = pymupdf.Font(fontfile=font_path)
        for ch in ("ắ", "ặ", "ể", "ỗ", "ự", "đ"):
            if font.has_glyph(ord(ch)) <= 0:
                return False, f"thiếu glyph tiếng Việt '{ch}' (U+{ord(ch):04X})"

        space_font = pymupdf.Font("helv")
        doc = pymupdf.open()
        page = doc.new_page(width=595.0, height=100.0)
        tw = pymupdf.TextWriter(page.rect)
        words = _FONT_SELF_TEST_PROBE.split()
        cur_x = 20.0
        for idx, word in enumerate(words):
            tw.append((cur_x, 50.0), word, font=font, fontsize=12.0)
            w_len = font.text_length(word, fontsize=12.0)
            if idx < len(words) - 1:
                tw.append((cur_x + w_len, 50.0), " ", font=space_font, fontsize=12.0)
            cur_x += w_len + 6.0
        tw.write_text(page, render_mode=3)
        extracted = page.get_text("text")

        if "\u037e" in extracted:
            return False, "ánh xạ sai dấu ';' (U+003B) thành U+037E (Greek question mark)"
        if ";" not in extracted:
            return False, "không giữ được dấu chấm phẩy ';' (U+003B) khi trích xuất"
        if "\u00a0" in extracted:
            return False, "phát hiện khoảng trắng không ngắt U+00A0 (\\xa0) trong CMap"
        if not unicodedata.is_normalized("NFC", extracted):
            return False, "văn bản trích xuất không chuẩn Unicode NFC"
        if "Tiếng" not in extracted or "đ" not in extracted:
            return False, "mất ký tự tiếng Việt chuẩn NFC khi trích xuất ngược"
        return True, ""
    except Exception as exc:
        return False, f"lỗi kiểm tra phông: {exc}"
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass


def resolve_vietnamese_font_path() -> str:
    """Resolve a TrueType font covering Vietnamese U+1EA0-U+1EF9 with verified NFC & punctuation CMap."""
    env_font = os.environ.get("VPDF_FONT_PATH", "").strip()
    if env_font:
        env_path = Path(env_font)
        if not env_path.is_file():
            raise ValueError(
                f"Biến môi trường VPDF_FONT_PATH trỏ tới tệp phông không tồn tại: {env_font}"
            )
        passed, reason = _font_passes_nfc_cmap_self_test(str(env_path))
        if not passed:
            raise ValueError(
                f"Phông chữ được chỉ định qua VPDF_FONT_PATH ({env_font}) không vượt qua kiểm tra "
                f"Unicode NFC / dấu câu: {reason}. Vui lòng chọn phông khác (ví dụ segoeui.ttf, calibri.ttf, hoặc NotoSans-Regular.ttf)."
            )
        return str(env_path)

    candidates: list[Path] = []
    repo_root = Path(__file__).resolve().parent.parent
    for rel in ("assets/NotoSans-Regular.ttf", "fonts/NotoSans-Regular.ttf", "references/NotoSans-Regular.ttf"):
        candidates.append(repo_root / rel)

    if sys.platform == "win32":
        win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        candidates.extend(
            [
                win_fonts / "segoeui.ttf",
                win_fonts / "calibri.ttf",
                win_fonts / "consola.ttf",
                win_fonts / "arial.ttf",
                win_fonts / "tahoma.ttf",
                win_fonts / "times.ttf",
            ]
        )
    else:
        candidates.extend(
            [
                Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
                Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
                Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
                Path("/Library/Fonts/Arial.ttf"),
                Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
            ]
        )

    for cand in candidates:
        if cand.is_file():
            passed, _reason = _font_passes_nfc_cmap_self_test(str(cand))
            if passed:
                return str(cand)

    raise FileNotFoundError(
        "Không tìm thấy phông TrueType hỗ trợ đầy đủ tiếng Việt (U+1EA0–U+1EF9) và đạt kiểm tra "
        "Unicode NFC / dấu ';'. Vui lòng thiết lập biến môi trường VPDF_FONT_PATH trỏ tới tệp .ttf hợp lệ."
    )


def _finite_bbox_rect(bbox: Any) -> pymupdf.Rect | None:
    if not bbox or len(bbox) != 4:
        return None
    try:
        x0, y0, x1, y1 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
        return None
    if x1 <= x0 or y1 <= y0:
        return None
    return pymupdf.Rect(x0, y0, x1, y1)


def strip_page_text_preserving_images(page: pymupdf.Page) -> None:
    """Remove broken/legacy/out-of-bounds text spans on a page while preserving 100% of raster images and vector graphics.

    Unions page.rect, cropbox, mediabox, and all finite text block/line/span bounding boxes
    (queried with clip=INFINITE_RECT) inflated by 8.0 pt.

    CRITICAL (R4): fill=False is mandatory so apply_redactions never paints white over raster scans.
    """
    union_rect = pymupdf.Rect(page.rect) | pymupdf.Rect(page.cropbox) | pymupdf.Rect(page.mediabox)
    try:
        text_dict = page.get_text("dict", clip=pymupdf.INFINITE_RECT())
    except Exception:
        text_dict = {}

    for block in text_dict.get("blocks", []):
        if block.get("type") != 0:
            continue
        br = _finite_bbox_rect(block.get("bbox"))
        if br is not None:
            union_rect |= br
        for line in block.get("lines", []):
            lr = _finite_bbox_rect(line.get("bbox"))
            if lr is not None:
                union_rect |= lr
            for span in line.get("spans", []):
                sr = _finite_bbox_rect(span.get("bbox"))
                if sr is not None:
                    union_rect |= sr

    pad = 8.0
    expanded_rect = pymupdf.Rect(
        union_rect.x0 - pad,
        union_rect.y0 - pad,
        union_rect.x1 + pad,
        union_rect.y1 + pad,
    )
    page.add_redact_annot(expanded_rect, fill=False)
    page.apply_redactions(
        images=pymupdf.PDF_REDACT_IMAGE_NONE,
        graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
    )


def _is_valid_quad(quad: Any) -> bool:
    if not isinstance(quad, (list, tuple)) or len(quad) != 4:
        return False
    for pt in quad:
        if not isinstance(pt, (list, tuple)) or len(pt) != 2:
            return False
        if isinstance(pt[0], bool) or isinstance(pt[1], bool):
            return False
        if not (isinstance(pt[0], (int, float)) and isinstance(pt[1], (int, float))):
            return False
        if not (math.isfinite(float(pt[0])) and math.isfinite(float(pt[1]))):
            return False
    return True


def _infer_line_frame(
    bbox: list[float] | tuple[float, ...],
    quad_pt: Any,
    angle_deg: float,
) -> tuple[float, float, tuple[float, float], tuple[float, float], tuple[float, float]]:
    """Derive (w_t, h, tl, bl, down_unit) in y-down PDF points from quad_pt or bbox_pt + angle_deg.

    `angle_deg` uses the PyMuPDF TextWriter CCW-positive convention:
    - reading direction unit vector u = (cos(angle_deg), -sin(angle_deg))
    - glyph top-to-bottom unit vector v = (sin(angle_deg), cos(angle_deg))
    """
    x0, y0, x1, y1 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
    if _is_valid_quad(quad_pt):
        tl = (float(quad_pt[0][0]), float(quad_pt[0][1]))
        tr = (float(quad_pt[1][0]), float(quad_pt[1][1]))
        bl = (float(quad_pt[3][0]), float(quad_pt[3][1]))
        w_raw = math.hypot(tr[0] - tl[0], tr[1] - tl[1])
        h_raw = math.hypot(bl[0] - tl[0], bl[1] - tl[1])
        if w_raw >= 1.0 and h_raw >= 1.0:
            down_u = ((bl[0] - tl[0]) / h_raw, (bl[1] - tl[1]) / h_raw)
            return max(2.0, w_raw), max(2.0, h_raw), tl, bl, down_u

    w_box = max(2.0, x1 - x0)
    h_box = max(2.0, y1 - y0)
    rad = math.radians(angle_deg)
    ux, uy = math.cos(rad), -math.sin(rad)
    vx, vy = math.sin(rad), math.cos(rad)
    ac, as_ = abs(ux), abs(uy)
    det = ac * ac - as_ * as_

    w_t: float | None = None
    h: float | None = None
    if abs(det) > 0.25:
        l_est = (w_box * ac - h_box * as_) / det
        h_est = (h_box * ac - w_box * as_) / det
        if (
            l_est >= 2.0
            and h_est >= 4.0
            and l_est <= math.hypot(w_box, h_box) + 1.0
            and h_est <= max(w_box, h_box) + 1.0
        ):
            w_t, h = l_est, h_est

    if w_t is None or h is None:
        if 45.0 < abs(angle_deg) < 135.0:
            w_t, h = h_box, w_box
        else:
            w_t, h = w_box, h_box

    cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
    tl = (cx - 0.5 * w_t * ux - 0.5 * h * vx, cy - 0.5 * w_t * uy - 0.5 * h * vy)
    bl = (cx - 0.5 * w_t * ux + 0.5 * h * vx, cy - 0.5 * w_t * uy + 0.5 * h * vy)
    return max(2.0, w_t), max(2.0, h), tl, bl, (vx, vy)


def _line_quad_corners(
    bbox: list[float] | tuple[float, ...],
    quad_pt: Any,
    angle_deg: float,
) -> list[tuple[float, float]]:
    """Return reading-order 4-point quad [tl, tr, br, bl] for a line."""
    if _is_valid_quad(quad_pt):
        return [(float(p[0]), float(p[1])) for p in quad_pt]
    w_t, h, tl, bl, _down = _infer_line_frame(bbox, None, angle_deg)
    rad = math.radians(angle_deg)
    ux, uy = math.cos(rad), -math.sin(rad)
    tr = (tl[0] + w_t * ux, tl[1] + w_t * uy)
    br = (bl[0] + w_t * ux, bl[1] + w_t * uy)
    return [tl, tr, br, bl]


def embed_invisible_text_lines(
    page: pymupdf.Page,
    lines: list[dict[str, Any]],
    *,
    font_path: str | None = None,
    render_mode: int = 3,
) -> int:
    """Embed word-spaced Unicode NFC text lines (default render_mode=3 invisible) on a PyMuPDF page.

    Uses per-word placement with guaranteed minimum gap s_min = 0.30 * fs and proportional
    linear scaling when W_req > W_t, preventing both arial.ttf \\xa0 CMap bugs and word merging.
    """
    if not lines:
        return 0

    fpath = font_path or resolve_vietnamese_font_path()
    font = pymupdf.Font(fontfile=fpath)
    # Base-14 Helvetica space glyph always maps cleanly to ASCII U+0020 (never \xa0) and prevents
    # MuPDF stext from merging adjacent words ending in U+1E00-U+1EFF stacked Vietnamese glyphs.
    space_font = pymupdf.Font("helv")
    horizontal_tw = pymupdf.TextWriter(page.rect)
    has_horizontal = False
    embedded_count = 0
    write_kwargs: dict[str, Any] = {"render_mode": render_mode}
    if render_mode == 0:
        write_kwargs["color"] = (0.0, 0.0, 0.0)

    for line in lines:
        text_nfc = vn.normalize_nfc(str(line.get("text_nfc", ""))).strip()
        if not text_nfc:
            continue
        words = text_nfc.split()
        if not words:
            continue

        bbox = line.get("bbox_pt")
        if not bbox or len(bbox) != 4:
            continue
        x0, y0, x1, y1 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
        angle_deg = float(line.get("angle_deg", 0.0))
        abs_ang = abs(angle_deg)
        quad_pt = line.get("quad_pt")

        if abs_ang > 1.5:
            w_t, h, _tl, bl, down_u = _infer_line_frame(bbox, quad_pt, angle_deg)
        else:
            w_t = max(2.0, x1 - x0)
            h = max(2.0, y1 - y0)
            bl = (x0, y1)
            down_u = (0.0, 1.0)

        fs = h
        s_min = 0.30 * fs
        w_words = sum(font.text_length(w, fontsize=fs) for w in words)
        k = len(words)
        w_req = w_words + (k - 1) * s_min
        if w_req > w_t and w_req > 0.0:
            scale = w_t / w_req
            fs = max(1.0, fs * scale)
            s_min = 0.30 * fs
            w_words = sum(font.text_length(w, fontsize=fs) for w in words)

        if k > 1:
            gap = max(0.30 * fs, (w_t - w_words) / (k - 1))
        else:
            gap = 0.0

        if abs_ang > 1.5:
            pivot_x = bl[0] - 0.15 * fs * down_u[0]
            pivot_y = bl[1] - 0.15 * fs * down_u[1]

            rot_tw = pymupdf.TextWriter(page.rect)
            cur_x = pivot_x
            for idx, w in enumerate(words):
                rot_tw.append((cur_x, pivot_y), w, font=font, fontsize=fs)
                w_len = font.text_length(w, fontsize=fs)
                if idx < k - 1:
                    rot_tw.append((cur_x + w_len, pivot_y), " ", font=space_font, fontsize=fs)
                cur_x += w_len + gap
            pivot = pymupdf.Point(pivot_x, pivot_y)
            rot_tw.write_text(page, morph=(pivot, pymupdf.Matrix(angle_deg)), **write_kwargs)
        else:
            baseline_y = y1 - 0.15 * fs
            cur_x = x0
            for idx, w in enumerate(words):
                horizontal_tw.append((cur_x, baseline_y), w, font=font, fontsize=fs)
                w_len = font.text_length(w, fontsize=fs)
                if idx < k - 1:
                    horizontal_tw.append((cur_x + w_len, baseline_y), " ", font=space_font, fontsize=fs)
                cur_x += w_len + gap
            has_horizontal = True

        embedded_count += 1

    if has_horizontal:
        horizontal_tw.write_text(page, **write_kwargs)

    return embedded_count


def _median_skew_angle(lines: list[dict[str, Any]]) -> float:
    angles = [
        float(ln.get("angle_deg", 0.0))
        for ln in lines
        if 0.5 <= abs(float(ln.get("angle_deg", 0.0))) <= 15.0
    ]
    if not angles:
        return 0.0
    angles.sort()
    mid = len(angles) // 2
    return angles[mid]


def _write_mode_text_to_page(
    page: pymupdf.Page,
    mode: str,
    lines: list[dict[str, Any]],
    font_path: str,
) -> None:
    """Apply mode-specific text layer update preserving raster scans and visual readability."""
    if mode in ("clean_unicode", "blank"):
        return
    is_born_digital_legacy = mode == "legacy_vn" and vn.page_full_image_coverage(page) < 0.85
    if mode in ("corrupt_prior_ocr", "legacy_vn"):
        strip_page_text_preserving_images(page)
    if lines:
        embed_invisible_text_lines(
            page,
            lines,
            font_path=font_path,
            render_mode=0 if is_born_digital_legacy else 3,
        )


def _apply_deskew_to_page(
    out_doc: pymupdf.Document,
    src_doc: pymupdf.Document,
    p_idx: int,
    entry: dict[str, Any],
    font_path: str,
) -> None:
    """Opt-in physical deskew (--deskew): straightens tilted page image & lines around page center.

    Because OcrTextLine.angle_deg uses CCW-positive orientation while PyMuPDF's y-down
    Matrix(angle) rotates CW-positive, applying Matrix(+angle) around the page center rotates
    a baseline vector (cos(angle), -sin(angle)) exactly to horizontal (1, 0) while preserving
    1:1 page scale and offset across both the cropped raster canvas and transformed lines.
    """
    src_page = src_doc[p_idx]
    rect = src_page.rect
    w, h = float(rect.width), float(rect.height)
    angle = _median_skew_angle(entry.get("lines", []))
    new_page = out_doc.new_page(width=w, height=h)
    if abs(angle) < 0.5:
        new_page.show_pdf_page(new_page.rect, src_doc, p_idx)
        _write_mode_text_to_page(
            new_page,
            str(entry.get("routing_mode", "scanned_image")),
            entry.get("lines", []),
            font_path,
        )
        return

    # Centered rotation in y-down page coordinates preserving exact 1:1 scale & offset
    src_cx = (float(rect.x0) + float(rect.x1)) * 0.5
    src_cy = (float(rect.y0) + float(rect.y1)) * 0.5
    dst_cx, dst_cy = w * 0.5, h * 0.5
    m_rot = (
        pymupdf.Matrix(1, 0, 0, 1, -src_cx, -src_cy)
        * pymupdf.Matrix(angle)
        * pymupdf.Matrix(1, 0, 0, 1, dst_cx, dst_cy)
    )

    dpi_scale = 150.0 / 72.0
    m_full = m_rot * pymupdf.Matrix(dpi_scale, dpi_scale)
    raw_pix = src_page.get_pixmap(matrix=m_full, alpha=False)
    target_w = max(1, int(round(w * dpi_scale)))
    target_h = max(1, int(round(h * dpi_scale)))
    canvas = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, target_w, target_h), False)
    canvas.set_rect(canvas.irect, (255, 255, 255))
    copy_rect = pymupdf.IRect(canvas.irect) & pymupdf.IRect(raw_pix.irect)
    if not copy_rect.is_empty:
        canvas.copy(raw_pix, copy_rect)
    new_page.insert_image(new_page.rect, stream=canvas.tobytes("png"), keep_proportion=False)

    # Transform every cached line's quad_pt / bbox_pt with the EXACT same m_rot matrix
    adjusted_lines: list[dict[str, Any]] = []
    for ln in entry.get("lines", []):
        bbox = ln.get("bbox_pt")
        if not bbox or len(bbox) != 4:
            continue
        orig_quad = ln.get("quad_pt")
        line_ang = float(ln.get("angle_deg", angle))
        corners = _line_quad_corners(bbox, orig_quad, line_ang)
        t_pts = [pymupdf.Point(px, py) * m_rot for px, py in corners]
        t_quad_clamped = [
            [
                round(max(0.0, min(w, float(pt.x))), 2),
                round(max(0.0, min(h, float(pt.y))), 2),
            ]
            for pt in t_pts
        ]
        xs = [p[0] for p in t_quad_clamped]
        ys = [p[1] for p in t_quad_clamped]
        nx0, ny0 = min(xs), min(ys)
        nx1, ny1 = max(xs), max(ys)
        if nx1 <= nx0:
            nx1 = min(w, nx0 + 2.0)
        if ny1 <= ny0:
            ny1 = min(h, ny0 + 2.0)

        new_line = {
            **ln,
            "bbox_pt": [round(nx0, 2), round(ny0, 2), round(nx1, 2), round(ny1, 2)],
            "quad_pt": t_quad_clamped if _is_valid_quad(orig_quad) else None,
            "angle_deg": 0.0,
        }
        adjusted_lines.append(new_line)

    embed_invisible_text_lines(new_page, adjusted_lines, font_path=font_path)


def _append_split_2up_pages(
    out_doc: pymupdf.Document,
    src_doc: pymupdf.Document,
    p_idx: int,
    entry: dict[str, Any] | None,
    font_path: str,
) -> None:
    """Opt-in physical 2-up spread split (--split-2up): clips left and right halves into 2 sequential pages."""
    src_page = src_doc[p_idx]
    rect = src_page.rect
    w, h = float(rect.width), float(rect.height)
    is_spread = (w / h >= 1.25) if h > 0 else False

    if not is_spread:
        dst = out_doc.new_page(width=w, height=h)
        dst.show_pdf_page(dst.rect, src_doc, p_idx)
        if entry:
            mode = str(entry.get("routing_mode", "scanned_image"))
            _write_mode_text_to_page(dst, mode, entry.get("lines", []), font_path)
        return

    half_w = w * 0.5
    left_clip = pymupdf.Rect(0.0, 0.0, half_w, h)
    right_clip = pymupdf.Rect(half_w, 0.0, w, h)

    left_lines: list[dict[str, Any]] = []
    right_lines: list[dict[str, Any]] = []
    mode = str(entry.get("routing_mode", "scanned_image")) if entry else "clean_unicode"
    if entry and mode in ("scanned_image", "corrupt_prior_ocr", "legacy_vn"):
        for ln in entry.get("lines", []):
            x0, y0, x1, y1 = ln["bbox_pt"]
            mid_x = (x0 + x1) * 0.5
            orig_quad = ln.get("quad_pt")
            if mid_x < half_w:
                left_entry = {**ln, "bbox_pt": [max(0.0, x0), y0, min(half_w, x1), y1]}
                if _is_valid_quad(orig_quad):
                    left_entry["quad_pt"] = [[float(pt[0]), float(pt[1])] for pt in orig_quad]
                left_lines.append(left_entry)
            else:
                right_entry = {
                    **ln,
                    "bbox_pt": [max(0.0, x0 - half_w), y0, min(half_w, x1 - half_w), y1],
                }
                if _is_valid_quad(orig_quad):
                    right_entry["quad_pt"] = [
                        [float(pt[0]) - half_w, float(pt[1])] for pt in orig_quad
                    ]
                right_lines.append(right_entry)

    # Complete left_page BEFORE calling out_doc.new_page for right_page (PyMuPDF invalidates earlier Page handles)
    left_page = out_doc.new_page(width=half_w, height=h)
    left_page.show_pdf_page(left_page.rect, src_doc, p_idx, clip=left_clip)
    if entry:
        _write_mode_text_to_page(left_page, mode, left_lines, font_path)

    right_page = out_doc.new_page(width=half_w, height=h)
    right_page.show_pdf_page(right_page.rect, src_doc, p_idx, clip=right_clip)
    if entry:
        _write_mode_text_to_page(right_page, mode, right_lines, font_path)


def _save_doc_atomically(doc: pymupdf.Document, target_path: Path) -> int:
    """Save a PyMuPDF document via sibling temp file + atomic os.replace (safe on WinError 32)."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target_path.name}.", suffix=".tmp.pdf", dir=str(target_path.parent)
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        doc.save(str(tmp_path), garbage=3, deflate=True)
        os.replace(str(tmp_path), str(target_path))
        return target_path.stat().st_size
    except OSError as exc:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        if cs.is_lock_error(exc):
            raise PermissionError(exc.errno or 13, str(exc), str(target_path)) from exc
        raise


def commit_staged_in_place_pdf(staged_path: Path | str, target_path: Path | str) -> int:
    """Atomically swap a verified staged sibling PDF into target_path (WinError 32 -> PermissionError)."""
    staged = Path(staged_path)
    target = Path(target_path)
    try:
        os.replace(str(staged), str(target))
        return target.stat().st_size
    except OSError as exc:
        try:
            staged.unlink(missing_ok=True)
        except OSError:
            pass
        if cs.is_lock_error(exc):
            raise PermissionError(exc.errno or 13, str(exc), str(target)) from exc
        raise


def write_searchable_pdf(
    source_pdf: Path | str,
    output_pdf: Path | str,
    page_entries: dict[int, dict[str, Any]],
    *,
    target_pages: list[int] | None = None,
    password_env: str | None = None,
    in_place: bool = False,
    stage_only: bool = False,
    deskew: bool = False,
    split_2up: bool = False,
    font_path: str | None = None,
) -> dict[str, Any]:
    """Build Searchable PDF preserving visuals & page count by default, or applying opt-in transforms.

    When in_place=True (only allowed on unsigned PDFs, enforced by caller):
    writes to a sibling staged file and creates a SHA-256 verified <stem>.bak.pdf backup.
    When stage_only=True, leaves source_pdf untouched and returns staged_path so the caller
    can run post-write verification BEFORE committing via commit_staged_in_place_pdf().
    """
    src_path = Path(source_pdf).resolve()
    out_path = src_path if in_place else Path(output_pdf).resolve()
    resolved_font = font_path or resolve_vietnamese_font_path()

    src_doc, _enc = audit.open_pdf_with_password(src_path, password_env=password_env)
    page_count_before = src_doc.page_count
    target_set = set(target_pages) if target_pages is not None else set(range(1, page_count_before + 1))

    geometry_mode = "preserve"
    if split_2up:
        geometry_mode = "split_2up"
    elif deskew:
        geometry_mode = "deskew"

    out_doc: pymupdf.Document | None = None
    try:
        if split_2up:
            out_doc = pymupdf.open()
            for p_idx in range(page_count_before):
                pnum = p_idx + 1
                entry = page_entries.get(pnum) if pnum in target_set else None
                _append_split_2up_pages(out_doc, src_doc, p_idx, entry, resolved_font)
        elif deskew:
            out_doc = pymupdf.open()
            for p_idx in range(page_count_before):
                pnum = p_idx + 1
                entry = page_entries.get(pnum)
                if pnum in target_set and entry is not None:
                    _apply_deskew_to_page(out_doc, src_doc, p_idx, entry, resolved_font)
                else:
                    dst = out_doc.new_page(width=src_doc[p_idx].rect.width, height=src_doc[p_idx].rect.height)
                    dst.show_pdf_page(dst.rect, src_doc, p_idx)
        else:
            # Default geometry-preserving non-destructive edit on an in-memory copy of src_doc
            out_doc = src_doc
            for pnum in sorted(target_set):
                entry = page_entries.get(pnum)
                if entry is None:
                    continue
                mode = str(entry.get("routing_mode", "scanned_image"))
                if mode in ("clean_unicode", "blank"):
                    # Keep native vector page / blank page 100% untouched
                    continue
                page = out_doc[pnum - 1]
                _write_mode_text_to_page(page, mode, entry.get("lines", []), resolved_font)

        page_count_after = out_doc.page_count
        backup_path_str: str | None = None

        if in_place:
            backup_path = src_path.with_name(f"{src_path.stem}.bak.pdf")
            src_sha = cs.sha256_file(src_path)
            # Create and verify backup before touching original
            shutil.copy2(str(src_path), str(backup_path))
            if cs.sha256_file(backup_path) != src_sha:
                raise IOError(f"Xác minh bản sao lưu thất bại: {backup_path}")
            backup_path_str = str(backup_path)

            # Save staged PDF to a temp file, close source handle BEFORE Windows replace!
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{src_path.name}.", suffix=".tmp.pdf", dir=str(src_path.parent)
            )
            os.close(fd)
            tmp_path = Path(tmp_name)
            try:
                out_doc.save(str(tmp_path), garbage=3, deflate=True)
            except Exception:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            finally:
                if out_doc is not src_doc:
                    out_doc.close()
                src_doc.close()
                out_doc = None

            if stage_only:
                bytes_written = tmp_path.stat().st_size
                return {
                    "output_path": str(src_path),
                    "staged_path": str(tmp_path),
                    "bytes_written": bytes_written,
                    "page_count_before": page_count_before,
                    "page_count_after": page_count_after,
                    "geometry_mode": geometry_mode,
                    "backup_path": backup_path_str,
                }

            bytes_written = commit_staged_in_place_pdf(tmp_path, src_path)
            return {
                "output_path": str(src_path),
                "staged_path": None,
                "bytes_written": bytes_written,
                "page_count_before": page_count_before,
                "page_count_after": page_count_after,
                "geometry_mode": geometry_mode,
                "backup_path": backup_path_str,
            }

        bytes_written = _save_doc_atomically(out_doc, out_path)
        return {
            "output_path": str(out_path),
            "bytes_written": bytes_written,
            "page_count_before": page_count_before,
            "page_count_after": page_count_after,
            "geometry_mode": geometry_mode,
            "backup_path": None,
        }
    finally:
        if out_doc is not None and out_doc is not src_doc:
            try:
                out_doc.close()
            except Exception:
                pass
        try:
            if not src_doc.is_closed:
                src_doc.close()
        except Exception:
            pass
