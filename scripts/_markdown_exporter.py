"""Layout-aware Markdown (.md) and plain-text (.txt) exporter.

Implements:
- Horizontal X-projection valley 2-up / two-column detector assigning OcrTextLine.column_index (0, 1, 2).
- Sliding/document _chrome_key running header/footer and standalone printed page-number stripper.
- Intra-paragraph wrapped-line merger and Vietnamese structural heading promoter.
- PageCacheEntry.vision_override splicing for user-approved Vision rescue pages.
- Guaranteed trailing LF ('\\n', >= 1 byte) even on all-blank documents, 100% Unicode NFC.
"""

from __future__ import annotations

import math
import re
import statistics
from collections import Counter
from typing import Any

import _vn_text as vn

_STANDALONE_PAGE_NUM_RE = re.compile(
    r"^\s*(?:[-–—]\s*)?(?:trang|page|tr\.?|p\.?)?\s*(?:\d{1,5}|[ivxlcdm]{1,7})(?:\s*[-–—])?\s*$",
    re.IGNORECASE,
)
_HEADING_L1_RE = re.compile(
    r"^(?:PHẦN|CHƯƠNG|LỜI\s+NÓI\s+ĐẦU|LỜI\s+GIỚI\s+THIỆU|MỤC\s+LỤC|PHỤ\s+LỤC|"
    r"TÀI\s+LIỆU\s+THAM\s+KHẢO|PART|CHAPTER)\b",
    re.IGNORECASE,
)
_HEADING_L2_RE = re.compile(
    r"^(?:MỤC|BÀI|SECTION|ĐIỀU|\d+\.\d+\.?)\s+\S",
    re.IGNORECASE,
)
_HEADING_L3_RE = re.compile(r"^\d+\.\d+\.\d+\.?\s+\S")
_LIST_ITEM_RE = re.compile(r"^(?:[-•*+–—]\s+|\(?[a-zđ0-9]{1,3}[\)\.]\s+)", re.IGNORECASE)

# Re-export shared 2-column reading-order helper from _vn_text for caller compatibility
assign_columns_and_order = vn.assign_columns_and_order


def _line_height(line: dict[str, Any]) -> float:
    b = line["bbox_pt"]
    return max(1.0, float(b[3]) - float(b[1]))


def _line_mid_y(line: dict[str, Any]) -> float:
    b = line["bbox_pt"]
    return (float(b[1]) + float(b[3])) * 0.5


def _is_in_chrome_band(line: dict[str, Any], height_pt: float) -> bool:
    if height_pt <= 0:
        return False
    my = _line_mid_y(line)
    return (my <= 0.12 * height_pt) or (my >= 0.88 * height_pt)


def _is_standalone_page_number(text: str) -> bool:
    return bool(_STANDALONE_PAGE_NUM_RE.fullmatch(text.strip()))


def _detect_recurring_chrome_keys(
    entries: list[dict[str, Any]],
    median_h: float,
) -> set[str]:
    """Identify recurring running header/footer chrome keys across pages.

    Excludes large structural headings (height > 1.12 * median_h) so chapter titles near
    the top margin are never mistaken for small recurring running headers.
    """
    page_key_counts: Counter[str] = Counter()
    non_blank_pages = 0
    for entry in entries:
        if entry.get("vision_override") is not None:
            continue
        lines = entry.get("lines") or []
        if not lines:
            continue
        non_blank_pages += 1
        h = float(entry.get("height_pt", 842.0))
        keys_on_page: set[str] = set()
        for ln in lines:
            if _is_in_chrome_band(ln, h) and _line_height(ln) <= 1.12 * median_h:
                key = vn.chrome_key(ln.get("text_nfc", ""))
                if key and len(key) >= 3:
                    keys_on_page.add(key)
        for k in keys_on_page:
            page_key_counts[k] += 1

    if non_blank_pages < 2:
        return set()

    threshold = 3 if non_blank_pages >= 6 else max(2, math.ceil(0.40 * non_blank_pages))
    return {k for k, cnt in page_key_counts.items() if cnt >= threshold}


def _heading_level(text: str, height: float, median_h: float) -> int:
    s = text.strip()
    if not s or len(s) > 140:
        return 0
    if _HEADING_L1_RE.match(s):
        return 1
    if _HEADING_L3_RE.match(s) and not s.endswith(","):
        return 3
    if _HEADING_L2_RE.match(s) and not s.endswith(","):
        return 2
    if median_h > 0 and height >= 1.32 * median_h and not s.endswith((".", ",", ";")):
        return 1
    if median_h > 0 and height >= 1.18 * median_h and len(s) <= 100 and not s.endswith((",", ";")):
        return 2
    return 0


