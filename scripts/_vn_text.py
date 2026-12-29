"""Vietnamese Unicode NFC normalizer, legacy TCVN3/VNI-Windows transcoders,
per-page text health classifier, and running-chrome fingerprint helper.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

import pymupdf

# Standard TCVN3 (ABC / TCVN 5712:1993) single-byte mapping to Unicode NFC
_TCVN3_MAP: dict[str, str] = {
    "\xa1": "Ă",
    "\xa2": "Â",
    "\xa3": "Ê",
    "\xa4": "Ô",
    "\xa5": "Ơ",
    "\xa6": "Ư",
    "\xa7": "Đ",
    "\xa8": "ă",
    "\xa9": "â",
    "\xaa": "ê",
    "\xab": "ô",
    "\xac": "ơ",
    "\xad": "ư",
    "\xae": "đ",
    # a
    "\xb5": "à",
    "\xb6": "ả",
    "\xb7": "ã",
    "\xb8": "á",
    "\xb9": "ạ",
    # ă
    "\xbb": "ằ",
    "\xbc": "ẳ",
    "\xbd": "ẵ",
    "\xbe": "ắ",
    "\xc6": "ặ",
    # â
    "\xc7": "ầ",
    "\xc8": "ẩ",
    "\xc9": "ẫ",
    "\xca": "ấ",
    "\xcb": "ậ",
    # e
    "\xcc": "è",
    "\xce": "ẻ",
    "\xcf": "ẽ",
    "\xd0": "é",
    "\xd1": "ẹ",
    # ê
    "\xd2": "ề",
    "\xd3": "ể",
    "\xd4": "ễ",
    "\xd5": "ế",
    "\xd6": "ệ",
    # i
    "\xd7": "ì",
    "\xd8": "ỉ",
    "\xdc": "ĩ",
    "\xdd": "í",
    "\xde": "ị",
    # o
    "\xdf": "ò",
    "\xe1": "ỏ",
    "\xe2": "õ",
    "\xe3": "ó",
    "\xe4": "ọ",
    # ô
    "\xe5": "ồ",
    "\xe6": "ổ",
    "\xe7": "ỗ",
    "\xe8": "ố",
    "\xe9": "ộ",
    # ơ
    "\xea": "ờ",
    "\xeb": "ở",
    "\xec": "ỡ",
    "\xed": "ớ",
    "\xee": "ợ",
    # u
    "\xef": "ù",
    "\xf1": "ủ",
    "\xf2": "ũ",
    "\xf3": "ú",
    "\xf4": "ụ",
    # ư
    "\xf5": "ừ",
    "\xf6": "ử",
    "\xf7": "ữ",
    "\xf8": "ứ",
    "\xf9": "ự",
    # y
    "\xfa": "ỳ",
    "\xfb": "ỷ",
    "\xfc": "ỹ",
    "\xfd": "ý",
    "\xfe": "ỵ",
}

# VNI-Windows 2-character vowel + diacritic combinations
_VNI_TWO_CHAR: dict[str, str] = {}


def _register_vni_pair(base: str, marks: dict[str, str]) -> None:
    for suffix, out in marks.items():
        _VNI_TWO_CHAR[base + suffix] = out
        if base.isupper():
            _VNI_TWO_CHAR[base + suffix.lower()] = out.upper()
            _VNI_TWO_CHAR[base + suffix.upper()] = out.upper()


# Plain vowels: a, e, o, u, y + tones
_register_vni_pair("a", {"\xf9": "á", "\xf8": "à", "\xfb": "ả", "\xf5": "ã", "\xef": "ạ"})
_register_vni_pair("A", {"\xd9": "Á", "\xd8": "À", "\xdb": "Ả", "\xd5": "Ã", "\xcf": "Ạ"})
_register_vni_pair("e", {"\xf9": "é", "\xf8": "è", "\xfb": "ẻ", "\xf5": "ẽ", "\xef": "ẹ"})
_register_vni_pair("E", {"\xd9": "É", "\xd8": "È", "\xdb": "Ẻ", "\xd5": "Ẽ", "\xcf": "Ẹ"})
_register_vni_pair("o", {"\xf9": "ó", "\xf8": "ò", "\xfb": "ỏ", "\xf5": "õ", "\xef": "ọ"})
_register_vni_pair("O", {"\xd9": "Ó", "\xd8": "Ò", "\xdb": "Ỏ", "\xd5": "Õ", "\xcf": "Ọ"})
_register_vni_pair("u", {"\xf9": "ú", "\xf8": "ù", "\xfb": "ủ", "\xf5": "ũ", "\xef": "ụ"})
_register_vni_pair("U", {"\xd9": "Ú", "\xd8": "Ù", "\xdb": "Ủ", "\xd5": "Ũ", "\xcf": "Ụ"})
_register_vni_pair("y", {"\xf9": "ý", "\xf8": "ỳ", "\xfb": "ỷ", "\xf5": "ỹ", "\xef": "ỵ"})
_register_vni_pair("Y", {"\xd9": "Ý", "\xd8": "Ỳ", "\xdb": "Ỷ", "\xd5": "Ỹ", "\xcf": "Ỵ"})

# Circumflex vowels: â, ê, ô
_register_vni_pair("a", {"\xe2": "â", "\xe1": "ấ", "\xe0": "ầ", "\xe5": "ẩ", "\xe3": "ẫ", "\xe4": "ậ"})
_register_vni_pair("A", {"\xc2": "Â", "\xc1": "Ấ", "\xc0": "Ầ", "\xc5": "Ẩ", "\xc3": "Ẫ", "\xc4": "Ậ"})
_register_vni_pair("e", {"\xe2": "ê", "\xe1": "ế", "\xe0": "ề", "\xe5": "ể", "\xe3": "ễ", "\xe4": "ệ"})
_register_vni_pair("E", {"\xc2": "Ê", "\xc1": "Ế", "\xc0": "Ề", "\xc5": "Ể", "\xc3": "Ễ", "\xc4": "Ệ"})
_register_vni_pair("o", {"\xe2": "ô", "\xe1": "ố", "\xe0": "ồ", "\xe5": "ổ", "\xe3": "ỗ", "\xe4": "ộ"})
_register_vni_pair("O", {"\xc2": "Ô", "\xc1": "Ố", "\xc0": "Ồ", "\xc5": "Ổ", "\xc3": "Ỗ", "\xc4": "Ộ"})

# Breve vowel: ă
_register_vni_pair("a", {"\xea": "ă", "\xe9": "ắ", "\xe8": "ằ", "\xfa": "ẳ", "\xfc": "ẵ", "\xeb": "ặ"})
_register_vni_pair("A", {"\xca": "Ă", "\xc9": "Ắ", "\xc8": "Ằ", "\xda": "Ẳ", "\xdc": "Ẵ", "\xcb": "Ặ"})

# Horn vowels: ơ and ư + tones
_register_vni_pair("\xf4", {"\xf9": "ớ", "\xf8": "ờ", "\xfb": "ở", "\xf5": "ỡ", "\xef": "ợ"})
_register_vni_pair("\xd4", {"\xd9": "Ớ", "\xd8": "Ờ", "\xdb": "Ở", "\xd5": "Ỡ", "\xcf": "Ợ"})
_register_vni_pair("\xf6", {"\xf9": "ứ", "\xf8": "ừ", "\xfb": "ử", "\xf5": "ữ", "\xef": "ự"})
_register_vni_pair("\xd6", {"\xd9": "Ứ", "\xd8": "Ừ", "\xdb": "Ử", "\xd5": "Ữ", "\xcf": "Ự"})

# VNI-Windows single-character letters
_VNI_ONE_CHAR: dict[str, str] = {
    "\xf1": "đ",
    "\xd1": "Đ",
    "\xf4": "ơ",
    "\xd4": "Ơ",
    "\xf6": "ư",
    "\xd6": "Ư",
    "\xed": "í",
    "\xcd": "Í",
    "\xec": "ì",
    "\xcc": "Ì",
    "\xe6": "ỉ",
    "\xc6": "Ỉ",
    "\xf3": "ĩ",
    "\xd3": "Ĩ",
    "\xf2": "ị",
    "\xd2": "Ị",
    "\xee": "ỵ",
    "\xce": "Ỵ",
}

_FONT_SUBSET_PREFIX_RE = re.compile(r"^[A-Z]{6}\+")
_UNICODE_WS_RE = re.compile(r"[\u00a0\u1680\u2000-\u200b\u202f\u205f\u3000\ufeff]")
_BROKEN_OCR_TOKEN_RE = re.compile(
    r"(?:[A-Za-zÀ-ỹ]+['`^~][A-Za-zÀ-ỹ]+|[A-Za-z]{2,}\d[A-Za-z]{1,})"
)
_DIGIT_RUN_RE = re.compile(r"\d+")
_CHROME_PUNCT_RE = re.compile(r"[^\w\s#]+", re.UNICODE)
_MULTI_WS_RE = re.compile(r"\s+")

# Shared paragraph, structural heading & post-OCR cleanup patterns (v1.3.0)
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
_TERMINAL_PUNCT_RE = re.compile(r'[.!?…:"”»]\s*$')
_UPPER_COLON_LABEL_RE = re.compile(r"^[^\W\d_][^\n:]{0,40}:", re.UNICODE)
_UPPER_WORD_LEAD_RE = re.compile(r"^[^\W\d_][\w'-]*\s+\S", re.UNICODE)
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([,.;:\)\]])")
_SPACE_AFTER_OPEN_RE = re.compile(r"([\(\[])\s+")
_PUNCT_MISSING_SPACE_RE = re.compile(r"([,;:])([^\W\d_])", re.UNICODE)
_SENTENCE_LOWER_RE = re.compile(r"(?<!\.)\.\s+([^\W\d_])", re.UNICODE)
_NHUY_WORD_RE = re.compile(r"\bnhuy\b", re.IGNORECASE | re.UNICODE)
_CAPTION_ANH_SO_RE = re.compile(r"\(\s*[áảàãạaÁẢÀÃẠA]nh\s+s[ốôoỐÔO]\s+(\d+)\s*\)")
_VN_ABBREVS: frozenset[str] = frozenset(
    {
        "tr.",
        "tp.",
        "ts.",
        "ths.",
        "gs.",
        "pgs.",
        "bs.",
        "ds.",
        "ks.",
        "vd.",
        "v.v.",
        "đv.",
        "st.",
        "sp.",
        "spp.",
        "nov.",
        "comb.",
        "syn.",
        "var.",
        "subsp.",
        "cf.",
        "f.",
        "fig.",
        "no.",
        "vol.",
        "et.",
        "al.",
        "e.g.",
        "i.e.",
        "s.l.",
        "s.str.",
        "p.p.",
    }
)
_CMAP_LEAK_TABLE = str.maketrans(
    {
        "\ufd3e": "(",
        "\ufd3f": ")",
        "\u2010": "-",
        "\u2011": "-",
        "\u00ad": "-",
        "\u037e": ";",
        "\u00a0": " ",
    }
)


def _strip_subset_prefix(font_name: str) -> str:
    return _FONT_SUBSET_PREFIX_RE.sub("", (font_name or "").strip())


def detect_legacy_font(font_name: str | None) -> str | None:
    """Identify whether a PDF span font name belongs to TCVN3 or VNI-Windows."""
    if not font_name:
        return None
    base = _strip_subset_prefix(font_name)
    low = base.lower()
    if low.startswith(".vn"):
        return "TCVN3"
    if low.startswith("vni-") or low.startswith("vni_") or low.startswith("vni "):
        return "VNI-Windows"
    return None


def is_tcvn3_all_caps_font(font_name: str | None) -> bool:
    """Return True for all-caps TCVN3 fonts such as .VnTimeH, .VnArialH."""
    if not font_name:
        return False
    base = _strip_subset_prefix(font_name)
    return bool(re.match(r"^\.vn[a-z0-9_-]*h$", base, flags=re.IGNORECASE))


def normalize_nfc(text: str) -> str:
    """Normalize whitespace variants (eliminating U+00A0 NBSP), soft hyphens, and convert to Unicode NFC."""
    if not text:
        return ""
    cleaned = _UNICODE_WS_RE.sub(" ", text).replace("\u00ad", "-")
    return unicodedata.normalize("NFC", cleaned)


def is_nfc_clean(text: str) -> bool:
    """Return True if text is strictly Unicode NFC normalized."""
    return unicodedata.is_normalized("NFC", text)


def decode_tcvn3(text: str, *, all_caps: bool = False) -> str:
    """Decode a TCVN3 (ABC / TCVN 5712:1993) encoded string to Unicode NFC."""
    if not text:
        return ""
    decoded = "".join(_TCVN3_MAP.get(ch, ch) for ch in text)
    if all_caps:
        decoded = decoded.upper()
    return normalize_nfc(decoded)


def decode_vni(text: str) -> str:
    """Decode a VNI-Windows encoded string to Unicode NFC."""
    if not text:
        return ""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if i + 1 < n:
            pair = text[i : i + 2]
            mapped = _VNI_TWO_CHAR.get(pair)
            if mapped is not None:
                out.append(mapped)
                i += 2
                continue
        ch = text[i]
        out.append(_VNI_ONE_CHAR.get(ch, ch))
        i += 1
    return normalize_nfc("".join(out))


def decode_span_text(text: str, font_name: str | None) -> str:
    """Decode a single PDF span based on its font name, preserving Unicode NFC."""
    if not text:
        return ""
    encoding = detect_legacy_font(font_name)
    if encoding == "TCVN3":
        return decode_tcvn3(text, all_caps=is_tcvn3_all_caps_font(font_name))
    if encoding == "VNI-Windows":
        return decode_vni(text)
    return normalize_nfc(text)


def strip_vietnamese_diacritics(text: str) -> str:
    """Convert Vietnamese text to ASCII-folded lowercase for fuzzy matching."""
    if not text:
        return ""
    replaced = text.replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", replaced)
    stripped = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
    return stripped.lower()


def chrome_key(text: str) -> str:
    """Compute a diacritic-folded, digit-masked running header/footer fingerprint."""
    folded = strip_vietnamese_diacritics(normalize_nfc(text))
    masked = _DIGIT_RUN_RE.sub("#", folded)
    cleaned = _CHROME_PUNCT_RE.sub(" ", masked)
    return _MULTI_WS_RE.sub(" ", cleaned).strip()


_chrome_key = chrome_key


def _is_safe_script_char(ch: str) -> bool:
    cp = ord(ch)
    return (
        (0x0020 <= cp <= 0x024F)
        or (0x02B0 <= cp <= 0x036F)
        or (0x1E00 <= cp <= 0x1EFF)
        or (0x2000 <= cp <= 0x20CF)
        or (0x2100 <= cp <= 0x23FF)
        or (0x2460 <= cp <= 0x26FF)
        or (0x2C60 <= cp <= 0x2C7F)
        or (0x3000 <= cp <= 0x303F)
        or (0x4E00 <= cp <= 0x9FFF)
        or (0xA720 <= cp <= 0xA7FF)
        or (0xFB00 <= cp <= 0xFB06)
        or (0xFF00 <= cp <= 0xFFEF)
    )


def score_exotic_script(text: str) -> float:
    """Compute proportion [0.0, 1.0] of non-whitespace chars outside safe Latin/VN/CJK/symbol blocks."""
    if not text:
        return 0.0
    non_ws = [ch for ch in text if not ch.isspace()]
    if not non_ws:
        return 0.0
    exotic = sum(1 for ch in non_ws if not _is_safe_script_char(ch))
    return round(exotic / len(non_ws), 4)


def score_mojibake(text: str) -> float:
    """Score proportion [0.0, 1.0] of mojibake, PUA, U+FFFD replacement, or broken OCR tokens."""
    if not text:
        return 0.0
    non_ws = [ch for ch in text if not ch.isspace()]
    if not non_ws:
        return 0.0

    bad_chars = 0
    for ch in non_ws:
        cp = ord(ch)
        if ch == "\ufffd" or (0xE000 <= cp <= 0xF8FF) or cp < 0x20 or (0x7F <= cp <= 0x9F):
            bad_chars += 1

    char_ratio = bad_chars / len(non_ws)

    tokens = re.findall(r"\S+", text)
    broken_tokens = 0
    for tok in tokens:
        if "\ufffd" in tok or any(0xE000 <= ord(c) <= 0xF8FF for c in tok):
            broken_tokens += 1
        elif _BROKEN_OCR_TOKEN_RE.search(tok):
            if not re.match(r"^(?:v\d+|3d|2d|h2o|co2|b2b|b2c|p\d+)$", tok, re.IGNORECASE):
                broken_tokens += 1

    token_ratio = (broken_tokens / len(tokens)) if tokens else 0.0
    return round(min(1.0, max(char_ratio, token_ratio * 0.85)), 4)


def _page_dominant_image_info(page: pymupdf.Page) -> tuple[float, pymupdf.Rect | None]:
    """Return (largest_single_image_coverage, dominant_clipped_rect_or_none)."""
    page_rect = pymupdf.Rect(page.rect)
    page_area = abs(page_rect.width * page_rect.height)
    if page_area <= 0:
        return 0.0, None
    max_cov = 0.0
    dom_rect: pymupdf.Rect | None = None
    try:
        img_infos = page.get_image_info(xrefs=False)
    except Exception:
        return 0.0, None
    for info in img_infos:
        bbox = info.get("bbox")
        if not bbox:
            continue
        raw_rect = pymupdf.Rect(bbox)
        clipped = raw_rect & page_rect
        if clipped.is_empty:
            continue
        cov = abs(clipped.width * clipped.height) / page_area
        if cov > max_cov:
            max_cov = cov
            dom_rect = clipped
    return min(1.0, max_cov), dom_rect


def page_full_image_coverage(page: pymupdf.Page) -> float:
    """Compute largest single-image area ratio relative to page area."""
    cov, _dom = _page_dominant_image_info(page)
    return cov


def _compute_invisible_text_stats(page: pymupdf.Page) -> tuple[int, int, float]:
    """Inspect page.get_texttrace() to count invisible (type == 3 or opacity <= 0.01) vs total non-ws chars."""
    inv_chars = 0
    total_chars = 0
    try:
        traces = page.get_texttrace() or []
    except Exception:
        return 0, 0, 0.0

    for t in traces:
        if not isinstance(t, dict):
            continue
        raw_type = t.get("type", 0)
        raw_opacity = t.get("opacity", 1.0)
        try:
            t_type = 0 if raw_type is None else int(raw_type)
        except (TypeError, ValueError):
            t_type = 0
        try:
            t_opacity = 1.0 if raw_opacity is None else float(raw_opacity)
        except (TypeError, ValueError):
            t_opacity = 1.0
        is_inv = (t_type == 3) or (t_opacity <= 0.01)

        for ch_entry in t.get("chars", ()) or ():
            if not ch_entry:
                continue
            try:
                cp = int(ch_entry[0])
            except (TypeError, ValueError, IndexError):
                continue
            if 0 < cp <= 0x10FFFF and not chr(cp).isspace():
                total_chars += 1
                if is_inv:
                    inv_chars += 1

    ratio = round(inv_chars / total_chars, 4) if total_chars > 0 else 0.0
    return inv_chars, total_chars, ratio


def is_page_invisible_prior_ocr(
    page: pymupdf.Page,
    *,
    min_coverage: float = 0.85,
) -> bool:
    """Return True iff page has full-image coverage >= min_coverage, >= 6 traced non-ws chars,
    and >= 90% invisible text characters (render_mode=3 or opacity <= 0.01).
    """
    if page_full_image_coverage(page) < min_coverage:
        return False
    _inv, total_chars, ratio = _compute_invisible_text_stats(page)
    return bool(total_chars >= 6 and ratio >= 0.90)


def _page_missing_tounicode_identity_count(page: pymupdf.Page) -> int:
    doc = page.parent
    if doc is None:
        return 0
    missing = 0
    checked: set[int] = set()
    try:
        fonts = page.get_fonts(full=True) or []
    except Exception:
        return 0
    for f_info in fonts:
        if not f_info:
            continue
        xref = int(f_info[0]) if len(f_info) > 0 else 0
        if xref <= 0 or xref in checked:
            continue
        checked.add(xref)
        enc = str(f_info[5] or "").lstrip("/") if len(f_info) > 5 else ""
        if enc not in ("Identity-H", "Identity-V"):
            continue
        try:
            tk, _ = doc.xref_get_key(xref, "ToUnicode")
            if tk == "null":
                missing += 1
        except Exception:
            continue
    return missing


def _page_has_visible_ink(page: pymupdf.Page) -> bool:
    """Render a tiny low-res grayscale thumbnail to distinguish blank white pages from content."""
    try:
        pix = page.get_pixmap(dpi=24, colorspace=pymupdf.csGRAY, alpha=False)
        samples = pix.samples
        if not samples:
            return False
        dark_pixels = sum(1 for b in samples if b < 245)
        return (dark_pixels / len(samples)) >= 0.0015
    except Exception:
        return False


def extract_page_lines_decoded(page: pymupdf.Page) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Extract per-line Unicode NFC text and bounding boxes, decoding TCVN3/VNI-Windows per span."""
    legacy_counts: dict[str, int] = {}
    lines: list[dict[str, Any]] = []
    text_dict = page.get_text("dict", clip=pymupdf.INFINITE_RECT())
    for block in text_dict.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            parts: list[str] = []
            for span in line.get("spans", []):
                font = span.get("font", "")
                enc = detect_legacy_font(font)
                raw = span.get("text", "")
                if enc and raw.strip():
                    legacy_counts[enc] = legacy_counts.get(enc, 0) + len(raw.strip())
                if raw:
                    parts.append(decode_span_text(raw, font))
            text_nfc = normalize_nfc("".join(parts)).strip()
            if not text_nfc:
                continue
            bbox = line.get("bbox")
            if not bbox or len(bbox) != 4:
                continue
            x0, y0, x1, y1 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
            if x1 <= x0:
                x1 = x0 + 1.0
            if y1 <= y0:
                y1 = y0 + 1.0
            lines.append(
                {
                    "bbox_pt": [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)],
                    "quad_pt": None,
                    "angle_deg": 0.0,
                    "text_nfc": text_nfc,
                    "confidence": 1.0,
                    "column_index": 0,
                }
            )
    return lines, legacy_counts


