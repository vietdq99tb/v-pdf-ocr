"""100% offline synthetic Vietnamese PDF fixture factory and isolated test env helpers.

Zero network calls, zero real user documents, zero writes outside tmp_path.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence

import pymupdf
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
SCHEMAS_PATH = REPO_ROOT / "references" / "schemas.json"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def find_vietnamese_ttf() -> str:
    """Resolve an available Unicode TrueType font covering Vietnamese U+1EA0-U+1EF9."""
    candidates: list[Path] = []
    env_font = os.environ.get("VPDF_FONT_PATH", "").strip()
    if env_font:
        candidates.append(Path(env_font))
    if sys.platform == "win32":
        win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        candidates.extend(
            [
                win_fonts / "arial.ttf",
                win_fonts / "tahoma.ttf",
                win_fonts / "times.ttf",
                win_fonts / "segoeui.ttf",
            ]
        )
    else:
        candidates.extend(
            [
                Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
                Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
                Path("/Library/Fonts/Arial.ttf"),
            ]
        )
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    raise RuntimeError("No Vietnamese Unicode TrueType font found on host for synthetic test fixtures.")


def _write_unicode_lines(
    page: pymupdf.Page,
    lines: Sequence[tuple[float, float, str, float]],
    *,
    font_path: str | None = None,
    render_mode: int = 0,
    color: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> None:
    """Render Unicode NFC Vietnamese lines onto a PyMuPDF page with clean ASCII spaces."""
    fpath = font_path or find_vietnamese_ttf()
    font = pymupdf.Font(fontfile=fpath)
    space_font = pymupdf.Font("helv")
    tw = pymupdf.TextWriter(page.rect)
    for x, y, text, fontsize in lines:
        words = text.split(" ")
        cur_x = x
        sp_w = space_font.text_length(" ", fontsize=fontsize)
        for idx, w in enumerate(words):
            if w:
                tw.append((cur_x, y), w, font=font, fontsize=fontsize)
                cur_x += font.text_length(w, fontsize=fontsize)
            if idx < len(words) - 1:
                tw.append((cur_x, y), " ", font=space_font, fontsize=fontsize)
                cur_x += sp_w
    tw.write_text(page, render_mode=render_mode, color=color)


def make_clean_unicode_pdf(
    path: Path,
    pages_text: Sequence[Sequence[str]] | None = None,
    *,
    page_size: tuple[float, float] = (595.0, 842.0),
) -> Path:
    """Create a born-digital Unicode NFC Vietnamese PDF."""
    if pages_text is None:
        pages_text = [
            [
                "CHƯƠNG 1: GIỚI THIỆU TỔNG QUAN",
                "Đây là văn bản tiếng Việt chuẩn Unicode NFC có dấu chồng: ắ, ặ, ể, ỗ, ự, đ, Đ.",
                "Hệ thống xử lý tài liệu PDF hoạt động hoàn toàn ngoại tuyến và an toàn.",
            ],
            [
                "CHƯƠNG 2: PHƯƠNG PHÁP NGHIÊN CỨU",
                "Phân tích dữ liệu song ngữ Việt – Anh với độ chính xác cao trên sách giáo trình.",
                "Các ký tự đặc biệt như Ắ, Ặ, Ể, Ỗ, Ự được giữ nguyên vẹn không lỗi mã hóa.",
            ],
        ]
    doc = pymupdf.open()
    for lines in pages_text:
        page = doc.new_page(width=page_size[0], height=page_size[1])
        placed: list[tuple[float, float, str, float]] = []
        y = 80.0
        for idx, text in enumerate(lines):
            fs = 15.0 if idx == 0 else 11.5
            placed.append((72.0, y, text, fs))
            y += fs * 1.8
        _write_unicode_lines(page, placed)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path), garbage=4, deflate=True)
    doc.close()
    return path


def make_legacy_vn_pdf(
    path: Path,
    *,
    encoding: str = "TCVN3",
    num_pages: int = 2,
) -> Path:
    """Create a synthetic PDF encoded in legacy TCVN3 (.VnTime) or VNI-Windows (VNI-Times)."""
    doc = pymupdf.open()
    if encoding == "TCVN3":
        # "Báo cáo tổng hợp đánh giá chất lượng giáo trình"
        # á=\xb8, ổ=\xe6, ợ=\xee, đ=\xae, ấ=\xca, ượ=\xad\xee (avoid \xad soft-hyphen -> use \xb8, \xe5, \xee, \xae, \xca, \xeb, \xaa)
        raw_lines = [
            "B\xb8o c\xb8o t\xe6ng h\xee\x70 c\xac s\xeb \xae\xb8nh gi\xb8",
            "N\xe9i dung gi\xb8o tr\xddnh k\xd2 ho\xb9ch ph\xb8t tri\xd3n b\xd2n v\xf7ng.",
            "C\xb8c nguy\xaan t\xbe\x63 b\xb6o to\xb5n d\xf7 li\xd6u ti\xd5ng Vi\xd6t.",
        ]
        base_font = "/.VnTime"
    elif encoding == "VNI-Windows":
        # VNI-Windows bytes:
        # "Baùo caùo ñaùnh giaù toång hôïp tieáng Vieät" -> Báo cáo đánh giá tổng hợp tiếng Việt
        raw_lines = [
            "Ba\xf9o ca\xf9o \xf1a\xf9nh gia\xf9 to\xe5ng h\xf4\xefp tie\xe1ng Vie\xe4t",
            "No\xe4i dung gia\xf9o tr\xecnh ke\xe1 hoa\xefch pha\xf9t trie\xe5n be\xe0n v\xf6\xf5ng.",
            "Ca\xf9c nguye\xe2n ta\xe9c ba\xfbo toa\xf8n d\xf6\xf5 lie\xe4u tie\xe1ng Vie\xe4t.",
        ]
        base_font = "/VNI-Times"
    else:
        raise ValueError(f"Unsupported legacy encoding: {encoding}")

    patched_xrefs: set[int] = set()
    for p_idx in range(num_pages):
        page = doc.new_page(width=595.0, height=842.0)
        y = 85.0
        for line in raw_lines:
            page.insert_text((72.0, y), f"{line} ({p_idx + 1})", fontname="helv", fontsize=12.0)
            y += 24.0
        for f_info in page.get_fonts(full=True):
            xref = f_info[0]
            if xref not in patched_xrefs:
                doc.xref_set_key(xref, "BaseFont", base_font)
                patched_xrefs.add(xref)

    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path), garbage=4, deflate=True)
    doc.close()
    return path


def _render_text_to_png_bytes(
    lines: Sequence[tuple[float, float, str, float]],
    *,
    width: float = 595.0,
    height: float = 842.0,
    dpi: int = 144,
    accent_box: tuple[float, float, float, float] | None = None,
    accent_color: tuple[float, float, float] = (0.85, 0.15, 0.15),
) -> bytes:
    """Render synthetic lines (and optional colored marker box) onto a temporary page and rasterize to PNG."""
    src = pymupdf.open()
    p = src.new_page(width=width, height=height)
    p.draw_rect(p.rect, color=None, fill=(1.0, 1.0, 1.0))
    if accent_box is not None:
        p.draw_rect(pymupdf.Rect(*accent_box), color=None, fill=accent_color)
    if lines:
        _write_unicode_lines(p, lines)
    pix = p.get_pixmap(dpi=dpi, alpha=False)
    png = pix.tobytes("png")
    src.close()
    return png


def make_scanned_pdf(
    path: Path,
    page_texts: Sequence[Sequence[str]],
    *,
    page_size: tuple[float, float] = (595.0, 842.0),
    dpi: int = 120,
    blank_pages: set[int] | None = None,
    rotated_pages: dict[int, int] | None = None,
) -> Path:
    """Create a pure raster-scanned PDF (zero text layer; optional blank and rotated pages)."""
    blank_pages = blank_pages or set()
    rotated_pages = rotated_pages or {}
    doc = pymupdf.open()
    for idx, lines in enumerate(page_texts, start=1):
        page = doc.new_page(width=page_size[0], height=page_size[1])
        if idx not in blank_pages:
            placed: list[tuple[float, float, str, float]] = []
            y = 85.0
            for l_idx, text in enumerate(lines):
                fs = 15.0 if l_idx == 0 else 11.5
                placed.append((72.0, y, text, fs))
                y += fs * 1.8
            png = _render_text_to_png_bytes(
                placed, width=page_size[0], height=page_size[1], dpi=dpi
            )
            page.insert_image(page.rect, stream=png)
        if idx in rotated_pages:
            page.set_rotation(rotated_pages[idx])
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path), garbage=4, deflate=True)
    doc.close()
    return path


def make_corrupt_ocr_pdf(
    path: Path,
    page_texts: Sequence[Sequence[str]] | None = None,
    *,
    accent_color: tuple[float, float, float] = (0.85, 0.15, 0.15),
) -> Path:
    """Create a scanned PDF carrying a broken/mojibake hidden prior OCR layer and a colored raster box."""
    if page_texts is None:
        page_texts = [
            [
                "CHƯƠNG 3: KIỂM ĐỊNH CHẤT LƯỢNG",
                "Văn bản scan có lớp OCR ẩn bị lỗi mã hóa trước đó cần được làm sạch.",
            ]
        ]
    doc = pymupdf.open()
    for lines in page_texts:
        page = doc.new_page(width=595.0, height=842.0)
        placed = [(72.0, 90.0 + i * 24.0, txt, 12.0) for i, txt in enumerate(lines)]
        # Put a distinct red stamp rectangle at (400, 60, 520, 140) so fill=False pixel preservation is testable
        png = _render_text_to_png_bytes(
            placed,
            width=595.0,
            height=842.0,
            dpi=120,
            accent_box=(400.0, 60.0, 520.0, 140.0),
            accent_color=accent_color,
        )
        page.insert_image(page.rect, stream=png)
        # Inject garbled hidden prior OCR text (mojibake + U+FFFD + broken OCR tokens)
        corrupt_lines = [
            (72.0, 90.0, "\ufffd\ufffd a'b1c d^e2f \ufffd\ufffd g`h3i j~k4l \ufffd\ufffd", 11.0),
            (72.0, 114.0, "m'n5o p^q6r \ufffd\ufffd s`t7u v~w8x \ufffd\ufffd y'z9a", 11.0),
        ]
        _write_unicode_lines(page, corrupt_lines, render_mode=3)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path), garbage=4, deflate=True)
    doc.close()
    return path


def make_hybrid_12_pdf(path: Path) -> Path:
    """Create a 12-page synthetic hybrid PDF:
    Pages 1-3: clean_unicode
    Pages 4-6: legacy_vn (2 TCVN3 + 1 VNI-Windows)
    Pages 7-9: scanned_image
    Pages 10-12: corrupt_prior_ocr (with colored raster box for pixel preservation check)
    """
    tmp_dir = path.parent / f"_{path.stem}_parts"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    p_clean = make_clean_unicode_pdf(
        tmp_dir / "clean.pdf",
        pages_text=[
            [f"CHƯƠNG 1.{i}: TRANG UNICODE SẠCH {i}", f"Nội dung số nguyên bản sắc nét trang {i} với dấu ắ ặ ể ỗ ự đ."]
            for i in range(1, 4)
        ],
    )
    p_tcvn3 = make_legacy_vn_pdf(tmp_dir / "tcvn3.pdf", encoding="TCVN3", num_pages=2)
    p_vni = make_legacy_vn_pdf(tmp_dir / "vni.pdf", encoding="VNI-Windows", num_pages=1)
    p_scan = make_scanned_pdf(
        tmp_dir / "scan.pdf",
        page_texts=[
            [f"MỤC {i}: TRANG SCAN THUẦN ẢNH", f"Nội dung scan trang {i} chứa tiếng Việt đầy đủ dấu thanh."]
            for i in range(7, 10)
        ],
    )
    p_corrupt = make_corrupt_ocr_pdf(
        tmp_dir / "corrupt.pdf",
        page_texts=[
            [f"PHẦN {i}: TRANG OCR ẨN LỖI", f"Văn bản scan trang {i} có lớp chữ lỗi cần bóc sạch không mất ảnh."]
            for i in range(10, 13)
        ],
    )

    out = pymupdf.open()
    for part in (p_clean, p_tcvn3, p_vni, p_scan, p_corrupt):
        src = pymupdf.open(str(part))
        out.insert_pdf(src)
        src.close()
    path.parent.mkdir(parents=True, exist_ok=True)
    out.save(str(path), garbage=4, deflate=True)
    out.close()

    # Clean temp builder parts
    for f in tmp_dir.iterdir():
        f.unlink()
    tmp_dir.rmdir()
    return path


def make_2up_spread_pdf(
    path: Path,
    *,
    num_spreads: int = 4,
    as_scanned: bool = False,
) -> Path:
    """Create a landscape 2-up spread PDF (842x595 pt) with running headers/footers and left/right columns."""
    doc = pymupdf.open()
    w, h = 842.0, 595.0
    for s in range(1, num_spreads + 1):
        left_page_no = 2 * s - 1
        right_page_no = 2 * s
        lines: list[tuple[float, float, str, float]] = [
            # Repeating running header across spreads (top 12% band)
            (70.0, 34.0, "GIÁO TRÌNH PHÂN TÍCH DỮ LIỆU VIỆT NAM", 9.5),
            (480.0, 34.0, "GIÁO TRÌNH PHÂN TÍCH DỮ LIỆU VIỆT NAM", 9.5),
            # Left page heading + wrapped paragraph
            (70.0, 110.0, f"CHƯƠNG {left_page_no}: NGUYÊN LÝ CƠ BẢN", 14.0),
            (70.0, 145.0, f"Đoạn văn bên trái số {left_page_no} bắt đầu bằng câu mở đầu dài và liên tục", 11.0),
            (70.0, 165.0, "tiếp nối xuống dòng thứ hai để kiểm tra tính năng nối dòng đoạn văn.", 11.0),
            (70.0, 200.0, "Nội dung trái kết thúc trọn vẹn trước khi chuyển sang trang phải.", 11.0),
            # Right page heading + wrapped paragraph
            (470.0, 110.0, f"MỤC {right_page_no}.1: ỨNG DỤNG THỰC TIỄN", 14.0),
            (470.0, 145.0, f"Đoạn văn bên phải số {right_page_no} trình bày ứng dụng thực tế và", 11.0),
            (470.0, 165.0, "giải thích chi tiết các bước triển khai theo đúng thứ tự đọc.", 11.0),
            (470.0, 200.0, "Dấu tiếng Việt ắ ặ ể ỗ ự đ phải được giữ chuẩn Unicode NFC.", 11.0),
            # Standalone printed page numbers in bottom 12% band
            (200.0, 565.0, str(left_page_no), 10.0),
            (630.0, 565.0, str(right_page_no), 10.0),
        ]
        page = doc.new_page(width=w, height=h)
        if as_scanned:
            png = _render_text_to_png_bytes(lines, width=w, height=h, dpi=120)
            page.insert_image(page.rect, stream=png)
        else:
            _write_unicode_lines(page, lines)

    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path), garbage=4, deflate=True)
    doc.close()
    return path


def make_signed_pdf(path: Path, *, layer: str = "all") -> Path:
    """Create a synthetic PDF containing 3-layer /Sig digital signature markers.

    layer: 'catalog_perms' | 'acroform' | 'widget' | 'byterange' | 'all'
    """
    make_clean_unicode_pdf(path, pages_text=[["Tài liệu đã ký số điện tử mẫu."]])
    doc = pymupdf.open(str(path))
    cat = doc.pdf_catalog()
    page0 = doc[0]

    sig_v_xref = doc.get_new_xref()
    doc.update_object(
        sig_v_xref,
        "<< /Type /Sig /Filter /Adobe.PPKLite /SubFilter /adbe.pkcs7.detached "
        "/ByteRange [0 100 200 300] /Contents <01020304> >>",
    )

    if layer in ("catalog_perms", "all"):
        perms_xref = doc.get_new_xref()
        doc.update_object(perms_xref, f"<< /DocMDP {sig_v_xref} 0 R >>")
        doc.xref_set_key(cat, "Perms", f"{perms_xref} 0 R")

    field_xref = None
    if layer in ("acroform", "widget", "all"):
        field_xref = doc.get_new_xref()
        doc.update_object(
            field_xref,
            f"<< /Type /Annot /Subtype /Widget /FT /Sig /T (Signature1) "
            f"/Rect [50 50 200 100] /V {sig_v_xref} 0 R /P {page0.xref} 0 R >>",
        )

    if layer in ("acroform", "all") and field_xref is not None:
        af_xref = doc.get_new_xref()
        doc.update_object(af_xref, f"<< /SigFlags 3 /Fields [{field_xref} 0 R] >>")
        doc.xref_set_key(cat, "AcroForm", f"{af_xref} 0 R")

    if layer in ("widget", "all") and field_xref is not None:
        doc.xref_set_key(page0.xref, "Annots", f"[{field_xref} 0 R]")

    if layer == "byterange":
        # Keep sig_v_xref referenced from catalog metadata so garbage collection preserves it
        doc.xref_set_key(cat, "VpdfSigRef", f"{sig_v_xref} 0 R")

    raw = doc.tobytes(garbage=0, deflate=True)
    doc.close()
    path.write_bytes(raw)
    return path


def make_encrypted_pdf(
    path: Path,
    *,
    user_pw: str = "",
    owner_pw: str = "owner-secret-123",
    allow_modify: bool = False,
) -> Path:
    """Create an AES-256 encrypted PDF with configurable user password and modify permission."""
    doc = pymupdf.open()
    page = doc.new_page(width=595.0, height=842.0)
    _write_unicode_lines(
        page,
        [
            (72.0, 90.0, "TÀI LIỆU ĐƯỢC BẢO VỆ MẬT KHẨU", 14.0),
            (72.0, 120.0, "Nội dung tiếng Việt bí mật không được ghi log mật khẩu.", 11.5),
        ],
    )
    perms = pymupdf.PDF_PERM_PRINT | pymupdf.PDF_PERM_COPY | pymupdf.PDF_PERM_ACCESSIBILITY
    if allow_modify:
        perms |= pymupdf.PDF_PERM_MODIFY | pymupdf.PDF_PERM_ANNOTATE
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(
        str(path),
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        user_pw=user_pw,
        owner_pw=owner_pw,
        permissions=perms,
    )
    doc.close()
    return path


def load_schemas() -> dict[str, Any]:
    return json.loads(SCHEMAS_PATH.read_text(encoding="utf-8"))


def validate_against_schema(instance: dict[str, Any], def_name: str) -> None:
    """Validate payload strictly against references/schemas.json#/$defs/<def_name>."""
    import jsonschema

    root_schema = load_schemas()
    sub_schema = {
        "$schema": root_schema["$schema"],
        "$defs": root_schema["$defs"],
        "$ref": f"#/$defs/{def_name}",
    }
    validator = jsonschema.Draft202012Validator(
        sub_schema, format_checker=jsonschema.FormatChecker()
    )
    validator.validate(instance)


@pytest.fixture
def isolated_vpdf_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Isolate VPDF_TEMP_DIR and VPDF_CACHE_DIR under tmp_path for every test using it."""
    temp_dir = tmp_path / "vpdf_temp"
    cache_dir = tmp_path / "vpdf_cache"
    temp_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("VPDF_TEMP_DIR", str(temp_dir))
    monkeypatch.setenv("VPDF_CACHE_DIR", str(cache_dir))
    return {"temp_dir": temp_dir, "cache_dir": cache_dir, "root": tmp_path}


@pytest.fixture
def bracketed_workspace(tmp_path: Path) -> Path:
    """Directory containing spaces, Vietnamese diacritics, and square brackets [Skill]."""
    d = tmp_path / "Thư mục [Skill] Tài liệu Tiếng Việt"
    d.mkdir(parents=True, exist_ok=True)
    return d
