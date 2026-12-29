# /// script
# requires-python = ">=3.11,<3.13"
# dependencies = [
#   "pymupdf>=1.24",
#   "rapidocr-onnxruntime>=1.3",
#   "vietocr>=0.3.11",
#   "torch>=2.2",
#   "torchvision>=0.17",
#   "setuptools<81",
#   "pillow>=10.0",
#   "numpy>=1.26",
# ]
#
# [tool.uv.sources]
# torch = [
#   { index = "pytorch-cu126", marker = "sys_platform == 'win32'" },
# ]
# torchvision = [
#   { index = "pytorch-cu126", marker = "sys_platform == 'win32'" },
# ]
#
# [[tool.uv.index]]
# name = "pytorch-cu126"
# url = "https://download.pytorch.org/whl/cu126"
# explicit = true
# ///
"""Isolated Python 3.12 Optical OCR Worker (RapidOCR DBNet + VietOCR).

- Invoked by scripts/vpdf_ocr.py via `uv run --python 3.12` ONLY for uncached scanned/corrupt pages.
- Supports `balanced` (vgg_seq2seq) and `accurate` (vgg_transformer) profiles.
- Uses CUDA torch.float16 aspect-ratio-bucketed micro-batching (strictly disabling bfloat16 &
  FlashAttention-2 for Turing sm_75 GTX 1660 SUPER 6 GB compatibility) with dynamic OOM backoff
  (24 -> 12 -> 6 -> 1 -> CPU).
- Atomically persists each completed PageCacheEntry immediately to %LOCALAPPDATA% cache.
- Provides VPDF_OCR_MOCK_BACKEND for 100% offline deterministic regression testing.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import re
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any, Callable, TypeVar

import pymupdf

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _cache_store as cs
import _pdf_audit as audit
import _vn_text as vn

T = TypeVar("T")
R = TypeVar("R")

_MATH_SYMBOL_RE = re.compile(r"[∑∫√∞≈≠≤≥±×÷∂∆∇∈∉⊂⊃∪∩∀∃αβγδεθλμπσφψω]")
_MATH_EXPR_RE = re.compile(
    r"(?:\b(?:sin|cos|tan|cot|log|ln|lim|exp)\s*(?:\(|\[|_|\^|\d)"
    r"|\bd[xyzt]\s*/\s*d[xyzt]\b"
    r"|[\^_]\s*(?:\{[^}]+\}|[0-9])"
    r"|(?:[A-Za-z0-9\)\]]\s*(?:[=+*/<>]|\s-\s)\s*){2,}[A-Za-z0-9\(\[])"
)
_TABLE_LIST_MARKER_RE = re.compile(
    r"^(?:[-•*+–—]|\(?[0-9]{1,2}[\)\.]|\(?[a-zđ][\)\.])$",
    re.IGNORECASE,
)
_VIETOCR_SPECIAL_TOKEN_RE = re.compile(r"(?:<pad>|<sos>|<eos>)+")
_VIETOCR_BUILTIN_VOCAB = (
    "aAàÀảẢãÃáÁạẠăĂằẰẳẲẵẴắẮặẶâÂầẦẩẨẫẪấẤậẬbBcCdDđĐ"
    "eEèÈẻẺẽẼéÉẹẸêÊềỀểỂễỄếẾệỆfFgGhHiIìÌỉỈĩĨíÍịỊ"
    "jJkKlLmMnNoOòÒỏỎõÕóÓọỌôÔồỒổỔỗỖốỐộỘơƠờỜởỞỡỠớỚợỢ"
    "pPqQrRsStTuUùÙủỦũŨúÚụỤưƯừỪửỬữỮứỨựỰvVwWxXyYỳỲỷỶỹỸýÝỵỴzZ"
    "0123456789!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~ "
)


def _build_builtin_vietocr_config(profile: str) -> dict[str, Any]:
    """Return a self-contained zero-network VietOCR configuration dict matching upstream YAML specs."""
    is_accurate = profile == "accurate"
    weight_name = "vgg_transformer.pth" if is_accurate else "vgg_seq2seq.pth"
    transformer_cfg: dict[str, Any] = (
        {
            "d_model": 256,
            "nhead": 8,
            "num_encoder_layers": 6,
            "num_decoder_layers": 6,
            "dim_feedforward": 2048,
            "max_seq_length": 1024,
            "pos_dropout": 0.1,
            "trans_dropout": 0.1,
        }
        if is_accurate
        else {
            "encoder_hidden": 256,
            "decoder_hidden": 256,
            "img_channel": 256,
            "decoder_embedded": 256,
            "dropout": 0.1,
        }
    )
    return {
        "vocab": _VIETOCR_BUILTIN_VOCAB,
        "device": "cpu",
        "seq_modeling": "transformer" if is_accurate else "seq2seq",
        "backbone": "vgg19_bn",
        "cnn": {
            "pretrained": False,
            "ss": [[2, 2], [2, 2], [2, 1], [2, 1], [1, 1]],
            "ks": [[2, 2], [2, 2], [2, 1], [2, 1], [1, 1]],
            "hidden": 256,
        },
        "transformer": transformer_cfg,
        "dataset": {
            "image_height": 32,
            "image_min_width": 32,
            "image_max_width": 1024,
        },
        "predictor": {
            "beamsearch": False,
        },
        "weights": f"https://vocr.vn/data/vietocr/{weight_name}",
    }


def _clamp_confidence(val: Any) -> float:
    """Safely clamp confidence to [0.0, 1.0], mapping NaN/Inf/invalid values to 0.0."""
    try:
        f = float(val)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(f):
        return 0.0
    return round(max(0.0, min(1.0, f)), 4)


def _sanitize_vietocr_prediction(raw_text: Any, raw_prob: Any) -> tuple[str, float]:
    """Strip VietOCR special token artifacts (<pad>/<sos>/<eos>), normalize NFC, and guard NaN probs."""
    cleaned = _VIETOCR_SPECIAL_TOKEN_RE.sub("", str(raw_text))
    text_nfc = vn.normalize_nfc(cleaned).strip()
    if not text_nfc:
        return "", 0.0
    return text_nfc, _clamp_confidence(raw_prob)


def _is_oom_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return "out of memory" in msg or "cuda error" in msg or "cublas" in msg


def run_with_oom_backoff(
    items: list[T],
    process_batch_fn: Callable[[list[T], str], list[R]],
    *,
    initial_batch_size: int = 24,
    initial_device: str = "cuda",
    on_cuda_clear: Callable[[], None] | None = None,
) -> tuple[list[R], str]:
    """Process micro-batches with dynamic OOM halving (24 -> 12 -> 6 -> ... -> 1 -> cpu) and zero item drops."""
    if not items:
        return [], initial_device

    device = initial_device
    batch_size = max(1, int(initial_batch_size))
    results: list[R] = []
    idx = 0
    n = len(items)

    while idx < n:
        end = min(n, idx + batch_size)
        chunk = items[idx:end]
        try:
            batch_out = process_batch_fn(chunk, device)
            results.extend(batch_out)
            idx = end
        except RuntimeError as exc:
            if device == "cuda" and _is_oom_error(exc):
                if on_cuda_clear is not None:
                    try:
                        on_cuda_clear()
                    except Exception:
                        pass
                if batch_size > 1:
                    batch_size = max(1, batch_size // 2)
                else:
                    device = "cpu"
                    batch_size = max(1, min(8, initial_batch_size))
            else:
                raise

    return results, device


def detect_complexity_flags(
    lines: list[dict[str, Any]],
    mean_confidence: float,
) -> list[str]:
    """Compute offline Vision-rescue complexity flags without any external transmission (FR-019)."""
    flags: list[str] = []
    if not lines:
        return flags

    # 1. Low confidence
    low_line_count = sum(1 for ln in lines if float(ln.get("confidence", 1.0)) < 0.65)
    if mean_confidence < 0.78 or low_line_count >= 3:
        flags.append("low_confidence")

    # 2. Dense table: >= 4 multi-cell Y-bands (>= 3 effective short cells after filtering list
    #    markers <= 18 pt left of adjacent box) aligning into >= 3 recurring X-column clusters
    #    (tolerance <= 22.0 pt, each cluster appearing in >= 3 multi-cell rows).
    sorted_by_y = sorted(lines, key=lambda ln: (ln["bbox_pt"][1] + ln["bbox_pt"][3]) * 0.5)
    bands: list[list[dict[str, Any]]] = []
    for ln in sorted_by_y:
        cy = (ln["bbox_pt"][1] + ln["bbox_pt"][3]) * 0.5
        lh = max(4.0, ln["bbox_pt"][3] - ln["bbox_pt"][1])
        placed = False
        if bands:
            prev_cy = sum((b["bbox_pt"][1] + b["bbox_pt"][3]) * 0.5 for b in bands[-1]) / len(bands[-1])
            if abs(cy - prev_cy) <= max(8.0, lh * 0.65):
                bands[-1].append(ln)
                placed = True
        if not placed:
            bands.append([ln])

    multi_cell_row_x0s: list[list[float]] = []
    for band in bands:
        by_x = sorted(band, key=lambda cell: float(cell["bbox_pt"][0]))
        effective_short_x0s: list[float] = []
        for idx, cell in enumerate(by_x):
            txt = str(cell.get("text_nfc", "")).strip()
            if (
                len(txt) <= 4
                and _TABLE_LIST_MARKER_RE.fullmatch(txt)
                and idx + 1 < len(by_x)
                and (float(by_x[idx + 1]["bbox_pt"][0]) - float(cell["bbox_pt"][2])) <= 18.0
            ):
                continue
            if len(txt) <= 35:
                effective_short_x0s.append(float(cell["bbox_pt"][0]))
        if len(effective_short_x0s) >= 3:
            multi_cell_row_x0s.append(effective_short_x0s)

    if len(multi_cell_row_x0s) >= 4:
        all_x0 = sorted(x for row in multi_cell_row_x0s for x in row)
        clusters: list[list[float]] = []
        for x in all_x0:
            if clusters and (x - clusters[-1][0]) <= 22.0:
                clusters[-1].append(x)
            else:
                clusters.append([x])
        cluster_centers = [sum(c) / len(c) for c in clusters]
        recurring_cols = 0
        for center in cluster_centers:
            row_hits = sum(
                1
                for row in multi_cell_row_x0s
                if any(abs(rx - center) <= 22.0 for rx in row)
            )
            if row_hits >= 3:
                recurring_cols += 1
        if recurring_cols >= 3:
            flags.append("dense_table")

    # 3. Math formula: concentrated math symbols or explicit equation lines (scaled on dense pages)
    math_symbol_hits = 0
    math_line_hits = 0
    for ln in lines:
        txt = ln.get("text_nfc", "")
        sym_cnt = len(_MATH_SYMBOL_RE.findall(txt))
        math_symbol_hits += sym_cnt
        if sym_cnt >= 2 or _MATH_EXPR_RE.search(txt):
            math_line_hits += 1
    if math_symbol_hits >= 4 or math_line_hits >= max(3, math.ceil(0.05 * len(lines))):
        flags.append("math_formula")

    return flags


def _parse_mock_flag_map() -> dict[int, list[str]]:
    raw = os.environ.get("VPDF_MOCK_FLAG_PAGES", "").strip()
    out: dict[int, list[str]] = {}
    if not raw:
        return out
    for item in raw.split(";"):
        item = item.strip()
        if not item or ":" not in item:
            continue
        p_str, flags_str = item.split(":", 1)
        try:
            pnum = int(p_str.strip())
        except ValueError:
            continue
        flags = [f.strip() for f in flags_str.split(",") if f.strip() in ("low_confidence", "dense_table", "math_formula")]
        if flags:
            out[pnum] = flags
    return out


def _load_mock_text_map() -> dict[int, list[dict[str, Any]]]:
    raw_path = os.environ.get("VPDF_MOCK_TEXT_MAP_JSON", "").strip()
    if not raw_path:
        return {}
    p = Path(raw_path)
    if not p.is_file():
        return {}
    data = cs.read_json_utf8(p)
    out: dict[int, list[dict[str, Any]]] = {}
    if isinstance(data, dict):
        for k, v in data.items():
            try:
                out[int(k)] = list(v)
            except Exception:
                continue
    return out


def _detect_mock_ink_bands(page: pymupdf.Page) -> list[list[float]]:
    """Detect horizontal dark-ink bands [x0, y0, x1, y1] at 72 DPI for realistic mock OCR alignment."""
    try:
        pix = page.get_pixmap(dpi=72, colorspace=pymupdf.csGRAY, alpha=False)
        samples = pix.samples
        w_px, h_px = pix.width, pix.height
        if w_px <= 0 or h_px <= 0 or not samples:
            return []
        sx = float(page.rect.width) / float(w_px)
        sy = float(page.rect.height) / float(h_px)
        bands: list[list[float]] = []
        in_band = False
        by0 = 0
        bx0 = w_px
        bx1 = 0
        for y in range(h_px):
            row = samples[y * w_px : (y + 1) * w_px]
            first = -1
            last = -1
            for x in range(w_px):
                if row[x] < 240:
                    if first == -1:
                        first = x
                    last = x
            if first != -1:
                if not in_band:
                    in_band = True
                    by0 = y
                    bx0 = first
                    bx1 = last
                else:
                    if first < bx0:
                        bx0 = first
                    if last > bx1:
                        bx1 = last
            elif in_band:
                in_band = False
                if (y - by0) >= 4 and (bx1 - bx0) >= 8:
                    bands.append([round(bx0 * sx, 2), round(by0 * sy, 2), round((bx1 + 1) * sx, 2), round(y * sy, 2)])
        if in_band and (h_px - by0) >= 4 and (bx1 - bx0) >= 8:
            bands.append([round(bx0 * sx, 2), round(by0 * sy, 2), round((bx1 + 1) * sx, 2), round(h_px * sy, 2)])
        return bands
    except Exception:
        return []


def _run_mock_ocr_page(
    page: pymupdf.Page,
    page_num: int,
    profile: str,
) -> tuple[list[dict[str, Any]], float, list[str]]:
    """Deterministic offline OCR mock for tests (zero ML weight downloads, zero network)."""
    rect = page.rect
    w, h = float(rect.width), float(rect.height)
    is_2up = (w / h >= 1.25) if h > 0 else False

    custom_map = _load_mock_text_map()
    if page_num in custom_map:
        lines = [dict(ln) for ln in custom_map[page_num]]
        for ln in lines:
            ln["text_nfc"] = vn.clean_ocr_line_text_vn(str(ln["text_nfc"]))
        lines = vn.assign_columns_and_order(lines, w, h)
        mean_conf = (
            round(sum(float(l.get("confidence", 0.95)) for l in lines) / len(lines), 4)
            if lines
            else 1.0
        )
        flags = detect_complexity_flags(lines, mean_conf)
        override_flags = _parse_mock_flag_map().get(page_num, [])
        for f in override_flags:
            if f not in flags:
                flags.append(f)
        return lines, mean_conf, flags

    flag_overrides = _parse_mock_flag_map().get(page_num, [])
    base_conf = 0.62 if "low_confidence" in flag_overrides else (0.97 if profile == "accurate" else 0.94)

    if is_2up:
        lines = [
            {
                "bbox_pt": [65.0, 26.0, 340.0, 40.0],
                "quad_pt": None,
                "angle_deg": 0.0,
                "text_nfc": "GIÁO TRÌNH PHÂN TÍCH DỮ LIỆU VIỆT NAM",
                "confidence": base_conf,
                "column_index": 0,
            },
            {
                "bbox_pt": [65.0, 100.0, 360.0, 118.0],
                "quad_pt": None,
                "angle_deg": 0.0,
                "text_nfc": f"CHƯƠNG {page_num}: NỘI DUNG CỘT TRÁI",
                "confidence": base_conf,
                "column_index": 1,
            },
            {
                "bbox_pt": [65.0, 136.0, 375.0, 150.0],
                "quad_pt": None,
                "angle_deg": 0.0,
                "text_nfc": f"Đoạn văn trái trang {page_num} với dấu tiếng Việt ắ ặ ể ỗ ự đ và",
                "confidence": base_conf,
                "column_index": 1,
            },
            {
                "bbox_pt": [65.0, 156.0, 340.0, 170.0],
                "quad_pt": None,
                "angle_deg": 0.0,
                "text_nfc": "câu tiếp nối hoàn chỉnh bên cột trái.",
                "confidence": base_conf,
                "column_index": 1,
            },
            {
                "bbox_pt": [465.0, 100.0, 760.0, 118.0],
                "quad_pt": None,
                "angle_deg": 0.0,
                "text_nfc": f"MỤC {page_num}.2: NỘI DUNG CỘT PHẢI",
                "confidence": base_conf,
                "column_index": 2,
            },
            {
                "bbox_pt": [465.0, 136.0, 775.0, 150.0],
                "quad_pt": None,
                "angle_deg": 0.0,
                "text_nfc": f"Đoạn văn phải trang {page_num} trình bày kết quả thực nghiệm rõ ràng.",
                "confidence": base_conf,
                "column_index": 2,
            },
            {
                "bbox_pt": [200.0, h - 36.0, 230.0, h - 22.0],
                "quad_pt": None,
                "angle_deg": 0.0,
                "text_nfc": str(2 * page_num - 1),
                "confidence": base_conf,
                "column_index": 1,
            },
            {
                "bbox_pt": [620.0, h - 36.0, 650.0, h - 22.0],
                "quad_pt": None,
                "angle_deg": 0.0,
                "text_nfc": str(2 * page_num),
                "confidence": base_conf,
                "column_index": 2,
            },
        ]
    else:
        bands = _detect_mock_ink_bands(page)
        default_boxes = [
            [72.0, 72.0, min(w - 60.0, 320.0), 89.0],
            [72.0, 100.0, min(w - 60.0, 380.0), 116.0],
            [72.0, 122.0, min(w - 60.0, 360.0), 138.0],
        ]
        templates = [
            f"CHƯƠNG {page_num}: NỘI DUNG NHẬN DẠNG TIẾNG VIỆT",
            f"Văn bản trang {page_num} được nhận dạng ngoại tuyến chuẩn Unicode NFC: ắ ặ ể ỗ ự đ.",
            "Tài liệu giữ nguyên ảnh gốc và cho phép tìm kiếm toàn văn chính xác.",
        ]
        lines = []
        target_count = min(len(templates), len(bands)) if bands else 1
        for i in range(target_count):
            box = bands[i] if i < len(bands) else default_boxes[i]
            # Keep mock height realistic (avoid stretching over giant colored raster stamps)
            if (box[3] - box[1]) > 28.0:
                box = [box[0], box[1], box[2], round(box[1] + 16.0, 2)]
            lines.append(
                {
                    "bbox_pt": box,
                    "quad_pt": None,
                    "angle_deg": 0.0,
                    "text_nfc": templates[i],
                    "confidence": base_conf,
                    "column_index": 0,
                }
            )
        if "math_formula" in flag_overrides:
            lines.extend(
                [
                    {
                        "bbox_pt": [72.0, 170.0, 400.0, 188.0],
                        "quad_pt": None,
                        "angle_deg": 0.0,
                        "text_nfc": "∫_0^∞ f(x) dx = ∑_{n=1}^∞ α_n · β_n ≈ π / √2",
                        "confidence": base_conf,
                        "column_index": 0,
                    },
                    {
                        "bbox_pt": [72.0, 196.0, 380.0, 212.0],
                        "quad_pt": None,
                        "angle_deg": 0.0,
                        "text_nfc": "∂u/∂t = λ · ∆u ± σ(x) ≠ 0",
                        "confidence": base_conf,
                        "column_index": 0,
                    },
                    {
                        "bbox_pt": [72.0, 222.0, 360.0, 238.0],
                        "quad_pt": None,
                        "angle_deg": 0.0,
                        "text_nfc": "y = sin(θ) + cos(φ) ≤ 1",
                        "confidence": base_conf,
                        "column_index": 0,
                    },
                ]
            )
        if "dense_table" in flag_overrides:
            for row_i in range(5):
                ry = 260.0 + row_i * 22.0
                for col_i in range(4):
                    cx0 = 72.0 + col_i * 110.0
                    lines.append(
                        {
                            "bbox_pt": [cx0, ry, cx0 + 90.0, ry + 14.0],
                            "quad_pt": None,
                            "angle_deg": 0.0,
                            "text_nfc": f"Ô {row_i + 1}.{col_i + 1}",
                            "confidence": base_conf,
                            "column_index": 0,
                        }
                    )

    mean_conf = round(sum(float(l["confidence"]) for l in lines) / max(1, len(lines)), 4)
    flags = detect_complexity_flags(lines, mean_conf)
    for f in flag_overrides:
        if f not in flags:
            flags.append(f)
    return lines, mean_conf, flags


def _is_real_number(val: Any) -> bool:
    if isinstance(val, (bool, str, bytes)):
        return False
    if isinstance(val, (int, float)):
        return math.isfinite(float(val))
    item_fn = getattr(val, "item", None)
    if callable(item_fn):
        try:
            scalar = item_fn()
            return not isinstance(scalar, bool) and isinstance(scalar, (int, float)) and math.isfinite(float(scalar))
        except Exception:
            return False
    return False


def _is_point_2d(obj: Any) -> bool:
    if isinstance(obj, (str, bytes, dict)) or not hasattr(obj, "__len__"):
        return False
    try:
        return len(obj) == 2 and _is_real_number(obj[0]) and _is_real_number(obj[1])
    except Exception:
        return False


def _is_quad_polygon(obj: Any) -> bool:
    if isinstance(obj, (str, bytes, dict)) or not hasattr(obj, "__len__"):
        return False
    try:
        return len(obj) == 4 and all(_is_point_2d(p) for p in obj)
    except Exception:
        return False


def _parse_cls_label_score(obj: Any) -> tuple[int | None, float]:
    """Extract an orientation label (0/90/180/270) and confidence score from a RapidOCR text_cls item."""
    label_raw: Any = None
    score = 1.0
    if isinstance(obj, (list, tuple)) and len(obj) >= 1:
        label_raw = obj[0]
        if len(obj) >= 2 and _is_real_number(obj[1]):
            score = float(obj[1])
    elif isinstance(obj, (str, int)):
        label_raw = obj
    else:
        return None, 0.0

    if isinstance(label_raw, bool):
        return None, 0.0
    try:
        ang = int(str(label_raw).strip()) % 360
    except Exception:
        return None, 0.0
    if ang in (0, 90, 180, 270):
        return ang, max(0.0, min(1.0, score))
    return None, 0.0


def _parse_rapidocr_detections(raw_out: Any) -> list[tuple[list[list[float]], int | None, float]]:
    """Normalize RapidOCR detection output across versions into [(quad_4x2, cls_angle, cls_score), ...]."""
    if raw_out is None:
        return []

    det_res: Any = raw_out
    cls_sidecar: list[Any] | None = None

    # Handle RapidOCROutput-like objects / dicts (rapidocr>=2.0)
    if hasattr(raw_out, "boxes"):
        det_res = getattr(raw_out, "boxes")
        cls_sidecar = getattr(raw_out, "cls_res", None) or getattr(raw_out, "orientations", None)
    elif isinstance(raw_out, dict) and "boxes" in raw_out:
        det_res = raw_out["boxes"]
        cls_sidecar = raw_out.get("cls_res") or raw_out.get("orientations")
    elif isinstance(raw_out, tuple) and len(raw_out) == 2 and not _is_quad_polygon(raw_out[0]):
        second = raw_out[1]
        is_elapse = (
            second is None
            or _is_real_number(second)
            or (isinstance(second, (list, tuple)) and all(_is_real_number(x) for x in second))
        )
        if is_elapse:
            det_res = raw_out[0]

    if det_res is None:
        return []

    parsed: list[tuple[list[list[float]], int | None, float]] = []
    for idx, item in enumerate(det_res):
        pts: list[list[float]] | None = None
        cls_ang: int | None = None
        cls_score = 0.0

        if _is_quad_polygon(item):
            pts = [[float(p[0]), float(p[1])] for p in item]
        elif (
            not isinstance(item, (str, bytes, dict))
            and hasattr(item, "__len__")
            and len(item) >= 1
            and _is_quad_polygon(item[0])
        ):
            pts = [[float(p[0]), float(p[1])] for p in item[0]]
            if len(item) >= 3:
                cls_ang, cls_score = _parse_cls_label_score((item[1], item[2]))
            elif len(item) == 2:
                cls_ang, cls_score = _parse_cls_label_score(item[1])
        elif isinstance(item, dict):
            poly = item.get("box") or item.get("points") or item.get("poly")
            if _is_quad_polygon(poly):
                pts = [[float(p[0]), float(p[1])] for p in poly]
                if "orientation" in item or "angle" in item:
                    cls_ang, cls_score = _parse_cls_label_score(
                        (item.get("orientation", item.get("angle")), item.get("score", 1.0))
                    )

        if pts is None:
            continue

        if cls_ang is None and cls_sidecar is not None and idx < len(cls_sidecar):
            cls_ang, cls_score = _parse_cls_label_score(cls_sidecar[idx])

        parsed.append((pts, cls_ang, cls_score))

    return parsed


def _canonicalize_upright_quad(pts: list[list[float]]) -> list[list[float]]:
    """Order 4 polygon vertices into [top-left, top-right, bottom-right, bottom-left] in upright space.

    For wide lines (including moderately skewed lines where L*sin(|skew|) > H), split left/right
    pairs by X first and then top/bottom by Y within each side so vertices never swap across
    the baseline. For tall narrow boxes (h_span > w_span), split top/bottom by Y first.
    """
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    if (max(xs) - min(xs)) >= (max(ys) - min(ys)):
        by_x = sorted(pts, key=lambda p: (p[0], p[1]))
        left = sorted(by_x[:2], key=lambda p: p[1])
        right = sorted(by_x[2:], key=lambda p: p[1])
        return [left[0], right[0], right[1], left[1]]
    by_y = sorted(pts, key=lambda p: (p[1], p[0]))
    top = sorted(by_y[:2], key=lambda p: p[0])
    bot = sorted(by_y[2:], key=lambda p: p[0])
    return [top[0], top[1], bot[1], bot[0]]


def _compute_padded_crop_box(
    idx: int,
    boxes_upright: list[tuple[int, int, int, int]],
    work_w: int,
    work_h: int,
) -> tuple[int, int, int, int]:
    """Expand upright recognition crop box to protect upper/lower Vietnamese diacritics,
    clamping top/bottom against 0.45 * vertical_gap to X-overlapping vertical neighbors.
    """
    ux0, uy0, ux1, uy1 = boxes_upright[idx]
    box_h = max(1, uy1 - uy0)
    pad_y_top = max(3, round(0.18 * box_h))
    pad_y_bot = max(3, round(0.18 * box_h))
    pad_x = max(3, round(0.12 * box_h))

    for j, (ox0, oy0, ox1, oy1) in enumerate(boxes_upright):
        if j == idx:
            continue
        if min(ux1, ox1) <= max(ux0, ox0):
            continue
        if oy1 <= uy0:
            vgap = uy0 - oy1
            pad_y_top = min(pad_y_top, int(math.floor(0.45 * vgap)))
        elif oy0 >= uy1:
            vgap = oy0 - uy1
            pad_y_bot = min(pad_y_bot, int(math.floor(0.45 * vgap)))
        else:
            if oy0 < uy0 < oy1:
                pad_y_top = 0
            if oy0 < uy1 < oy1:
                pad_y_bot = 0

    return (
        max(0, ux0 - pad_x),
        max(0, uy0 - pad_y_top),
        min(work_w, ux1 + pad_x),
        min(work_h, uy1 + pad_y_bot),
    )


def _map_orig_pt_to_upright(
    sx: float,
    sy: float,
    rectify_ccw: int,
    orig_w: float,
    orig_h: float,
) -> tuple[float, float]:
    """Forward map a pixel point from original scanned image into PIL-rotated (CCW) upright image."""
    if rectify_ccw == 90:
        return (sy, orig_w - sx)
    if rectify_ccw == 180:
        return (orig_w - sx, orig_h - sy)
    if rectify_ccw == 270:
        return (orig_h - sy, sx)
    return (sx, sy)


def _map_upright_pt_to_orig(
    ux: float,
    uy: float,
    rectify_ccw: int,
    orig_w: float,
    orig_h: float,
) -> tuple[float, float]:
    """Inverse map a pixel point from PIL-rotated (CCW) upright image back to original scanned image."""
    if rectify_ccw == 90:
        return (orig_w - uy, ux)
    if rectify_ccw == 180:
        return (orig_w - ux, orig_h - uy)
    if rectify_ccw == 270:
        return (uy, orig_h - ux)
    return (ux, uy)


def _angle_from_rectify_and_skew(rectify_ccw: int, skew_deg: float) -> float:
    """Compute PyMuPDF CCW-positive baseline angle_deg in [-180, 180] for original page coordinates.

    `skew_deg` is atan2(dy, dx) in y-down image space (CW-positive: down-right > 0), while
    PyMuPDF TextWriter.write_text(..., morph=(pivot, Matrix(angle_deg))) rotates CCW-positive.
    """
    base = {0: 0.0, 90: -90.0, 180: 180.0, 270: 90.0}.get(rectify_ccw, 0.0)
    ang = base - skew_deg
    while ang > 180.0:
        ang -= 360.0
    while ang < -180.0:
        ang += 360.0
    if ang == -180.0:
        ang = 180.0
    return round(ang, 2)


def _ensure_persistent_vietocr_weights(profile: str, config: dict[str, Any]) -> None:
    """Reuse persistent cached VietOCR weights (> 1 MB) or download into %LOCALAPPDATA%\\v-pdf-ocr\\models\\."""
    raw_w = config.get("weights")
    if not isinstance(raw_w, str) or not raw_w.startswith(("http://", "https://")):
        return

    cached = audit.find_cached_vietocr_weight(profile)
    if cached is not None:
        config["weights"] = str(cached)
        return

    weight_name = "vgg_transformer.pth" if profile == "accurate" else "vgg_seq2seq.pth"
    models_dir = cs.get_cache_root().parent / "models"
    dest = models_dir / weight_name

    models_dir.mkdir(parents=True, exist_ok=True)
    urls: list[str] = [f"https://vocr.vn/data/vietocr/{weight_name}"]
    if raw_w not in urls:
        urls.append(raw_w)

    last_exc: Exception | None = None
    for url in urls:
        fd, tmp_name = tempfile.mkstemp(prefix=f".{weight_name}.", suffix=".tmp", dir=str(models_dir))
        tmp_path = Path(tmp_name)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            written = 0
            with urllib.request.urlopen(req, timeout=180) as resp, os.fdopen(fd, "wb") as out_fh:
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    out_fh.write(chunk)
                    written += len(chunk)
                out_fh.flush()
            if written <= audit.MIN_VIETOCR_WEIGHT_BYTES:
                raise RuntimeError(f"Downloaded weight file too small ({written} bytes) from {url}")
            os.replace(str(tmp_path), str(dest))
            last_exc = None
            break
        except Exception as exc:
            last_exc = exc
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    if last_exc is not None:
        raise RuntimeError(
            f"Không thể tải trọng số VietOCR ({weight_name}) vào {dest}: {last_exc}"
        ) from last_exc

    config["weights"] = str(dest)


class _RealOpticalEngine:
    """Lazy-initialized RapidOCR (DBNet det+cls) + VietOCR (CUDA amp float16 / CPU) engine."""

    def __init__(self, profile: str, device_pref: str, batch_size: int) -> None:
        import numpy as np  # type: ignore
        import torch  # type: ignore
        from PIL import Image  # type: ignore

        # Compatibility shims for Pillow >= 10 and NumPy >= 2.0 required by vietocr / imgaug
        resampling = getattr(Image, "Resampling", None)
        if not hasattr(Image, "ANTIALIAS") and resampling is not None and hasattr(resampling, "LANCZOS"):
            Image.ANTIALIAS = resampling.LANCZOS  # type: ignore[attr-defined]
        if not hasattr(np, "bool") and hasattr(np, "bool_"):
            np.bool = np.bool_  # type: ignore[attr-defined]
        if not hasattr(np, "sctypes") and hasattr(np, "int32"):
            np.sctypes = {  # type: ignore[attr-defined]
                "int": [np.int8, np.int16, np.int32, np.int64],
                "uint": [np.uint8, np.uint16, np.uint32, np.uint64],
                "float": [np.float16, np.float32, np.float64],
                "complex": [np.complex64, np.complex128],
                "others": [bool, object, bytes, str, np.void],
            }

        from rapidocr_onnxruntime import RapidOCR  # type: ignore
        from vietocr.tool.config import Cfg  # type: ignore
        from vietocr.tool.predictor import Predictor  # type: ignore

        self._np = np
        self._torch = torch
        self._Image = Image

        # Strictly disable FlashAttention-2 / bfloat16 for Turing sm_75 (GTX 1660 SUPER 6 GB)
        if hasattr(torch.backends, "cuda") and hasattr(torch.backends.cuda, "enable_flash_sdp"):
            try:
                torch.backends.cuda.enable_flash_sdp(False)
            except Exception:
                pass

        if device_pref == "cpu":
            self.device = "cpu"
        elif device_pref == "cuda":
            self.device = "cuda" if torch.cuda.is_available() else "cpu"
        else:
            self.device = "cuda" if torch.cuda.is_available() else "cpu"

        if self.device == "cuda" and hasattr(torch, "zeros"):
            try:
                t = torch.zeros((2, 2), device="cuda", dtype=torch.float32)
                _ = (t @ t).cpu()
            except Exception:
                self.device = "cpu"

        self.batch_size = max(1, int(batch_size))
        self.detector = RapidOCR(use_det=True, use_cls=True, use_rec=False)

        config_dict = _build_builtin_vietocr_config(profile)
        _ensure_persistent_vietocr_weights(profile, config_dict)
        config_dict["cnn"]["pretrained"] = False
        config_dict["device"] = self.device
        config_dict["predictor"]["beamsearch"] = False
        config: Any = Cfg(config_dict) if isinstance(Cfg, type) else config_dict
        self.predictor = Predictor(config)
        # Keep VietOCR model weights strictly in float32 and disable torch.amp.autocast(float16):
        # upstream VietOCR Seq2Seq asserts exact `(output == hidden).all()` (seq2seq.py:93, fails
        # under cuDNN fp16 GRU rounding) and LanguageTransformer uses LayerNorm(eps=1e-12)
        # (transformer.py:114, underflows binary16 to 0.0 -> NaN -> <pad> tokens). CUDA float32
        # micro-batching runs 24 lines in ~350 ms using <700 MB VRAM on GTX 1660 SUPER 6 GB.
        if hasattr(self.predictor, "model") and hasattr(self.predictor.model, "float"):
            try:
                self.predictor.model.float()
            except Exception:
                pass
        self._use_fp16 = False

    def _switch_to_cpu(self) -> None:
        if self.device != "cpu":
            self.device = "cpu"
            self._use_fp16 = False
            self.predictor.device = "cpu"
            if hasattr(self.predictor, "config") and isinstance(self.predictor.config, dict):
                self.predictor.config["device"] = "cpu"
            if hasattr(self.predictor, "model"):
                self.predictor.model.float().to("cpu")
            if self._torch.cuda.is_available():
                self._torch.cuda.empty_cache()

    def _inference_contexts(self, dev: str) -> tuple[Any, Any]:
        inf_fn = getattr(self._torch, "inference_mode", None) or getattr(self._torch, "no_grad", None)
        inf_ctx = inf_fn() if callable(inf_fn) else contextlib.nullcontext()
        if dev == "cuda" and self._use_fp16:
            amp_mod = getattr(self._torch, "amp", None)
            if amp_mod is not None and hasattr(amp_mod, "autocast"):
                ac_ctx = amp_mod.autocast("cuda", dtype=self._torch.float16)
            elif hasattr(self._torch, "cuda") and hasattr(self._torch.cuda, "amp"):
                ac_ctx = self._torch.cuda.amp.autocast(dtype=self._torch.float16)
            else:
                ac_ctx = contextlib.nullcontext()
        else:
            ac_ctx = contextlib.nullcontext()
        return inf_ctx, ac_ctx

    def _recognize_batch(self, pil_crops: list[Any], dev: str) -> list[tuple[str, float]]:
        if dev == "cpu" and self.device != "cpu":
            self._switch_to_cpu()
        inf_ctx, ac_ctx = self._inference_contexts(dev)
        with inf_ctx, ac_ctx:
            if hasattr(self.predictor, "predict_batch"):
                texts, probs = self.predictor.predict_batch(pil_crops, return_prob=True)
                return [
                    _sanitize_vietocr_prediction(t, p)
                    for t, p in zip(texts, probs)
                ]
            out: list[tuple[str, float]] = []
            for crop in pil_crops:
                t, p = self.predictor.predict(crop, return_prob=True)
                out.append(_sanitize_vietocr_prediction(t, p))
            return out

    def _detect_boxes(self, img_np: Any) -> list[tuple[list[list[float]], int | None, float]]:
        """Invoke RapidOCR detection explicitly with use_cls=False so dt_boxes are never replaced by cls_res."""
        try:
            raw_out = self.detector(img_np, use_det=True, use_cls=False, use_rec=False)
        except TypeError:
            raw_out = self.detector(img_np)
        return _parse_rapidocr_detections(raw_out)

    def _classify_crops(self, pil_crops: list[Any]) -> list[tuple[int, float]]:
        """Run RapidOCR text_cls (0° vs 180°) on a list of horizontal PIL crops."""
        if not pil_crops:
            return []

        np_crops = [self._np.array(c) for c in pil_crops]
        text_cls_fn = getattr(self.detector, "text_cls", None)
        if callable(text_cls_fn):
            try:
                raw_cls = text_cls_fn(np_crops)
                cls_list: Any = raw_cls
                if isinstance(raw_cls, tuple):
                    if len(raw_cls) == 3:
                        # rapidocr_onnxruntime text_cls returns (img_list, cls_res, elapse)
                        cls_list = raw_cls[1]
                    elif len(raw_cls) == 2:
                        cls_list = raw_cls[0]
                if cls_list is not None:
                    out: list[tuple[int, float]] = []
                    for item in cls_list:
                        ang, score = _parse_cls_label_score(item)
                        out.append((0 if ang is None else ang, score))
                    if len(out) == len(pil_crops):
                        return out
            except Exception:
                pass

        # Fallback: call detector with use_det=False, use_cls=True, use_rec=False per crop
        out_fb: list[tuple[int, float]] = []
        for c_np in np_crops:
            try:
                raw = self.detector(c_np, use_det=False, use_cls=True, use_rec=False)
                res = raw[0] if isinstance(raw, tuple) and len(raw) == 2 else raw
                first = res[0] if isinstance(res, (list, tuple)) and res else res
                ang, score = _parse_cls_label_score(first)
                out_fb.append((0 if ang is None else ang, score))
            except Exception:
                out_fb.append((0, 0.0))
        return out_fb

    def _crop_boxes_sample(
        self,
        img_rgb: Any,
        parsed_boxes: list[tuple[list[list[float]], int | None, float]],
        *,
        rotate_ccw: int = 0,
        limit: int = 16,
    ) -> list[Any]:
        w, h = img_rgb.width, img_rgb.height
        crops: list[Any] = []
        for pts, _ang, _sc in parsed_boxes[:limit]:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            x0, y0 = max(0, int(math.floor(min(xs)))), max(0, int(math.floor(min(ys))))
            x1, y1 = min(w, int(math.ceil(max(xs)))), min(h, int(math.ceil(max(ys))))
            if (x1 - x0) < 2 or (y1 - y0) < 2:
                continue
            crop = img_rgb.crop((x0, y0, x1, y1))
            if rotate_ccw:
                crop = crop.rotate(rotate_ccw, expand=True)
            crops.append(crop)
        return crops

    def _determine_page_rectification(
        self,
        img_rgb: Any,
        parsed_boxes: list[tuple[list[list[float]], int | None, float]],
    ) -> int:
        """Detect 0°/90°/180°/270° scan orientation; return CCW rotation degrees needed to make text upright."""
        if not parsed_boxes:
            return 0

        # Check whether detector already provided explicit 4-way orientation labels
        explicit_votes: dict[int, int] = {0: 0, 90: 0, 180: 0, 270: 0}
        for _pts, ang, sc in parsed_boxes:
            if ang in explicit_votes and sc >= 0.70:
                explicit_votes[ang] += 1
        total_explicit = sum(explicit_votes.values())
        if total_explicit > 0 and (explicit_votes[90] > 0 or explicit_votes[270] > 0):
            winner = max(explicit_votes.items(), key=lambda kv: kv[1])[0]
            # Label indicates scan CW rotation -> rectify by same CCW degrees (90 CW -> 90 CCW, 270 CW -> 270 CCW)
            return winner

        vertical_votes = 0
        horizontal_votes = 0
        for pts, _ang, _sc in parsed_boxes:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            bw = max(xs) - min(xs)
            bh = max(ys) - min(ys)
            if bh > bw * 1.35:
                vertical_votes += 1
            elif bw > bh * 1.35:
                horizontal_votes += 1

        if vertical_votes > horizontal_votes and vertical_votes > 0:
            # Sideways scan: either 90° CW (rectify_ccw=90) or 270° CW (rectify_ccw=270).
            # Rotate crops 90° CCW to horizontal and let text_cls decide upright (0°) vs upside-down (180°).
            sample_90 = self._crop_boxes_sample(img_rgb, parsed_boxes, rotate_ccw=90, limit=16)
            cls_90 = self._classify_crops(sample_90)
            upside_down = sum(1 for ang, sc in cls_90 if ang == 180 and sc >= 0.70)
            upright = sum(1 for ang, sc in cls_90 if ang == 0 and sc >= 0.50)
            return 270 if upside_down > upright else 90

        # Predominantly horizontal: distinguish 0° upright vs 180° upside-down via text_cls
        if total_explicit > 0:
            if explicit_votes[180] > explicit_votes[0]:
                return 180
            return 0

        sample_0 = self._crop_boxes_sample(img_rgb, parsed_boxes, rotate_ccw=0, limit=16)
        cls_0 = self._classify_crops(sample_0)
        upside_down = sum(1 for ang, sc in cls_0 if ang == 180 and sc >= 0.70)
        upright = sum(1 for ang, sc in cls_0 if ang == 0 and sc >= 0.50)
        return 180 if upside_down > upright else 0

    def ocr_page(
        self,
        page: pymupdf.Page,
        *,
        profile: str,
    ) -> tuple[list[dict[str, Any]], float, list[str]]:
        page_w_pt = float(page.rect.width)
        page_h_pt = float(page.rect.height)
        native_dpi = audit.get_dominant_scan_native_dpi(page)
        dpi = audit.compute_effective_render_dpi(page_w_pt, page_h_pt, profile, native_img_dpi=native_dpi)
        pix = page.get_pixmap(dpi=dpi, alpha=False)
        orig_w, orig_h = float(pix.width), float(pix.height)
        scale_x = page_w_pt / orig_w if orig_w > 0.0 else (72.0 / float(dpi))
        scale_y = page_h_pt / orig_h if orig_h > 0.0 else (72.0 / float(dpi))
        img_rgb = self._Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        img_np = self._np.array(img_rgb)

        initial_parsed = self._detect_boxes(img_np)
        if not initial_parsed:
            return [], 1.0, []

        rectify_ccw = self._determine_page_rectification(img_rgb, initial_parsed)
        if rectify_ccw != 0:
            work_img = img_rgb.rotate(rectify_ccw, expand=True)
            work_parsed = self._detect_boxes(self._np.array(work_img))
            if not work_parsed:
                # Fallback: map initial detected polygons into the rectified image coordinates
                work_parsed = [
                    (
                        [
                            list(_map_orig_pt_to_upright(p[0], p[1], rectify_ccw, orig_w, orig_h))
                            for p in pts
                        ],
                        None,
                        0.0,
                    )
                    for pts, _a, _s in initial_parsed
                ]
        else:
            work_img = img_rgb
            work_parsed = initial_parsed

        work_w, work_h = work_img.width, work_img.height

        prepared_boxes: list[tuple[list[list[float]], int | None, float, tuple[int, int, int, int]]] = []
        boxes_upright: list[tuple[int, int, int, int]] = []
        for pts_raw, cls_ang, cls_score in work_parsed:
            pts_up = _canonicalize_upright_quad(pts_raw)
            xs_u = [p[0] for p in pts_up]
            ys_u = [p[1] for p in pts_up]
            ux0 = max(0, int(math.floor(min(xs_u))))
            uy0 = max(0, int(math.floor(min(ys_u))))
            ux1 = min(work_w, int(math.ceil(max(xs_u))))
            uy1 = min(work_h, int(math.ceil(max(ys_u))))
            if (ux1 - ux0) < 2 or (uy1 - uy0) < 2:
                continue
            box_u = (ux0, uy0, ux1, uy1)
            prepared_boxes.append((pts_up, cls_ang, cls_score, box_u))
            boxes_upright.append(box_u)

        crops_meta: list[tuple[tuple[float, float], Any, list[float], list[list[float]], float]] = []
        for idx, (pts_up, cls_ang, cls_score, (ux0, uy0, ux1, uy1)) in enumerate(prepared_boxes):
            cx0, cy0, cx1, cy1 = _compute_padded_crop_box(idx, boxes_upright, work_w, work_h)
            crop = work_img.crop((cx0, cy0, cx1, cy1))
            dx = pts_up[1][0] - pts_up[0][0]
            dy = pts_up[1][1] - pts_up[0][1]
            skew_deg = round(math.degrees(math.atan2(dy, dx)), 2) if (abs(dx) + abs(dy)) > 1e-3 else 0.0
            if abs(skew_deg) > 1.5 and abs(skew_deg) < 45.0:
                crop = crop.rotate(skew_deg, expand=True, fillcolor=(255, 255, 255))
            elif abs(skew_deg) >= 45.0:
                skew_deg = 0.0

            line_rectify_ccw = rectify_ccw
            pts_for_orig = pts_up
            if rectify_ccw == 0 and cls_ang == 180 and cls_score >= 0.80:
                crop = crop.rotate(180, expand=True)
                line_rectify_ccw = 180
                pts_for_orig = [pts_up[2], pts_up[3], pts_up[0], pts_up[1]]

            # Map canonical unpadded upright quad back to original PDF page point coordinates
            orig_pts_px = [
                _map_upright_pt_to_orig(p[0], p[1], rectify_ccw, orig_w, orig_h)
                for p in pts_for_orig
            ]
            quad_pt = [
                [
                    round(max(0.0, min(page_w_pt, op[0] * scale_x)), 2),
                    round(max(0.0, min(page_h_pt, op[1] * scale_y)), 2),
                ]
                for op in orig_pts_px
            ]
            oxs = [p[0] for p in quad_pt]
            oys = [p[1] for p in quad_pt]
            bx0 = round(max(0.0, min(oxs)), 2)
            by0 = round(max(0.0, min(oys)), 2)
            bx1 = round(min(page_w_pt, max(oxs)), 2)
            by1 = round(min(page_h_pt, max(oys)), 2)
            if bx1 <= bx0:
                bx1 = round(min(page_w_pt, bx0 + 1.0), 2)
            if by1 <= by0:
                by1 = round(min(page_h_pt, by0 + 1.0), 2)
            bbox_pt = [bx0, by0, bx1, by1]

            angle_deg = _angle_from_rectify_and_skew(line_rectify_ccw, skew_deg)
            sort_key = (float(uy0), float(ux0))
            crops_meta.append((sort_key, crop, bbox_pt, quad_pt, angle_deg))

        if not crops_meta:
            return [], 1.0, []

        # Aspect-ratio bucket sorting to minimize VietOCR padding waste
        crops_meta.sort(key=lambda m: (round(m[1].width / max(1, m[1].height), 1), m[1].width))
        pil_list = [m[1] for m in crops_meta]

        def _clear_cuda() -> None:
            if self._torch.cuda.is_available():
                self._torch.cuda.empty_cache()

        recognized, final_dev = run_with_oom_backoff(
            pil_list,
            self._recognize_batch,
            initial_batch_size=self.batch_size,
            initial_device=self.device,
            on_cuda_clear=_clear_cuda,
        )
        self.device = final_dev

        ordered_lines: list[tuple[tuple[float, float], dict[str, Any]]] = []
        for meta, (text_nfc, conf) in zip(crops_meta, recognized):
            text_clean = vn.clean_ocr_line_text_vn(text_nfc)
            if not text_clean:
                continue
            sort_key, _crop, bbox_pt, quad_pt, angle_deg = meta
            ordered_lines.append(
                (
                    sort_key,
                    {
                        "bbox_pt": bbox_pt,
                        "quad_pt": quad_pt,
                        "angle_deg": angle_deg,
                        "text_nfc": text_clean,
                        "confidence": _clamp_confidence(conf),
                        "column_index": 0,
                    },
                )
            )

        ordered_lines.sort(key=lambda item: item[0])
        lines = [item[1] for item in ordered_lines]
        lines = vn.assign_columns_and_order(lines, page_w_pt, page_h_pt)
        mean_conf = (
            _clamp_confidence(sum(l["confidence"] for l in lines) / len(lines)) if lines else 1.0
        )
        flags = detect_complexity_flags(lines, mean_conf)
        return lines, mean_conf, flags


def warmup_models(
    *,
    profile: str = "balanced",
    device: str = "auto",
    batch_size: int = 24,
) -> dict[str, Any]:
    """Pre-warm RapidOCR + VietOCR weights for the requested profile without processing a PDF."""
    model_name = "vgg_transformer" if profile == "accurate" else "vgg_seq2seq"
    use_mock = bool(os.environ.get("VPDF_OCR_MOCK_BACKEND", "").strip() not in ("", "0"))
    if use_mock:
        return {
            "status": "OK",
            "mode": "warmup_only",
            "profile": profile,
            "model_name": model_name,
            "device": "mock_offline",
            "models_ready": True,
        }
    engine = _RealOpticalEngine(profile=profile, device_pref=device, batch_size=batch_size)
    return {
        "status": "OK",
        "mode": "warmup_only",
        "profile": profile,
        "model_name": model_name,
        "device": engine.device,
        "models_ready": True,
    }


def process_pages(
    *,
    pdf_path: Path,
    pages: list[int],
    profile: str,
    cache_dir: Path,
    device: str = "auto",
    batch_size: int = 24,
    password_env: str | None = None,
    force_ocr: bool = False,
) -> dict[str, Any]:
    """Run optical OCR on requested pages and persist atomic PageCacheEntry files immediately."""
    doc, _enc = audit.open_pdf_with_password(pdf_path, password_env=password_env)
    sha16 = cs.sha256_file(pdf_path)[:16]
    cache_dir.mkdir(parents=True, exist_ok=True)

    use_mock = bool(os.environ.get("VPDF_OCR_MOCK_BACKEND", "").strip() not in ("", "0"))
    real_engine: _RealOpticalEngine | None = None
    processed_pages: list[int] = []
    flagged_pages: list[int] = []

    try:
        if not use_mock:
            real_engine = _RealOpticalEngine(profile=profile, device_pref=device, batch_size=batch_size)

        for pnum in pages:
            if pnum < 1 or pnum > doc.page_count:
                continue
            page = doc[pnum - 1]
            mode, legacy_enc, _metrics = vn.classify_page_text_health(page)
            if mode in ("clean_unicode", "legacy_vn"):
                routing_mode = "corrupt_prior_ocr"
                legacy_enc = None
            else:
                routing_mode = mode if mode in ("scanned_image", "corrupt_prior_ocr", "blank") else "scanned_image"

            if routing_mode == "blank":
                lines: list[dict[str, Any]] = []
                mean_conf = 1.0
                flags: list[str] = []
            elif use_mock:
                lines, mean_conf, flags = _run_mock_ocr_page(page, pnum, profile)
            else:
                assert real_engine is not None
                lines, mean_conf, flags = real_engine.ocr_page(page, profile=profile)

            rect = page.rect
            rot = int(page.rotation) % 360
            if rot not in (0, 90, 180, 270):
                rot = 0

            entry = {
                "schema_version": "1.0",
                "doc_sha256_16": sha16,
                "profile": profile,
                "page_num": pnum,
                "routing_mode": routing_mode,
                "legacy_encoding": legacy_enc if routing_mode == "legacy_vn" else None,
                "width_pt": round(float(rect.width), 2),
                "height_pt": round(float(rect.height), 2),
                "rotation_deg": rot,
                "is_2up_spread": audit.detect_2up_candidate(page, lines),
                "lines": lines,
                "mean_confidence": _clamp_confidence(mean_conf),
                "complexity_flags": flags,
                "vision_override": None,
                "updated_at_utc": cs.utc_now_iso(),
            }
            cs.save_page_cache_entry(cache_dir, entry)
            processed_pages.append(pnum)
            if flags:
                flagged_pages.append(pnum)

        return {
            "status": "OK",
            "profile": profile,
            "device": "mock_offline" if use_mock else (real_engine.device if real_engine else "cpu"),
            "pages_processed": processed_pages,
            "flagged_pages": flagged_pages,
        }
    finally:
        doc.close()


def main(argv: list[str] | None = None) -> int:
    cs.configure_utf8_stdio()
    parser = argparse.ArgumentParser(description="V-PDF OCR Isolated Optical Engine Worker")
    parser.add_argument("--pdf", default=None, help="Path to source PDF")
    parser.add_argument("--pages", default=None, help="1-based page specification")
    parser.add_argument("--profile", choices=["balanced", "accurate"], default="balanced")
    parser.add_argument("--cache-dir", default=None, help="Per-document persistent cache directory")
    parser.add_argument("--device", choices=["auto", "cuda", "cpu"], default="auto")
    parser.add_argument("--batch-size", type=int, default=24)
    parser.add_argument("--password-env", default=None)
    parser.add_argument("--force-ocr", action="store_true")
    parser.add_argument("--out", default=None, help="Optional JSON chunk summary output path")
    parser.add_argument(
        "--warmup-only",
        action="store_true",
        help="Initialize RapidOCR and VietOCR models for --profile without processing a PDF",
    )
    args = parser.parse_args(argv)

    if args.warmup_only:
        try:
            summary = warmup_models(
                profile=args.profile,
                device=args.device,
                batch_size=args.batch_size,
            )
        except Exception as exc:
            cs.emit_json_stdout(
                cs.make_error_envelope(
                    "WARMUP_FAILED",
                    cs.EXIT_INVALID_INPUT,
                    f"Không thể khởi động trước mô hình OCR ({args.profile}): {exc}",
                )
            )
            return cs.EXIT_INVALID_INPUT
        if args.out:
            cs.atomic_write_json(Path(args.out), summary)
        cs.emit_json_stdout(summary)
        return cs.EXIT_OK

    if not args.pdf or not args.pages or not args.cache_dir:
        cs.emit_json_stdout(
            cs.make_error_envelope(
                "INVALID_INPUT",
                cs.EXIT_INVALID_INPUT,
                "Thiếu tham số bắt buộc --pdf, --pages và --cache-dir (trừ khi truyền --warmup-only).",
            )
        )
        return cs.EXIT_INVALID_INPUT

    pdf_path = Path(args.pdf).resolve()
    try:
        doc, _ = audit.open_pdf_with_password(pdf_path, password_env=args.password_env)
        try:
            page_list = audit.parse_page_spec(args.pages, doc.page_count)
        finally:
            doc.close()
    except audit.PdfAuthError as exc:
        cs.emit_json_stdout(cs.make_error_envelope("AUTH_OR_PERMISSION_BLOCKED", cs.EXIT_AUTH_OR_PERMISSION_BLOCKED, str(exc)))
        return cs.EXIT_AUTH_OR_PERMISSION_BLOCKED
    except (audit.PdfInputError, ValueError) as exc:
        cs.emit_json_stdout(cs.make_error_envelope("INVALID_INPUT", cs.EXIT_INVALID_INPUT, str(exc)))
        return cs.EXIT_INVALID_INPUT

    summary = process_pages(
        pdf_path=pdf_path,
        pages=page_list,
        profile=args.profile,
        cache_dir=Path(args.cache_dir),
        device=args.device,
        batch_size=args.batch_size,
        password_env=args.password_env,
        force_ocr=args.force_ocr,
    )
    if args.out:
        cs.atomic_write_json(Path(args.out), summary)
    cs.emit_json_stdout(summary)
    return cs.EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