def _compute_page_geometry_metrics(
    page_rect: pymupdf.Rect,
    dom_img_rect: pymupdf.Rect | None,
    img_cov: float,
    lines: list[dict[str, Any]],
) -> tuple[int, float, bool]:
    """Compute (out_of_bounds_lines, max_overflow_pt, geometry_anomaly) for prior-OCR pages."""
    if not lines:
        return 0, 0.0, False

    ref_rects: list[pymupdf.Rect] = [pymupdf.Rect(page_rect)]
    if img_cov >= 0.85 and dom_img_rect is not None and not dom_img_rect.is_empty:
        ref_rects.append(dom_img_rect)

    out_of_bounds_lines = 0
    max_overflow_pt = 0.0
    for ln in lines:
        bbox = ln.get("bbox_pt")
        if not bbox or len(bbox) != 4:
            continue
        bx0, by0, bx1, by1 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
        line_ov = 0.0
        for r in ref_rects:
            ov = max(0.0, r.x0 - bx0, r.y0 - by0, bx1 - r.x1, by1 - r.y1)
            if ov > line_ov:
                line_ov = ov
        if line_ov > max_overflow_pt:
            max_overflow_pt = line_ov
        if line_ov > 6.0:
            out_of_bounds_lines += 1

    oob_ratio = out_of_bounds_lines / max(1, len(lines))
    geometry_anomaly = bool(
        img_cov >= 0.85 and (max_overflow_pt > 12.0 or oob_ratio >= 0.10)
    )
    return out_of_bounds_lines, round(max_overflow_pt, 2), geometry_anomaly