def _merge_column_lines(
    col_lines: list[dict[str, Any]],
    median_h: float,
    output_format: str,
) -> list[str]:
    if not col_lines:
        return []

    xs0 = sorted(float(ln["bbox_pt"][0]) for ln in col_lines)
    min_left = xs0[min(len(xs0) - 1, len(xs0) // 10)]
    max_right = max(float(ln["bbox_pt"][2]) for ln in col_lines)
    col_width = max(1.0, max_right - min_left)

    blocks: list[str] = []
    cur_parts: list[str] = []
    prev_line: dict[str, Any] | None = None

    def _flush() -> None:
        nonlocal cur_parts
        if cur_parts:
            merged = " ".join(cur_parts)
            merged = vn.clean_ocr_line_text_vn(merged)
            if merged:
                blocks.append(merged)
            cur_parts = []

    for ln in col_lines:
        txt = vn.clean_ocr_line_text_vn(str(ln.get("text_nfc", "")))
        if not txt:
            continue
        lh = _line_height(ln)
        h_lvl = _heading_level(txt, lh, median_h)

        if h_lvl > 0:
            _flush()
            if output_format == "md":
                blocks.append(f"{'#' * h_lvl} {txt}")
            else:
                blocks.append(txt)
            prev_line = None
            continue

        if _LIST_ITEM_RE.match(txt):
            _flush()
            cur_parts = [txt]
            prev_line = ln
            continue

        if prev_line is None or not cur_parts:
            cur_parts = [txt]
            prev_line = ln
            continue

        prev_txt = cur_parts[-1]
        should_break = vn.should_break_paragraph(
            prev_line,
            ln,
            min_left,
            col_width,
            median_h,
            prev_txt=prev_txt,
            cur_txt=txt,
        )
        if should_break:
            _flush()
            cur_parts = [txt]
        else:
            # Join hyphenated English wrap without stray space if previous ends with letter + '-'
            if re.search(r"[A-Za-z]-$", prev_txt) and re.match(r"^[a-z]", txt):
                cur_parts[-1] = prev_txt[:-1] + txt
            else:
                cur_parts.append(txt)
        prev_line = ln

    _flush()
    return blocks


def assemble_document_text(
    entries: list[dict[str, Any]],
    *,
    output_format: str = "md",
) -> str:
    """Assemble reading-order Markdown (.md) or plain text (.txt) from ordered PageCacheEntry items.

    Always returns Unicode NFC text with LF newlines and at least 1 byte ('\\n') even if all pages are blank.
    """
    if output_format not in ("md", "txt"):
        raise ValueError(f"Unsupported output_format: {output_format!r}")

    # Compute global median body line height first so chrome stripping never deletes large headings
    all_heights: list[float] = []
    for entry in entries:
        if entry.get("vision_override") is not None:
            continue
        h_pt = float(entry.get("height_pt", 842.0))
        for ln in entry.get("lines") or []:
            if not _is_in_chrome_band(ln, h_pt):
                all_heights.append(_line_height(ln))
    median_h = float(statistics.median(all_heights)) if all_heights else 12.0

    recurring_chrome = _detect_recurring_chrome_keys(entries, median_h)

    page_sections: list[str] = []

    for entry in entries:
        override = entry.get("vision_override")
        if isinstance(override, dict):
            key = "markdown_nfc" if output_format == "md" else "plain_text_nfc"
            ov_text = vn.normalize_nfc(str(override.get(key, ""))).strip()
            if ov_text:
                page_sections.append(ov_text)
            continue

        raw_lines = entry.get("lines") or []
        if not raw_lines:
            continue

        w_pt = float(entry.get("width_pt", 595.0))
        h_pt = float(entry.get("height_pt", 842.0))

        # Filter recurring running headers/footers and standalone page numbers
        filtered: list[dict[str, Any]] = []
        for ln in raw_lines:
            txt = vn.clean_ocr_line_text_vn(str(ln.get("text_nfc", "")))
            if not txt:
                continue
            in_chrome = _is_in_chrome_band(ln, h_pt)
            if in_chrome:
                if _is_standalone_page_number(txt):
                    continue
                if _line_height(ln) <= 1.12 * median_h and vn.chrome_key(txt) in recurring_chrome:
                    continue
            filtered.append({**ln, "text_nfc": txt})

        if not filtered:
            continue

        ordered = assign_columns_and_order(filtered, w_pt, h_pt)

        # Group sequentially by column_index (0 -> 1 -> 2)
        col_blocks: list[str] = []
        for col_idx in (0, 1, 2):
            col_lines = [ln for ln in ordered if int(ln.get("column_index", 0)) == col_idx]
            if col_lines:
                col_blocks.extend(_merge_column_lines(col_lines, median_h, output_format))

        if col_blocks:
            page_sections.append("\n\n".join(col_blocks))

    if not page_sections:
        return "\n"

    final_text = vn.normalize_nfc("\n\n".join(page_sections)).replace("\r\n", "\n").replace("\r", "\n").strip()
    if not final_text:
        return "\n"
    return final_text + "\n"