def classify_page_text_health_with_lines(
    page: pymupdf.Page,
) -> tuple[str, str | None, dict[str, Any], list[dict[str, Any]]]:
    """Single-pass page classifier returning (mode, legacy_enc, metrics, decoded_lines)."""
    lines, legacy_counts = extract_page_lines_decoded(page)
    combined = "\n".join(line["text_nfc"] for line in lines)
    non_ws_chars = len(re.sub(r"\s+", "", combined))
    mojibake = score_mojibake(combined)
    exotic = score_exotic_script(combined)
    img_cov, dom_img_rect = _page_dominant_image_info(page)
    try:
        img_count = len(page.get_images(full=False))
    except Exception:
        img_count = 0
    missing_tounicode = _page_missing_tounicode_identity_count(page)
    oob_lines, max_overflow_pt, geometry_anomaly = _compute_page_geometry_metrics(
        page.rect, dom_img_rect, img_cov, lines
    )
    if img_cov >= 0.85 and non_ws_chars >= 6:
        _inv_chars, traced_total, invisible_text_ratio = _compute_invisible_text_stats(page)
        is_invisible_text_layer = bool(traced_total > 0 and invisible_text_ratio >= 0.90)
    else:
        invisible_text_ratio = 0.0
        is_invisible_text_layer = False

    metrics: dict[str, Any] = {
        "char_count": non_ws_chars,
        "line_count": len(lines),
        "mojibake_ratio": mojibake,
        "exotic_script_ratio": exotic,
        "full_image_coverage": round(img_cov, 4),
        "image_count": img_count,
        "missing_tounicode_fonts": missing_tounicode,
        "out_of_bounds_lines": oob_lines,
        "max_overflow_pt": max_overflow_pt,
        "geometry_anomaly": geometry_anomaly,
        "invisible_text_ratio": invisible_text_ratio,
        "is_invisible_text_layer": is_invisible_text_layer,
    }

    if legacy_counts and non_ws_chars >= 5:
        dominant_enc = max(legacy_counts.items(), key=lambda kv: kv[1])[0]
        return "legacy_vn", dominant_enc, metrics, lines

    if non_ws_chars >= 6 and (
        mojibake >= 0.25
        or (img_cov >= 0.65 and mojibake >= 0.12)
        or (missing_tounicode > 0 and exotic > 0.15)
        or geometry_anomaly
    ):
        return "corrupt_prior_ocr", None, metrics, lines

    if non_ws_chars >= 10 or (non_ws_chars >= 3 and img_cov < 0.5):
        return "clean_unicode", None, metrics, lines

    # Low/no text: distinguish blank vs scanned image
    if img_count > 0 or img_cov >= 0.05:
        if _page_has_visible_ink(page):
            return "scanned_image", None, metrics, lines
        return "blank", None, metrics, lines

    try:
        has_drawings = len(page.get_drawings()) > 0
    except Exception:
        has_drawings = False

    if has_drawings and _page_has_visible_ink(page):
        return "scanned_image", None, metrics, lines

    return "blank", None, metrics, lines


def classify_page_text_health(page: pymupdf.Page) -> tuple[str, str | None, dict[str, Any]]:
    """Classify a single PDF page into one of 5 deterministic routing states:
    clean_unicode | legacy_vn | scanned_image | corrupt_prior_ocr | blank.
    """
    mode, legacy_enc, metrics, _lines = classify_page_text_health_with_lines(page)
    return mode, legacy_enc, metrics


def _line_mid_y(line: dict[str, Any]) -> float:
    b = line["bbox_pt"]
    return (float(b[1]) + float(b[3])) * 0.5


def _line_mid_x(line: dict[str, Any]) -> float:
    b = line["bbox_pt"]
    return (float(b[0]) + float(b[2])) * 0.5


def _is_in_chrome_band(line: dict[str, Any], height_pt: float) -> bool:
    if height_pt <= 0:
        return False
    my = _line_mid_y(line)
    return (my <= 0.12 * height_pt) or (my >= 0.88 * height_pt)


def assign_columns_and_order(
    lines: list[dict[str, Any]],
    width_pt: float,
    height_pt: float,
) -> list[dict[str, Any]]:
    """Detect 2-up / two-column vertical gutter via X-projection valley and order 0 -> 1 -> 2.

    Scans candidate gutter splits across [0.38 * width_pt, 0.62 * width_pt] over body lines
    outside the top/bottom 12% chrome band, falling back to all lines when len(body) < 4
    and len(working) >= 4.
    """
    if not lines:
        return []

    working = [dict(ln) for ln in lines]
    body = [ln for ln in working if not _is_in_chrome_band(ln, height_pt)]
    if len(body) < 4 and len(working) >= 4:
        body = working
    if len(body) < 4 or width_pt <= 0:
        for ln in working:
            ln["column_index"] = 0
        working.sort(key=lambda ln: (float(ln["bbox_pt"][1]), float(ln["bbox_pt"][0])))
        return working

    best_split: float | None = None
    best_cross = len(body) + 1
    best_balance = 1.0
    steps = 25
    x_lo = 0.38 * width_pt
    x_hi = 0.62 * width_pt
    for step in range(steps):
        cand_x = x_lo + (x_hi - x_lo) * (step / max(1, steps - 1))
        crossing = 0
        left_cnt = 0
        right_cnt = 0
        for ln in body:
            bx0, _, bx1, _ = ln["bbox_pt"]
            if bx0 < cand_x - 2.0 and bx1 > cand_x + 2.0:
                crossing += 1
            elif bx1 <= cand_x + 4.0:
                left_cnt += 1
            else:
                right_cnt += 1
        cross_ratio = crossing / len(body)
        left_ratio = left_cnt / len(body)
        right_ratio = right_cnt / len(body)
        if cross_ratio < 0.03 and left_ratio >= 0.25 and right_ratio >= 0.25:
            balance = abs(cand_x / width_pt - 0.5)
            if crossing < best_cross or (crossing == best_cross and balance < best_balance):
                best_cross = crossing
                best_balance = balance
                best_split = cand_x

    if best_split is None:
        for ln in working:
            ln["column_index"] = 0
        working.sort(key=lambda ln: (float(ln["bbox_pt"][1]), float(ln["bbox_pt"][0])))
        return working

    for ln in working:
        bx0, _, bx1, _ = ln["bbox_pt"]
        if bx0 < best_split - 2.0 and bx1 > best_split + 2.0:
            ln["column_index"] = 0
        elif _line_mid_x(ln) < best_split:
            ln["column_index"] = 1
        else:
            ln["column_index"] = 2

    working.sort(key=lambda ln: (int(ln["column_index"]), float(ln["bbox_pt"][1]), float(ln["bbox_pt"][0])))
    return working


def heading_level(text: str, height: float, median_h: float) -> int:
    """Classify Vietnamese/English structural heading level (0 = body, 1 = H1, 2 = H2, 3 = H3)."""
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


def _starts_with_upper_lead_in(text: str) -> bool:
    s = text.lstrip('"\u201c\u00ab').strip()
    if not s or not s[0].isupper():
        return False
    if _UPPER_COLON_LABEL_RE.match(s):
        return True
    if _UPPER_WORD_LEAD_RE.match(s):
        return True
    return False


def should_break_paragraph(
    prev_line: dict[str, Any] | None,
    cur_line: dict[str, Any],
    col_min_left: float,
    col_width: float,
    median_h: float,
    *,
    prev_txt: str = "",
    cur_txt: str = "",
    is_heading: bool = False,
    is_list_item: bool = False,
) -> bool:
    """Return True if a new paragraph block should start at cur_line.

    Breaks on column switch, heading, list item, vertical gap > max(12.0, 1.55 * median_h),
    short terminal line (prev_fill < 0.88), or first-line horizontal indentation
    (cur_x0 - col_min_left >= max(6.0, 0.85 * median_h) paired with terminal punctuation on
    prev_line or an uppercase lead-in / colon label like 'Sinh thái:').
    """
    if prev_line is None or is_heading or is_list_item:
        return True
    if int(prev_line.get("column_index", 0)) != int(cur_line.get("column_index", 0)):
        return True

    prev_b = prev_line["bbox_pt"]
    cur_b = cur_line["bbox_pt"]
    med_h = max(1.0, float(median_h))
    gap_y = float(cur_b[1]) - float(prev_b[3])
    if gap_y > max(12.0, 1.55 * med_h):
        return True

    p_txt = (prev_txt if prev_txt else str(prev_line.get("text_nfc", ""))).strip()
    c_txt = (cur_txt if cur_txt else str(cur_line.get("text_nfc", ""))).strip()
    has_terminal = bool(_TERMINAL_PUNCT_RE.search(p_txt))

    safe_col_w = max(1.0, float(col_width))
    prev_fill = (float(prev_b[2]) - float(col_min_left)) / safe_col_w
    if has_terminal and prev_fill < 0.88:
        return True

    indent = float(cur_b[0]) - float(col_min_left)
    if indent >= max(6.0, 0.85 * med_h) and (has_terminal or _starts_with_upper_lead_in(c_txt)):
        return True

    return False


def _replace_nhuy_case_preserving(match: re.Match[str]) -> str:
    word = match.group(0)
    if word.isupper():
        return "NHỤY"
    if word[0].isupper():
        return "Nhụy"
    return "nhụy"


def clean_ocr_line_text_vn(text: str) -> str:
    """Conservative, 100% offline deterministic Vietnamese post-OCR line normalizer (Unicode NFC).

    1. Recovers CMap leak characters (\\ufd3e/(, \\ufd3f/), \\u2010/\\u2011/\\xad/-, \\u037e/;, \\u00a0/' ').
    2. Normalizes spaces and punctuation spacing without breaking decimals (4,5), ratios (1:2),
       or measurement ranges (5-7mm).
    3. Capitalizes unambiguous sentence-initial lowercase letters after '. ' while skipping
       abbreviations (tr., tp., ts., ths., gs., pgs., bs., ds., ks., vd., v.v., đv., st., sp.,
       var., subsp., cf., f., single-letter initials, and numeric tokens).
    4. Applies strict whole-word case-preserving whitelist repairs ('nhuy' -> 'nhụy' and
       '(ánh số <N>)' -> '(Ảnh số <N>)') without mutating Latin, ethnic, or traditional terms.
    """
    if not text:
        return ""

    s = normalize_nfc(text.translate(_CMAP_LEAK_TABLE))
    s = re.sub(r"[ \t]{2,}", " ", s).strip()
    if not s:
        return ""

    # Normalize punctuation spacing cleanly while preserving decimals (4,5), ratios (1:2), ranges (5-7mm)
    s = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", s)
    s = _SPACE_AFTER_OPEN_RE.sub(r"\1", s)
    s = _PUNCT_MISSING_SPACE_RE.sub(r"\1 \2", s)
    s = re.sub(r"[ \t]{2,}", " ", s).strip()

    # Capitalize unambiguous lowercase letter after sentence-ending '. '
    if ". " in s:
        out_parts: list[str] = []
        last_idx = 0
        for m in _SENTENCE_LOWER_RE.finditer(s):
            ch = m.group(1)
            if not ch.islower():
                continue
            pre = s[: m.start()]
            tok = pre.rsplit(None, 1)[-1] if pre.strip() else ""
            tok_clean = tok.lstrip('([{"\u201c\u00ab')
            skip = (
                not tok_clean
                or (tok_clean.lower() + ".") in _VN_ABBREVS
                or (len(tok_clean) == 1 and tok_clean.isalpha())
                or ("." in tok_clean)
                or tok_clean.isdigit()
            )
            if not skip:
                out_parts.append(s[last_idx : m.start()])
                out_parts.append(". " + ch.upper())
                last_idx = m.end()
        if last_idx > 0:
            out_parts.append(s[last_idx:])
            s = "".join(out_parts)

    # Strict case-preserving whole-word impossible-syllable & figure-caption repairs
    s = _NHUY_WORD_RE.sub(_replace_nhuy_case_preserving, s)
    s = _CAPTION_ANH_SO_RE.sub(r"(Ảnh số \1)", s)

    return unicodedata.normalize("NFC", s)
