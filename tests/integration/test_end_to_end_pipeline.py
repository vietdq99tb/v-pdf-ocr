"""End-to-end offline integration tests for V-PDF OCR pipeline (T012, extended in T018, T022, T026, T032)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unicodedata
from pathlib import Path

import pymupdf
import pytest

import _cache_store as cs
import ocr_engine_worker as worker
from conftest import (
    REPO_ROOT,
    make_scanned_pdf,
    validate_against_schema,
)


def _run_vpdf_cli(
    args: list[str],
    env_extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.setdefault("VPDF_OCR_MOCK_BACKEND", "1")
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "vpdf_ocr.py"), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )


def test_us1_one_shot_short_scanned_pdf_and_bookmark_handshake(
    bracketed_workspace: Path,
    isolated_vpdf_env: dict[str, Path],
) -> None:
    """Short scanned Vietnamese PDF (<= 30 pages) completes in 1 shot, passes receipt, cleans %TEMP%,
    writes zero clutter into PDF dir, and is directly readable by v-pdf-bookmark text health audit.
    """
    src_pdf = make_scanned_pdf(
        bracketed_workspace / "Tài liệu [Mẫu] Ngắn.pdf",
        page_texts=[
            [
                f"CHƯƠNG {i}: NỘI DUNG TIẾNG VIỆT",
                f"Đoạn văn trang {i} với dấu ắ ặ ể ỗ ự đ.",
                "Tài liệu giữ nguyên ảnh gốc và cho phép tìm kiếm toàn văn chính xác.",
            ]
            for i in range(1, 7)
        ],
        dpi=72,
    )
    before_sha = cs.sha256_file(src_pdf)
    before_files = {p.name for p in bracketed_workspace.iterdir()}

    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }
    res = _run_vpdf_cli(["run", "--pdf", str(src_pdf), "--format", "pdf"], env_extra=env)
    assert res.returncode == 0, f"stderr={res.stderr}\nstdout={res.stdout}"

    receipt = json.loads(res.stdout)
    validate_against_schema(receipt, "VerificationReceipt")
    assert receipt["status"] == "PASS"
    assert receipt["exit_code"] == 0
    assert receipt["source_untouched"] is True
    assert receipt["page_count_before"] == 6
    assert receipt["page_count_after"] == 6
    assert receipt["nfc_clean"] is True
    assert receipt["searchable_text_valid"] is True
    assert receipt["zero_silent_drops"] is True
    assert receipt["temp_cleaned"] is True
    assert receipt["newly_ocred_pages"] == 6
    assert receipt["cached_pages_reused"] == 0

    out_pdf = bracketed_workspace / "Tài liệu [Mẫu] Ngắn_ocr.pdf"
    assert out_pdf.is_file()
    assert cs.sha256_file(src_pdf) == before_sha

    # Zero temporary files left in the user's PDF folder
    after_files = {p.name for p in bracketed_workspace.iterdir()}
    assert after_files == before_files | {out_pdf.name}

    # Verify searchable Unicode NFC text and zero \xa0 on every page
    with pymupdf.open(str(out_pdf)) as doc:
        assert doc.page_count == 6
        for idx in range(6):
            txt = doc[idx].get_text("text")
            assert txt.strip()
            assert "\u00a0" not in txt
            assert unicodedata.is_normalized("NFC", txt)

    # Downstream v-pdf-bookmark handshake if installed on workstation
    bookmark_cli = Path.home() / ".gemini" / "config" / "skills" / "v-pdf-bookmark" / "scripts" / "vpdf_bookmark.py"
    if bookmark_cli.is_file():
        bm_probe_out = isolated_vpdf_env["temp_dir"] / "bm_probe.json"
        bm_probe = subprocess.run(
            [sys.executable, str(bookmark_cli), "probe", "--pdf", str(out_pdf), "--out", str(bm_probe_out)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            check=False,
        )
        assert bm_probe.returncode == 0, bm_probe.stderr
        bm_data = json.loads(bm_probe_out.read_text(encoding="utf-8"))
        cls = bm_data["text_health"]["classification"]
        assert cls not in ("scanned_image_only", "hybrid_fake_ocr")


def test_us1_long_book_heavy_gate_chunking_and_zero_reocr_resume(
    tmp_path: Path,
    isolated_vpdf_env: dict[str, Path],
) -> None:
    """36-page scanned textbook triggers Exit 7 without --confirm-heavy, runs in chunks with stderr
    progress events, and resumes from persistent cache with 0 re-scanned pages after partial completion.
    """
    book_pdf = make_scanned_pdf(
        tmp_path / "giaotrinh_36p.pdf",
        page_texts=[[f"CHƯƠNG {i}: BÀI HỌC SỐ {i}", f"Văn bản tiếng Việt trang {i}."] for i in range(1, 37)],
        dpi=72,
    )
    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }

    # 1. Without --confirm-heavy -> MUST exit 7
    blocked = _run_vpdf_cli(["run", "--pdf", str(book_pdf), "--format", "pdf"], env_extra=env)
    assert blocked.returncode == 7
    err_env = json.loads(blocked.stdout)
    validate_against_schema(err_env, "CliErrorEnvelope")
    assert err_env["error_code"] == "HEAVY_OR_SETUP_CONSENT_REQUIRED"

    # 2. Simulate partial run completing pages 1-20 first (like an interrupted run)
    part1 = _run_vpdf_cli(
        [
            "run",
            "--pdf",
            str(book_pdf),
            "--pages",
            "1-20",
            "--format",
            "pdf",
            "--chunk-size",
            "10",
            "--out-pdf",
            str(tmp_path / "partial_20.pdf"),
        ],
        env_extra=env,
    )
    assert part1.returncode == 0, part1.stderr
    r1 = json.loads(part1.stdout)
    assert r1["newly_ocred_pages"] == 20
    assert r1["cached_pages_reused"] == 0

    # 3. Resume full 1-36 run: only 16 uncached OCR pages remain -> reuses all 20 cached pages!
    part2 = _run_vpdf_cli(
        [
            "run",
            "--pdf",
            str(book_pdf),
            "--format",
            "pdf",
            "--chunk-size",
            "8",
            "--confirm-heavy",
        ],
        env_extra=env,
    )
    assert part2.returncode == 0, part2.stderr
    r2 = json.loads(part2.stdout)
    validate_against_schema(r2, "VerificationReceipt")
    assert r2["status"] == "PASS"
    assert r2["cached_pages_reused"] == 20
    assert r2["newly_ocred_pages"] == 16
    assert r2["page_count_after"] == 36

    # Check chunk_progress JSON events emitted on stderr
    progress_events = [
        json.loads(line)
        for line in part2.stderr.splitlines()
        if line.strip().startswith("{")
    ]
    assert any(ev.get("event") == "chunk_progress" for ev in progress_events)


def test_us1_worker_cuda_oom_batch_halving_and_cpu_fallback() -> None:
    """Verify FR-022 dynamic OOM batch-halving (24 -> 12 -> 6 -> 1 -> CPU) drops zero items."""
    items = [f"line_{i}" for i in range(30)]
    seen_calls: list[tuple[int, str]] = []

    def flaky_batch_fn(batch: list[str], device: str) -> list[str]:
        seen_calls.append((len(batch), device))
        if device == "cuda":
            raise RuntimeError("CUDA out of memory. Tried to allocate 512.00 MiB")
        return [f"OK:{x}" for x in batch]

    results, final_device = worker.run_with_oom_backoff(
        items,
        flaky_batch_fn,
        initial_batch_size=24,
        initial_device="cuda",
    )
    assert final_device == "cpu"
    assert results == [f"OK:line_{i}" for i in range(30)]
    cuda_batch_sizes = [bs for bs, dev in seen_calls if dev == "cuda"]
    assert cuda_batch_sizes[:4] == [24, 12, 6, 3] or 24 in cuda_batch_sizes and 1 in cuda_batch_sizes


def test_us2_cached_cross_format_export_and_cache_incomplete_exit_2(
    tmp_path: Path,
    isolated_vpdf_env: dict[str, Path],
) -> None:
    """Verify SC-003: export --format md/txt reuses per-page cache with newly_ocred_pages == 0,
    2-up spreads preserve Left->Right order & strip running chrome, and uncached export exits 2.
    """
    from conftest import make_2up_spread_pdf

    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }

    spread_pdf = make_2up_spread_pdf(tmp_path / "sach_2up.pdf", num_spreads=4, as_scanned=True)

    # 1. Calling export BEFORE caching scanned pages MUST fail with Exit 2 (CACHE_INCOMPLETE)
    no_cache = _run_vpdf_cli(["export", "--pdf", str(spread_pdf), "--format", "md"], env_extra=env)
    assert no_cache.returncode == 2
    err_data = json.loads(no_cache.stdout)
    validate_against_schema(err_data, "CliErrorEnvelope")
    assert err_data["error_code"] == "CACHE_INCOMPLETE"
    assert err_data["details"]["missing_pages"] == [1, 2, 3, 4]

    # 2. Run OCR once to produce Searchable PDF
    run_pdf = _run_vpdf_cli(["run", "--pdf", str(spread_pdf), "--format", "pdf"], env_extra=env)
    assert run_pdf.returncode == 0, run_pdf.stderr
    r_pdf = json.loads(run_pdf.stdout)
    assert r_pdf["newly_ocred_pages"] == 4
    assert r_pdf["page_count_after"] == 4  # Unsplit 2-up frames preserved by default

    # 3. Export Markdown strictly from cache -> newly_ocred_pages == 0!
    exp_md = _run_vpdf_cli(["export", "--pdf", str(spread_pdf), "--format", "md"], env_extra=env)
    assert exp_md.returncode == 0, exp_md.stderr
    r_md = json.loads(exp_md.stdout)
    validate_against_schema(r_md, "VerificationReceipt")
    assert r_md["status"] == "PASS"
    assert r_md["newly_ocred_pages"] == 0
    assert r_md["cached_pages_reused"] == 4
    assert r_md["outputs"][0]["geometry_mode"] == "reading_order"

    md_path = tmp_path / "sach_2up.md"
    assert md_path.is_file()
    md_content = md_path.read_text(encoding="utf-8")
    assert unicodedata.is_normalized("NFC", md_content)
    assert "GIÁO TRÌNH PHÂN TÍCH DỮ LIỆU VIỆT NAM" not in md_content
    assert md_content.index("CHƯƠNG 1: NỘI DUNG CỘT TRÁI") < md_content.index("MỤC 1.2: NỘI DUNG CỘT PHẢI")

    # 4. Export plain text strictly from cache
    exp_txt = _run_vpdf_cli(["export", "--pdf", str(spread_pdf), "--format", "txt"], env_extra=env)
    assert exp_txt.returncode == 0, exp_txt.stderr
    r_txt = json.loads(exp_txt.stdout)
    validate_against_schema(r_txt, "VerificationReceipt")
    assert r_txt["newly_ocred_pages"] == 0
    assert (tmp_path / "sach_2up.txt").is_file()


def test_us2_run_format_both_and_all_blank_document(
    tmp_path: Path,
    isolated_vpdf_env: dict[str, Path],
) -> None:
    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }
    blank_pdf = make_scanned_pdf(
        tmp_path / "all_blank.pdf",
        page_texts=[[], []],
        blank_pages={1, 2},
        dpi=72,
    )
    res_blank = _run_vpdf_cli(["run", "--pdf", str(blank_pdf), "--format", "both"], env_extra=env)
    assert res_blank.returncode == 0, res_blank.stderr
    receipt = json.loads(res_blank.stdout)
    validate_against_schema(receipt, "VerificationReceipt")
    assert receipt["status"] == "PASS"
    assert len(receipt["outputs"]) == 2
    assert {o["format"] for o in receipt["outputs"]} == {"pdf", "md"}
    md_out = tmp_path / "all_blank.md"
    assert md_out.stat().st_size >= 1


def test_us3_hybrid_12_page_routing_and_ocr_reduction(
    tmp_path: Path,
    isolated_vpdf_env: dict[str, Path],
) -> None:
    """Verify US3 & SC-006: 12-page hybrid PDF (3 clean + 3 legacy TCVN3/VNI + 3 scanned + 3 corrupt OCR)
    invokes optical OCR on ONLY 6/12 pages (50% >= 45% reduction), preserves raster stamps on corrupt pages,
    and produces clean single-layer Unicode NFC across all 12 pages in both PDF and Markdown.
    """
    from conftest import make_hybrid_12_pdf

    hybrid_pdf = make_hybrid_12_pdf(tmp_path / "hybrid_book_12p.pdf")
    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }

    res = _run_vpdf_cli(["run", "--pdf", str(hybrid_pdf), "--format", "both"], env_extra=env)
    assert res.returncode == 0, f"stderr={res.stderr}\nstdout={res.stdout}"
    receipt = json.loads(res.stdout)
    validate_against_schema(receipt, "VerificationReceipt")
    assert receipt["status"] == "PASS"
    assert receipt["page_count_before"] == 12
    assert receipt["page_count_after"] == 12
    # Strictly only 6 pages (3 scanned + 3 corrupt_prior_ocr) sent to optical OCR -> 50% reduction!
    assert receipt["newly_ocred_pages"] == 6
    assert receipt["routing_counts"]["clean_unicode"] == 3
    assert receipt["routing_counts"]["legacy_vn"] == 3
    assert receipt["routing_counts"]["scanned_image"] == 3
    assert receipt["routing_counts"]["corrupt_prior_ocr"] == 3

    out_pdf = tmp_path / "hybrid_book_12p_ocr.pdf"
    out_md = tmp_path / "hybrid_book_12p.md"
    assert out_pdf.is_file() and out_md.is_file()

    with pymupdf.open(str(out_pdf)) as doc:
        assert doc.page_count == 12
        # Pages 1-3: clean_unicode untouched
        assert "TRANG UNICODE SẠCH 1" in doc[0].get_text("text")
        # Pages 4-5: TCVN3 transcoded to NFC
        assert "Báo cáo tổng hợp" in doc[3].get_text("text")
        # Page 6: VNI-Windows transcoded to NFC
        assert "Báo cáo đánh giá tổng hợp tiếng Việt" in doc[5].get_text("text")
        # Pages 10-12: corrupt prior OCR stripped with fill=False -> red stamp preserved & clean NFC text
        for p_idx in (9, 10, 11):
            txt = doc[p_idx].get_text("text")
            assert "\ufffd" not in txt
            assert "a'b1c" not in txt
            assert unicodedata.is_normalized("NFC", txt)
            pix = doc[p_idx].get_pixmap(dpi=72, alpha=False)
            r, g, b = pix.pixel(460, 100)
            assert r > 180 and g < 80

    md_text = out_md.read_text(encoding="utf-8")
    assert unicodedata.is_normalized("NFC", md_text)
    assert "TRANG UNICODE SẠCH 1" in md_text
    assert "Báo cáo tổng hợp" in md_text
    assert "Báo cáo đánh giá tổng hợp tiếng Việt" in md_text
    assert "\ufffd" not in md_text


def test_us4_complexity_flagging_render_flagged_and_apply_vision_patch(
    tmp_path: Path,
    isolated_vpdf_env: dict[str, Path],
) -> None:
    """Verify FR-019 opt-in Vision rescue end-to-end:
    - Offline complexity flagging (low_confidence, math_formula, dense_table)
    - render-flagged defaults to %TEMP%\\<sha8>\\vision_staging and rejects outside paths (Exit 2)
    - apply-vision-patch validates doc_sha256_16, derives plain_text_nfc fallback when null (U1),
      supports --re-export both (= md + txt, I1), persists vision_override, and cleans %TEMP% on PASS.
    """
    src_pdf = make_scanned_pdf(
        tmp_path / "toan_va_bang.pdf",
        page_texts=[
            ["Trang 1 giới thiệu"],
            [
                "Trang 2 công thức tích phân",
                "Định nghĩa chuỗi hội tụ đều",
                "Biểu thức hàm giải tích mở rộng",
                "Công thức đạo hàm riêng bậc hai",
                "Bổ đề tích phân suy rộng",
                "Hệ thức lượng giác cơ bản",
                "Kết quả áp dụng thực nghiệm",
                "Chứng minh bổ đề phụ trợ",
                "Đánh giá sai số tính toán",
                "Tổng hợp phương pháp xấp xỉ",
            ],
            [
                "Trang 3 bảng số liệu phức tạp",
                "Cột 1   Cột 2   Cột 3   Cột 4",
                "Hàng 1  Dữ liệu A  Dữ liệu B  Dữ liệu C",
                "Hàng 2  Dữ liệu A  Dữ liệu B  Dữ liệu C",
                "Hàng 3  Dữ liệu A  Dữ liệu B  Dữ liệu C",
                "Hàng 4  Dữ liệu A  Dữ liệu B  Dữ liệu C",
                "Hàng 5  Dữ liệu A  Dữ liệu B  Dữ liệu C",
                "Hàng 6  Dữ liệu A  Dữ liệu B  Dữ liệu C",
                "Hàng 7  Dữ liệu A  Dữ liệu B  Dữ liệu C",
                "Hàng 8  Dữ liệu A  Dữ liệu B  Dữ liệu C",
                "Hàng 9  Dữ liệu A  Dữ liệu B  Dữ liệu C",
                "Hàng 10 Dữ liệu A  Dữ liệu B  Dữ liệu C",
                "Hàng 11 Dữ liệu A  Dữ liệu B  Dữ liệu C",
                "Hàng 12 Dữ liệu A  Dữ liệu B  Dữ liệu C",
                "Hàng 13 Dữ liệu A  Dữ liệu B  Dữ liệu C",
                "Hàng 14 Dữ liệu A  Dữ liệu B  Dữ liệu C",
                "Hàng 15 Dữ liệu A  Dữ liệu B  Dữ liệu C",
            ],
            ["Trang 4 kết luận"],
        ],
        dpi=72,
    )
    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
        "VPDF_MOCK_FLAG_PAGES": "2:low_confidence,math_formula;3:dense_table",
    }

    # 1. Default offline run flags pages 2 and 3 without any external transmission
    run_res = _run_vpdf_cli(["run", "--pdf", str(src_pdf), "--format", "both"], env_extra=env)
    assert run_res.returncode == 0, run_res.stderr
    rec = json.loads(run_res.stdout)
    validate_against_schema(rec, "VerificationReceipt")
    flagged_by_page = {f["page_num"]: f["reasons"] for f in rec["flagged_pages"]}
    assert 2 in flagged_by_page and "low_confidence" in flagged_by_page[2] and "math_formula" in flagged_by_page[2]
    assert 3 in flagged_by_page and "dense_table" in flagged_by_page[3]
    assert 1 not in flagged_by_page and 4 not in flagged_by_page

    # 2. render-flagged rejects --out-dir outside VPDF_TEMP_DIR with Exit 2 (I2)
    bad_dir = tmp_path / "forbidden_in_pdf_folder"
    rf_bad = _run_vpdf_cli(
        ["render-flagged", "--pdf", str(src_pdf), "--pages", "2,3", "--out-dir", str(bad_dir)],
        env_extra=env,
    )
    assert rf_bad.returncode == 2
    validate_against_schema(json.loads(rf_bad.stdout), "CliErrorEnvelope")
    assert not bad_dir.exists()

    # 3. render-flagged with omitted --out-dir defaults to %TEMP%\<sha8>\vision_staging
    rf_ok = _run_vpdf_cli(
        ["render-flagged", "--pdf", str(src_pdf), "--pages", "2,3", "--dpi", "180"],
        env_extra=env,
    )
    assert rf_ok.returncode == 0, rf_ok.stderr
    rf_data = json.loads(rf_ok.stdout)
    stage_dir = Path(rf_data["out_dir"])
    assert stage_dir.name == "vision_staging"
    assert str(isolated_vpdf_env["temp_dir"]) in str(stage_dir)
    assert (stage_dir / "page_0002.png").is_file()
    assert (stage_dir / "page_0003.png").is_file()

    # 4. apply-vision-patch rejects cross-document hash mismatch with Exit 2
    sha16 = cs.sha256_file(src_pdf)[:16]
    bad_patch = stage_dir / "wrong_patch.json"
    cs.atomic_write_json(
        bad_patch,
        {
            "schema_version": "1.0",
            "doc_sha256_16": "0000000000000000",
            "profile": "balanced",
            "patches": [{"page_num": 2, "markdown_nfc": "Test"}],
        },
    )
    vp_bad = _run_vpdf_cli(
        ["apply-vision-patch", "--pdf", str(src_pdf), "--patch", str(bad_patch)],
        env_extra=env,
    )
    assert vp_bad.returncode == 2
    assert json.loads(vp_bad.stdout)["error_code"] == "PATCH_HASH_MISMATCH"

    # 5. Valid VisionPatchDocument with null plain_text_nfc on page 2 (U1) & --re-export both (md + txt, I1)
    patch_file = stage_dir / "vision_patch.json"
    patch_payload = {
        "schema_version": "1.0",
        "doc_sha256_16": sha16,
        "profile": "balanced",
        "patches": [
            {
                "page_num": 2,
                "markdown_nfc": "## Công thức Tích phân chuẩn\n\n$$\\int_0^{\\infty} e^{-x} dx = 1$$\n\n**Kết luận**: Hội tụ tuyệt đối.",
                "plain_text_nfc": None,
                "notes": "Vision rescue for math formula",
            },
            {
                "page_num": 3,
                "markdown_nfc": "## Bảng Số liệu Tổng hợp\n\n| Mẫu | Độ chính xác |\n| --- | --- |\n| Tiếng Việt | 99.5% |",
                "plain_text_nfc": "Bảng Số liệu Tổng hợp\nMẫu | Độ chính xác\nTiếng Việt | 99.5%",
                "notes": "Vision rescue for dense table",
            },
        ],
    }
    validate_against_schema(patch_payload, "VisionPatchDocument")
    cs.atomic_write_json(patch_file, patch_payload)

    vp_ok = _run_vpdf_cli(
        [
            "apply-vision-patch",
            "--pdf",
            str(src_pdf),
            "--patch",
            str(patch_file),
            "--re-export",
            "both",
        ],
        env_extra=env,
    )
    assert vp_ok.returncode == 0, f"stderr={vp_ok.stderr}\nstdout={vp_ok.stdout}"
    vp_rec = json.loads(vp_ok.stdout)
    validate_against_schema(vp_rec, "VerificationReceipt")
    assert vp_rec["status"] == "PASS"
    assert vp_rec["temp_cleaned"] is True
    assert {o["format"] for o in vp_rec["outputs"]} == {"md", "txt"}
    assert not stage_dir.exists()  # Vision staging cleaned on PASS!

    # Verify PageCacheEntry persisted vision_override conforms to schema & derived plain_text_nfc
    cdir = isolated_vpdf_env["cache_dir"] / f"{sha16}_balanced"
    p2_entry = cs.load_page_cache_entry(cdir, 2)
    assert p2_entry is not None
    validate_against_schema(p2_entry, "PageCacheEntry")
    assert p2_entry["vision_override"] is not None
    assert "Công thức Tích phân chuẩn" in p2_entry["vision_override"]["plain_text_nfc"]
    assert "**" not in p2_entry["vision_override"]["plain_text_nfc"]

    md_final = (tmp_path / "toan_va_bang.md").read_text(encoding="utf-8")
    txt_final = (tmp_path / "toan_va_bang.txt").read_text(encoding="utf-8")
    assert "| Tiếng Việt | 99.5% |" in md_final
    assert "Công thức Tích phân chuẩn" in md_final
    assert "Hội tụ tuyệt đối." in txt_final
    assert "**Kết luận**" not in txt_final
    assert "Tiếng Việt | 99.5%" in txt_final


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell installer test")
def test_installer_ps1_help_whatif_and_literalpath_bracketed_deploy(
    tmp_path: Path,
) -> None:
    """Verify scripts/install.ps1 handles -Help, -WhatIf, and -LiteralPath deployment
    from this bracketed [Skill] workspace into a bracketed Vietnamese target directory (T032).
    """
    install_script = REPO_ROOT / "scripts" / "install.ps1"
    assert install_script.is_file(), "scripts/install.ps1 not found"

    ps_exe = "powershell.exe"
    target_dir = tmp_path / "Thư mục đích [Skill] v-pdf-ocr"

    # 1. -Help exits 0 without touching target_dir
    r_help = subprocess.run(
        [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(install_script), "-Help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert r_help.returncode == 0, r_help.stderr
    assert "install.ps1" in r_help.stdout.lower() or "targetdir" in r_help.stdout.lower()
    assert not target_dir.exists()

    # 2. -WhatIf exits 0 without creating target files
    r_whatif = subprocess.run(
        [
            ps_exe,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(install_script),
            "-TargetDir",
            str(target_dir),
            "-WhatIf",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert r_whatif.returncode == 0, r_whatif.stderr
    assert not (target_dir / "SKILL.md").exists()

    # 3. Real install from bracketed workspace into bracketed Vietnamese target
    r_inst = subprocess.run(
        [
            ps_exe,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(install_script),
            "-TargetDir",
            str(target_dir),
            "-Clean",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert r_inst.returncode == 0, f"stderr={r_inst.stderr}\nstdout={r_inst.stdout}"
    payload = json.loads(r_inst.stdout.strip().splitlines()[-1])
    assert payload["status"] == "OK"
    assert payload["files_copied"] == 14

    for rel in (
        "SKILL.md",
        "agents/openai.yaml",
        "scripts/vpdf_ocr.py",
        "scripts/ocr_engine_worker.py",
        "scripts/_vn_text.py",
        "scripts/_cache_store.py",
        "scripts/_pdf_audit.py",
        "scripts/_pdf_layer_writer.py",
        "scripts/_markdown_exporter.py",
        "scripts/_verifier.py",
        "scripts/install.ps1",
        "references/schemas.json",
        "references/cli-and-exit-codes.md",
        "references/pdf-ocr-edge-cases.md",
    ):
        assert (target_dir / rel).is_file(), f"Missing installed file: {rel}"

    # Zero bytecode clutter copied
    assert not list(target_dir.rglob("__pycache__"))
    assert not list(target_dir.rglob("*.pyc"))

    # Deployed coordinator CLI runs --help cleanly
    r_cli = subprocess.run(
        [sys.executable, str(target_dir / "scripts" / "vpdf_ocr.py"), "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        check=False,
    )
    assert r_cli.returncode == 0, r_cli.stderr


def test_t035_real_optical_engine_rapidocr_parsing_fp16_autocast_and_rotated_scans(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T035: Verify _RealOpticalEngine offline with stubbed RapidOCR + VietOCR + torch:
    - Parses raw 4-point RapidOCR polygon lists AND tuple outputs cleanly (no item[0] crash)
    - Keeps VietOCR weights in float32 (NEVER calls .half()), executes under torch.inference_mode()
      WITHOUT amp.autocast('cuda', dtype=float16) (preventing upstream VietOCR Seq2Seq GRU assert
      and Transformer LayerNorm eps=1e-12 fp16 NaN/<pad> corruption)
    - Sanitizes <pad>/<sos>/<eos> tokens and NaN/Inf probabilities (never clamping NaN to 1.0)
    - Rectifies 90°, 180°, and 270° rotated scans via text_cls + orientation check so VietOCR always
      receives upright horizontal crops and Searchable PDF embeds valid NFC text.
    """
    import contextlib
    import types
    import _pdf_layer_writer as writer

    # Pure-Python fake Image tracking pixel dimensions & scan CW orientation through .rotate()/.crop()
    class _FakeImage:
        def __init__(self, width: int, height: int, orientation_cw: int = 0) -> None:
            self.width = int(width)
            self.height = int(height)
            self.orientation_cw = int(orientation_cw) % 360

        def crop(self, box: tuple[int, int, int, int]) -> "_FakeImage":
            x0, y0, x1, y1 = box
            return _FakeImage(max(1, x1 - x0), max(1, y1 - y0), self.orientation_cw)

        def rotate(self, angle_ccw: float, expand: bool = True, fillcolor: Any = None) -> "_FakeImage":
            ang = int(round(angle_ccw)) % 360
            new_orient = (self.orientation_cw - ang) % 360
            if expand and ang in (90, 270):
                return _FakeImage(self.height, self.width, new_orient)
            return _FakeImage(self.width, self.height, new_orient)

    current_scan_cw = {"deg": 0}
    state: dict[str, Any] = {
        "in_inference_mode": False,
        "autocast_args": None,
        "model_half_called": False,
        "model_float_called": False,
        "predict_events": [],
        "detect_kwargs_seen": [],
    }

    fake_pil = types.ModuleType("PIL")
    fake_pil_image = types.ModuleType("PIL.Image")
    fake_pil_image.frombytes = lambda _mode, size, _samples: _FakeImage(  # type: ignore[attr-defined]
        size[0], size[1], current_scan_cw["deg"]
    )
    fake_pil.Image = fake_pil_image  # type: ignore[attr-defined]

    fake_np = types.ModuleType("numpy")
    fake_np.array = lambda img: img  # type: ignore[attr-defined]

    class _FakeModel:
        def __init__(self) -> None:
            self.dtype = "float32"
            self.device = "cuda"

        def half(self) -> "_FakeModel":
            state["model_half_called"] = True
            self.dtype = "float16"
            return self

        def float(self) -> "_FakeModel":
            state["model_float_called"] = True
            self.dtype = "float32"
            return self

        def to(self, dev: str) -> "_FakeModel":
            self.device = dev
            return self

    class _FakePredictor:
        def __init__(self, config: dict[str, Any]) -> None:
            self.config = config
            self.device = config["device"]
            self.model = _FakeModel()

        def predict_batch(self, crops: list[_FakeImage], return_prob: bool = True) -> tuple[list[str], list[float]]:
            assert not state["model_half_called"], "VietOCR weights must remain float32 (no .half()!)"
            assert state["in_inference_mode"], "VietOCR must run under torch.inference_mode()"
            if self.device == "cuda":
                assert state["autocast_args"] is None, (
                    f"Expected VietOCR CUDA inference in float32 without fp16 autocast, got {state['autocast_args']}"
                )
            texts: list[str] = []
            probs: list[float] = []
            for idx, c in enumerate(crops):
                state["predict_events"].append(
                    {"w": c.width, "h": c.height, "orientation_cw": c.orientation_cw, "device": self.device}
                )
                assert c.orientation_cw == 0, f"Crop passed to VietOCR was not upright: orient={c.orientation_cw}"
                assert c.width > c.height, f"Crop passed to VietOCR was not horizontal: {c.width}x{c.height}"
                texts.append(f"CHƯƠNG {idx + 1}: TIẾNG VIỆT ắ ặ ể ỗ ự đ")
                probs.append(0.96)
            return texts, probs

    class _FakeRapidOCR:
        def __init__(self, **kwargs: Any) -> None:
            self.init_kwargs = kwargs

        def __call__(self, img: _FakeImage, **kwargs: Any) -> tuple[list[Any], float]:
            state["detect_kwargs_seen"].append(kwargs)
            w, h, orient = img.width, img.height, img.orientation_cw
            if orient in (90, 270):
                # Sideways scan: return raw 4-point vertical polygons (no wrapper tuple!)
                boxes = [
                    [[w * 0.72, h * 0.12], [w * 0.78, h * 0.12], [w * 0.78, h * 0.68], [w * 0.72, h * 0.68]],
                    [[w * 0.56, h * 0.12], [w * 0.62, h * 0.12], [w * 0.62, h * 0.68], [w * 0.56, h * 0.68]],
                ]
            else:
                # Horizontal scan (0° or 180°): mix raw 4-point polygon and tuple format
                boxes = [
                    [[w * 0.12, h * 0.12], [w * 0.72, h * 0.12], [w * 0.72, h * 0.16], [w * 0.12, h * 0.16]],
                    (
                        [[w * 0.12, h * 0.20], [w * 0.70, h * 0.20], [w * 0.70, h * 0.24], [w * 0.12, h * 0.24]],
                        ("0" if orient == 0 else "180", 0.99),
                    ),
                ]
            return boxes, 0.01

        def text_cls(self, crops: list[_FakeImage]) -> tuple[list[_FakeImage], list[list[Any]], float]:
            cls_res = [["180" if c.orientation_cw == 180 else "0", 0.99] for c in crops]
            return crops, cls_res, 0.005

    @contextlib.contextmanager
    def _fake_inference_mode():
        prev = state["in_inference_mode"]
        state["in_inference_mode"] = True
        try:
            yield
        finally:
            state["in_inference_mode"] = prev

    @contextlib.contextmanager
    def _fake_autocast(device_type: str, dtype: Any = None):
        prev = state["autocast_args"]
        state["autocast_args"] = (device_type, dtype)
        try:
            yield
        finally:
            state["autocast_args"] = prev

    fake_torch = types.ModuleType("torch")
    fake_torch.float16 = "float16"  # type: ignore[attr-defined]
    fake_torch.inference_mode = _fake_inference_mode  # type: ignore[attr-defined]
    fake_torch.amp = types.SimpleNamespace(autocast=_fake_autocast)  # type: ignore[attr-defined]
    fake_torch.cuda = types.SimpleNamespace(  # type: ignore[attr-defined]
        is_available=lambda: True,
        empty_cache=lambda: None,
    )
    fake_torch.backends = types.SimpleNamespace(  # type: ignore[attr-defined]
        cuda=types.SimpleNamespace(enable_flash_sdp=lambda _flag: None)
    )

    fake_rapid = types.ModuleType("rapidocr_onnxruntime")
    fake_rapid.RapidOCR = _FakeRapidOCR  # type: ignore[attr-defined]

    fake_vietocr = types.ModuleType("vietocr")
    fake_vietocr_tool = types.ModuleType("vietocr.tool")
    fake_vietocr_cfg = types.ModuleType("vietocr.tool.config")
    fake_vietocr_cfg.Cfg = types.SimpleNamespace(  # type: ignore[attr-defined]
        load_config_from_name=lambda name: {"name": name, "cnn": {}, "predictor": {}}
    )
    fake_vietocr_pred = types.ModuleType("vietocr.tool.predictor")
    fake_vietocr_pred.Predictor = _FakePredictor  # type: ignore[attr-defined]

    for mod_name, mod_obj in (
        ("PIL", fake_pil),
        ("PIL.Image", fake_pil_image),
        ("numpy", fake_np),
        ("torch", fake_torch),
        ("rapidocr_onnxruntime", fake_rapid),
        ("vietocr", fake_vietocr),
        ("vietocr.tool", fake_vietocr_tool),
        ("vietocr.tool.config", fake_vietocr_cfg),
        ("vietocr.tool.predictor", fake_vietocr_pred),
    ):
        monkeypatch.setitem(sys.modules, mod_name, mod_obj)

    engine = worker._RealOpticalEngine(profile="balanced", device_pref="cuda", batch_size=8)
    assert engine.device == "cuda"
    assert state["model_half_called"] is False
    assert state["model_float_called"] is True

    # Verify NaN/Inf confidence & VietOCR special token sanitization
    assert worker._sanitize_vietocr_prediction("<pad><pad><pad>", float("nan")) == ("", 0.0)
    assert worker._sanitize_vietocr_prediction("<pad>Độc lập<eos>", 0.9275) == ("Độc lập", 0.9275)
    assert worker._clamp_confidence(float("nan")) == 0.0
    assert worker._clamp_confidence(float("inf")) == 0.0

    expected_angles = {0: 0.0, 90: -90.0, 180: 180.0, 270: 90.0}
    for scan_cw in (0, 90, 180, 270):
        current_scan_cw["deg"] = scan_cw
        pdf_path = make_scanned_pdf(
            tmp_path / f"rotated_{scan_cw}.pdf",
            page_texts=[[f"Trang xoay {scan_cw} độ"]],
            dpi=72,
        )
        src_sha = cs.sha256_file(pdf_path)
        with pymupdf.open(str(pdf_path)) as doc:
            lines, mean_conf, flags = engine.ocr_page(doc[0], profile="balanced")
            assert len(lines) == 2
            assert mean_conf >= 0.95
            assert flags == []
            for ln in lines:
                assert ln["angle_deg"] == expected_angles[scan_cw]
                assert unicodedata.is_normalized("NFC", ln["text_nfc"])

        # Validate PageCacheEntry schema & Searchable PDF embedding for every scan orientation
        entry = {
            "schema_version": "1.0",
            "doc_sha256_16": src_sha[:16],
            "profile": "balanced",
            "page_num": 1,
            "routing_mode": "scanned_image",
            "legacy_encoding": None,
            "width_pt": 595.0,
            "height_pt": 842.0,
            "rotation_deg": 0,
            "is_2up_spread": False,
            "lines": lines,
            "mean_confidence": mean_conf,
            "complexity_flags": flags,
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        }
        validate_against_schema(entry, "PageCacheEntry")

        out_pdf = tmp_path / f"rotated_{scan_cw}_ocr.pdf"
        writer.write_searchable_pdf(pdf_path, out_pdf, {1: entry})
        with pymupdf.open(str(out_pdf)) as out_doc:
            extracted = out_doc[0].get_text("text")
            assert "\u00a0" not in extracted
            assert unicodedata.is_normalized("NFC", extracted)
            assert "TIẾNG VIỆT" in extracted
            assert "ắ ặ ể ỗ ự đ" in extracted

    # Confirm RapidOCR was called with use_cls=False during box detection so dt_boxes are preserved
    assert any(kw.get("use_det") is True and kw.get("use_cls") is False for kw in state["detect_kwargs_seen"])


def test_t037_worker_warmup_only_and_installer_warmup_models(tmp_path: Path) -> None:
    """T037: Verify ocr_engine_worker.py --warmup-only --profile <balanced|accurate> and install.ps1 -WarmupModels."""
    worker_script = REPO_ROOT / "scripts" / "ocr_engine_worker.py"
    install_script = REPO_ROOT / "scripts" / "install.ps1"

    # Verify install.ps1 invokes --warmup-only --profile $Profile rather than --help
    ps_source = install_script.read_text(encoding="utf-8")
    assert "--warmup-only --profile $Profile" in ps_source
    assert "$WorkerPath --help" not in ps_source

    env_mock = {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "VPDF_OCR_MOCK_BACKEND": "1",
        "VPDF_PYTHON_EXE": sys.executable,
    }

    # 1. Direct worker --warmup-only for both profiles
    for prof, expected_model in (("balanced", "vgg_seq2seq"), ("accurate", "vgg_transformer")):
        r_w = subprocess.run(
            [sys.executable, str(worker_script), "--warmup-only", "--profile", prof],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env_mock,
            check=False,
        )
        assert r_w.returncode == 0, r_w.stderr
        data = json.loads(r_w.stdout)
        assert data["status"] == "OK"
        assert data["mode"] == "warmup_only"
        assert data["profile"] == prof
        assert data["model_name"] == expected_model
        assert data["models_ready"] is True

    # 2. Installer -WarmupModels -Profile accurate end-to-end offline (Windows PowerShell only)
    if sys.platform == "win32":
        target_dir = tmp_path / "Install [Warmup] v-pdf-ocr"
        r_inst = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(install_script),
                "-TargetDir",
                str(target_dir),
                "-Clean",
                "-WarmupModels",
                "-Profile",
                "accurate",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env_mock,
            check=False,
        )
        assert r_inst.returncode == 0, f"stderr={r_inst.stderr}\nstdout={r_inst.stdout}"
        payload = json.loads(r_inst.stdout.strip().splitlines()[-1])
        assert payload["status"] == "OK"
        assert payload["files_copied"] == 14
        assert payload["warmup_status"] == "ready:accurate"
        assert (target_dir / "agents" / "openai.yaml").is_file()
        assert not list(target_dir.rglob("__pycache__"))


def test_t043_direct_export_on_clean_unicode_reports_zero_cached_pages_reused(
    tmp_path: Path,
    isolated_vpdf_env: dict[str, Path],
) -> None:
    """T043: Direct export on an uncached clean_unicode PDF MUST report cached_pages_reused == 0
    (and 2 on a subsequent export once pages are cached).
    """
    from conftest import make_clean_unicode_pdf

    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }
    clean_pdf = make_clean_unicode_pdf(tmp_path / "clean_direct_export.pdf")

    # First direct export (empty cache) -> cached_pages_reused MUST be 0!
    r1 = _run_vpdf_cli(["export", "--pdf", str(clean_pdf), "--format", "md"], env_extra=env)
    assert r1.returncode == 0, f"stderr={r1.stderr}\nstdout={r1.stdout}"
    rec1 = json.loads(r1.stdout)
    validate_against_schema(rec1, "VerificationReceipt")
    assert rec1["status"] == "PASS"
    assert rec1["cached_pages_reused"] == 0
    assert rec1["newly_ocred_pages"] == 0
    assert (tmp_path / "clean_direct_export.md").is_file()

    # Second export (now 2 pages exist in cache) -> cached_pages_reused MUST be 2!
    r2 = _run_vpdf_cli(["export", "--pdf", str(clean_pdf), "--format", "txt"], env_extra=env)
    assert r2.returncode == 0, f"stderr={r2.stderr}\nstdout={r2.stdout}"
    rec2 = json.loads(r2.stdout)
    validate_against_schema(rec2, "VerificationReceipt")
    assert rec2["status"] == "PASS"
    assert rec2["cached_pages_reused"] == 2
    assert rec2["newly_ocred_pages"] == 0
    assert (tmp_path / "clean_direct_export.txt").is_file()


def test_t044_real_optical_engine_skewed_lines_overlap_visible_tilted_quads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T044 (FR-005): End-to-end verification of CCW-positive _angle_from_rectify_and_skew,
    wide skewed quad canonicalization in ocr_engine_worker, and Searchable PDF word overlap
    against ~5° CW and ~5° CCW tilted quads.
    """
    import contextlib
    import math
    import types
    import _pdf_layer_writer as writer

    # 1. Direct unit checks on _angle_from_rectify_and_skew across all 4 quadrants (ang = base - skew_deg)
    assert worker._angle_from_rectify_and_skew(0, 5.0) == -5.0
    assert worker._angle_from_rectify_and_skew(0, -5.0) == 5.0
    assert worker._angle_from_rectify_and_skew(90, 5.0) == -95.0
    assert worker._angle_from_rectify_and_skew(180, 5.0) == 175.0
    assert worker._angle_from_rectify_and_skew(270, 5.0) == 85.0

    # 2. Drive _RealOpticalEngine.ocr_page with ~5° CW (skew=+5.0 -> angle_deg=-5.0) and
    #    ~5° CCW (skew=-5.0 -> angle_deg=+5.0) tilted polygons where L * sin(5°) > H!
    class _StubImg:
        def __init__(self, width: int, height: int) -> None:
            self.width = int(width)
            self.height = int(height)

        def crop(self, box: tuple[int, int, int, int]) -> "_StubImg":
            return _StubImg(max(1, box[2] - box[0]), max(1, box[3] - box[1]))

        def rotate(self, _angle: float, expand: bool = True, fillcolor: Any = None) -> "_StubImg":
            return _StubImg(self.width, self.height)

    active_quads_px: list[list[list[float]]] = []
    expected_text = "Nội dung nghiêng tiếng Việt chuẩn"

    fake_pil = types.ModuleType("PIL")
    fake_pil_image = types.ModuleType("PIL.Image")
    fake_pil_image.frombytes = lambda _m, sz, _s: _StubImg(sz[0], sz[1])  # type: ignore[attr-defined]
    fake_pil.Image = fake_pil_image  # type: ignore[attr-defined]

    fake_np = types.ModuleType("numpy")
    fake_np.array = lambda img: img  # type: ignore[attr-defined]

    class _StubModel:
        def float(self) -> "_StubModel":
            return self

        def to(self, _dev: str) -> "_StubModel":
            return self

    class _StubPredictor:
        def __init__(self, cfg: dict[str, Any]) -> None:
            self.config = cfg
            self.device = cfg["device"]
            self.model = _StubModel()

        def predict_batch(self, crops: list[_StubImg], return_prob: bool = True) -> tuple[list[str], list[float]]:
            return ([expected_text] * len(crops), [0.97] * len(crops))

    class _StubRapid:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __call__(self, _img: _StubImg, **_kw: Any) -> tuple[list[Any], float]:
            return (list(active_quads_px), 0.01)

        def text_cls(self, crops: list[_StubImg]) -> tuple[list[_StubImg], list[list[Any]], float]:
            return (crops, [["0", 0.99] for _ in crops], 0.005)

    fake_torch = types.ModuleType("torch")
    fake_torch.float16 = "float16"  # type: ignore[attr-defined]
    fake_torch.inference_mode = contextlib.nullcontext  # type: ignore[attr-defined]
    fake_torch.amp = types.SimpleNamespace(autocast=lambda *_a, **_kw: contextlib.nullcontext())  # type: ignore[attr-defined]
    fake_torch.cuda = types.SimpleNamespace(is_available=lambda: False, empty_cache=lambda: None)  # type: ignore[attr-defined]
    fake_torch.backends = types.SimpleNamespace(cuda=types.SimpleNamespace(enable_flash_sdp=lambda _f: None))  # type: ignore[attr-defined]

    fake_rapid = types.ModuleType("rapidocr_onnxruntime")
    fake_rapid.RapidOCR = _StubRapid  # type: ignore[attr-defined]

    fake_vietocr = types.ModuleType("vietocr")
    fake_vietocr_tool = types.ModuleType("vietocr.tool")
    fake_vietocr_cfg = types.ModuleType("vietocr.tool.config")
    fake_vietocr_cfg.Cfg = types.SimpleNamespace(  # type: ignore[attr-defined]
        load_config_from_name=lambda name: {"name": name, "cnn": {}, "predictor": {}}
    )
    fake_vietocr_pred = types.ModuleType("vietocr.tool.predictor")
    fake_vietocr_pred.Predictor = _StubPredictor  # type: ignore[attr-defined]

    for mod_name, mod_obj in (
        ("PIL", fake_pil),
        ("PIL.Image", fake_pil_image),
        ("numpy", fake_np),
        ("torch", fake_torch),
        ("rapidocr_onnxruntime", fake_rapid),
        ("vietocr", fake_vietocr),
        ("vietocr.tool", fake_vietocr_tool),
        ("vietocr.tool.config", fake_vietocr_cfg),
        ("vietocr.tool.predictor", fake_vietocr_pred),
    ):
        monkeypatch.setitem(sys.modules, mod_name, mod_obj)

    engine = worker._RealOpticalEngine(profile="balanced", device_pref="cpu", batch_size=8)
    px_per_pt = 200.0 / 72.0

    for expected_angle_deg in (-5.0, 5.0):
        rad = math.radians(expected_angle_deg)
        ux, uy = math.cos(rad), -math.sin(rad)
        vx, vy = math.sin(rad), math.cos(rad)
        cx, cy, length_pt, height_pt = 300.0, 300.0, 300.0, 16.0
        quad_pt = [
            [cx - 0.5 * length_pt * ux - 0.5 * height_pt * vx, cy - 0.5 * length_pt * uy - 0.5 * height_pt * vy],
            [cx + 0.5 * length_pt * ux - 0.5 * height_pt * vx, cy + 0.5 * length_pt * uy - 0.5 * height_pt * vy],
            [cx + 0.5 * length_pt * ux + 0.5 * height_pt * vx, cy + 0.5 * length_pt * uy + 0.5 * height_pt * vy],
            [cx - 0.5 * length_pt * ux + 0.5 * height_pt * vx, cy - 0.5 * length_pt * uy + 0.5 * height_pt * vy],
        ]
        # Pass scrambled vertex order in pixel space to verify _canonicalize_upright_quad handles L*sin(5°) > H
        quad_px = [[p[0] * px_per_pt, p[1] * px_per_pt] for p in (quad_pt[2], quad_pt[0], quad_pt[3], quad_pt[1])]
        active_quads_px[:] = [quad_px]

        pdf_path = make_scanned_pdf(
            tmp_path / f"skew_e2e_{'ccw' if expected_angle_deg > 0 else 'cw'}.pdf",
            page_texts=[["Trang nghiêng 5 độ"]],
            dpi=200,
        )
        src_sha = cs.sha256_file(pdf_path)
        with pymupdf.open(str(pdf_path)) as doc:
            lines, mean_conf, flags = engine.ocr_page(doc[0], profile="balanced")

        assert len(lines) == 1
        assert abs(lines[0]["angle_deg"] - expected_angle_deg) <= 0.15, (
            f"Expected angle_deg={expected_angle_deg}, got {lines[0]['angle_deg']}"
        )

        entry = {
            "schema_version": "1.0",
            "doc_sha256_16": src_sha[:16],
            "profile": "balanced",
            "page_num": 1,
            "routing_mode": "scanned_image",
            "legacy_encoding": None,
            "width_pt": 595.0,
            "height_pt": 842.0,
            "rotation_deg": 0,
            "is_2up_spread": False,
            "lines": lines,
            "mean_confidence": mean_conf,
            "complexity_flags": flags,
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        }
        validate_against_schema(entry, "PageCacheEntry")

        out_pdf = tmp_path / f"skew_e2e_{'ccw' if expected_angle_deg > 0 else 'cw'}_ocr.pdf"
        writer.write_searchable_pdf(pdf_path, out_pdf, {1: entry})
        with pymupdf.open(str(out_pdf)) as out_doc:
            words = sorted(out_doc[0].get_text("words"), key=lambda w: w[0])
            assert [w[4] for w in words] == expected_text.split()
            for wx0, wy0, wx1, wy1, token, *_ in words:
                assert "\u00a0" not in token
                assert unicodedata.is_normalized("NFC", token)
                wcx, wcy = (wx0 + wx1) * 0.5, (wy0 + wy1) * 0.5
                perp = abs((wcx - cx) * vx + (wcy - cy) * vy)
                assert perp <= 3.0, f"E2E skewed word {token!r} drifted {perp:.2f}pt off tilted quad"


def test_us1_builtin_vietocr_config_zero_network_multi_chunk_both_profiles(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T005 (FR-001, SC-001): Worker initialization for both 'balanced' and 'accurate' profiles
    MUST make 0 outbound HTTP/HTTPS or socket calls and work with both class Cfg and SimpleNamespace Cfg stubs.
    """
    import contextlib
    import socket
    import types
    import urllib.request

    # Pre-create fake cached model weights in isolated cache root so no weight download is attempted
    cache_dir = tmp_path / "cache_root"
    models_dir = tmp_path / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    for wname in ("vgg_seq2seq.pth", "vgg_transformer.pth"):
        (models_dir / wname).write_bytes(b"0" * 1_000_050)
    monkeypatch.setenv("VPDF_CACHE_DIR", str(cache_dir))

    # Block ALL outbound network calls
    def _forbid_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"Outbound network call forbidden during offline worker init: {args!r} {kwargs!r}")

    monkeypatch.setattr(socket, "create_connection", _forbid_network)
    monkeypatch.setattr(urllib.request, "urlopen", _forbid_network)

    # Stub ML modules — test BOTH a class Cfg (real vietocr API) AND a SimpleNamespace Cfg (test_t035 compat)
    class _CfgClass(dict):
        def __init__(self, cfg_dict: dict[str, Any]) -> None:
            super().__init__(**cfg_dict)
            self.__dict__ = self

        @staticmethod
        def load_config_from_name(name: str) -> Any:
            raise AssertionError(f"Cfg.load_config_from_name({name!r}) MUST NOT be called (fetches YAML over HTTPS)!")

    cfg_ns = types.SimpleNamespace(
        load_config_from_name=lambda name: (_ for _ in ()).throw(
            AssertionError(f"Cfg.load_config_from_name({name!r}) MUST NOT be called!")
        )
    )

    seen_configs: list[tuple[str, Any]] = []

    class _StubModel:
        def float(self) -> "_StubModel":
            return self

        def to(self, _dev: str) -> "_StubModel":
            return self

    class _StubPredictor:
        def __init__(self, cfg: Any) -> None:
            assert isinstance(cfg, dict)
            assert cfg["cnn"]["pretrained"] is False
            assert cfg["predictor"]["beamsearch"] is False
            assert len(cfg["vocab"]) == 229
            assert Path(cfg["weights"]).is_file()
            seen_configs.append((cfg["seq_modeling"], type(cfg)))
            self.config = cfg
            self.device = cfg["device"]
            self.model = _StubModel()

        def predict_batch(self, crops: list[Any], return_prob: bool = True) -> tuple[list[str], list[float]]:
            return (["ok"] * len(crops), [0.99] * len(crops))

    fake_pil = types.ModuleType("PIL")
    fake_pil_image = types.ModuleType("PIL.Image")
    fake_pil.Image = fake_pil_image  # type: ignore[attr-defined]
    fake_np = types.ModuleType("numpy")
    fake_torch = types.ModuleType("torch")
    fake_torch.inference_mode = contextlib.nullcontext  # type: ignore[attr-defined]
    fake_torch.cuda = types.SimpleNamespace(is_available=lambda: False, empty_cache=lambda: None)  # type: ignore[attr-defined]
    fake_torch.backends = types.SimpleNamespace(cuda=types.SimpleNamespace(enable_flash_sdp=lambda _f: None))  # type: ignore[attr-defined]
    fake_rapid = types.ModuleType("rapidocr_onnxruntime")
    fake_rapid.RapidOCR = lambda **_kw: None  # type: ignore[attr-defined]
    fake_vietocr = types.ModuleType("vietocr")
    fake_vietocr_tool = types.ModuleType("vietocr.tool")
    fake_vietocr_cfg = types.ModuleType("vietocr.tool.config")
    fake_vietocr_pred = types.ModuleType("vietocr.tool.predictor")
    fake_vietocr_pred.Predictor = _StubPredictor  # type: ignore[attr-defined]

    for mod_name, mod_obj in (
        ("PIL", fake_pil),
        ("PIL.Image", fake_pil_image),
        ("numpy", fake_np),
        ("torch", fake_torch),
        ("rapidocr_onnxruntime", fake_rapid),
        ("vietocr", fake_vietocr),
        ("vietocr.tool", fake_vietocr_tool),
        ("vietocr.tool.config", fake_vietocr_cfg),
        ("vietocr.tool.predictor", fake_vietocr_pred),
    ):
        monkeypatch.setitem(sys.modules, mod_name, mod_obj)

    for cfg_obj, expect_cls in ((_CfgClass, _CfgClass), (cfg_ns, dict)):
        fake_vietocr_cfg.Cfg = cfg_obj  # type: ignore[attr-defined]
        for prof, exp_seq in (("balanced", "seq2seq"), ("accurate", "transformer")):
            # Simulate multiple sequential chunk initializations
            for _chunk_idx in range(2):
                eng = worker._RealOpticalEngine(profile=prof, device_pref="cpu", batch_size=8)
                assert eng.device == "cpu"
                assert eng._use_fp16 is False
                assert seen_configs[-1] == (exp_seq, expect_cls)

    # Also verify direct builder contract
    c_bal = worker._build_builtin_vietocr_config("balanced")
    c_acc = worker._build_builtin_vietocr_config("accurate")
    assert c_bal["seq_modeling"] == "seq2seq"
    assert c_acc["seq_modeling"] == "transformer"
    assert c_bal["backbone"] == "vgg19_bn"
    assert c_acc["backbone"] == "vgg19_bn"
    assert c_bal["cnn"]["pretrained"] is False
    assert c_acc["cnn"]["pretrained"] is False
    assert c_bal["cnn"]["hidden"] == 256
    assert c_acc["cnn"]["hidden"] == 256
    assert c_bal["dataset"] == {"image_height": 32, "image_min_width": 32, "image_max_width": 1024}
    assert c_acc["dataset"] == {"image_height": 32, "image_min_width": 32, "image_max_width": 1024}
    assert c_bal["predictor"]["beamsearch"] is False
    assert c_acc["predictor"]["beamsearch"] is False
    assert len(c_bal["vocab"]) == 229
    assert c_bal["vocab"] == c_acc["vocab"]
    assert unicodedata.is_normalized("NFC", c_bal["vocab"])


def test_us3_worker_adaptive_dpi_oversize_page_and_exact_scale_backmapping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T018 (FR-007, SC-005): _RealOpticalEngine.ocr_page MUST render oversize 1576x2050 pt
    (1 px = 1 pt) pages at adaptive DPI (96, >= 3x fewer pixels than fixed 280 DPI) and map
    detected pixel coordinates back to original PDF points using exact (page_w/orig_w, page_h/orig_h).
    """
    import contextlib
    import types

    seen_dims: list[tuple[int, int]] = []

    class _DimImg:
        def __init__(self, width: int, height: int) -> None:
            self.width = int(width)
            self.height = int(height)

        def crop(self, box: tuple[int, int, int, int]) -> "_DimImg":
            return _DimImg(max(1, box[2] - box[0]), max(1, box[3] - box[1]))

        def rotate(self, _angle: float, expand: bool = True, fillcolor: Any = None) -> "_DimImg":
            return _DimImg(self.width, self.height)

    fake_pil = types.ModuleType("PIL")
    fake_pil_image = types.ModuleType("PIL.Image")

    def _frombytes(_m: str, sz: tuple[int, int], _s: bytes) -> _DimImg:
        seen_dims.append((sz[0], sz[1]))
        return _DimImg(sz[0], sz[1])

    fake_pil_image.frombytes = _frombytes  # type: ignore[attr-defined]
    fake_pil.Image = fake_pil_image  # type: ignore[attr-defined]
    fake_np = types.ModuleType("numpy")
    fake_np.array = lambda img: img  # type: ignore[attr-defined]

    class _StubModel:
        def float(self) -> "_StubModel":
            return self

        def to(self, _dev: str) -> "_StubModel":
            return self

    class _StubPredictor:
        def __init__(self, cfg: Any) -> None:
            self.config = cfg
            self.device = cfg["device"]
            self.model = _StubModel()

        def predict_batch(self, crops: list[_DimImg], return_prob: bool = True) -> tuple[list[str], list[float]]:
            return (["Khổ lớn tiếng Việt"] * len(crops), [0.98] * len(crops))

    class _CornerRapid:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __call__(self, img: _DimImg, **_kw: Any) -> tuple[list[Any], float]:
            # Return a box covering exact 25%..75% horizontally and 40%..45% vertically in pixel space
            x0, x1 = img.width * 0.25, img.width * 0.75
            y0, y1 = img.height * 0.40, img.height * 0.45
            return ([[[x0, y0], [x1, y0], [x1, y1], [x0, y1]]], 0.01)

        def text_cls(self, crops: list[_DimImg]) -> tuple[list[_DimImg], list[list[Any]], float]:
            return (crops, [["0", 0.99] for _ in crops], 0.005)

    fake_torch = types.ModuleType("torch")
    fake_torch.inference_mode = contextlib.nullcontext  # type: ignore[attr-defined]
    fake_torch.cuda = types.SimpleNamespace(is_available=lambda: False, empty_cache=lambda: None)  # type: ignore[attr-defined]
    fake_torch.backends = types.SimpleNamespace(cuda=types.SimpleNamespace(enable_flash_sdp=lambda _f: None))  # type: ignore[attr-defined]
    fake_rapid = types.ModuleType("rapidocr_onnxruntime")
    fake_rapid.RapidOCR = _CornerRapid  # type: ignore[attr-defined]
    fake_vietocr = types.ModuleType("vietocr")
    fake_vietocr_tool = types.ModuleType("vietocr.tool")
    fake_vietocr_cfg = types.ModuleType("vietocr.tool.config")
    fake_vietocr_cfg.Cfg = types.SimpleNamespace()  # type: ignore[attr-defined]
    fake_vietocr_pred = types.ModuleType("vietocr.tool.predictor")
    fake_vietocr_pred.Predictor = _StubPredictor  # type: ignore[attr-defined]

    cache_dir = tmp_path / "ov_cache"
    models_dir = tmp_path / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    (models_dir / "vgg_transformer.pth").write_bytes(b"0" * 1_000_050)
    monkeypatch.setenv("VPDF_CACHE_DIR", str(cache_dir))

    for mod_name, mod_obj in (
        ("PIL", fake_pil),
        ("PIL.Image", fake_pil_image),
        ("numpy", fake_np),
        ("torch", fake_torch),
        ("rapidocr_onnxruntime", fake_rapid),
        ("vietocr", fake_vietocr),
        ("vietocr.tool", fake_vietocr_tool),
        ("vietocr.tool.config", fake_vietocr_cfg),
        ("vietocr.tool.predictor", fake_vietocr_pred),
    ):
        monkeypatch.setitem(sys.modules, mod_name, mod_obj)

    oversize_pdf = make_scanned_pdf(
        tmp_path / "worker_ov_1576x2050.pdf",
        page_texts=[["Trang khổ lớn kiểm tra scale_x/scale_y"]],
        page_size=(1576.0, 2050.0),
        dpi=72,
    )

    eng = worker._RealOpticalEngine(profile="accurate", device_pref="cpu", batch_size=8)
    with pymupdf.open(str(oversize_pdf)) as doc:
        lines, _conf, _flags = eng.ocr_page(doc[0], profile="accurate")

    assert len(seen_dims) == 1
    rw, rh = seen_dims[0]
    naive_px = (1576.0 * 280.0 / 72.0) * (2050.0 * 280.0 / 72.0)
    assert naive_px / (rw * rh) >= 3.0, f"Expected >= 3x fewer pixels, got {rw}x{rh}"

    # Verify exact (scale_x, scale_y) back-mapping to original 1576 x 2050 pt coordinates
    assert len(lines) == 1
    bx0, by0, bx1, by1 = lines[0]["bbox_pt"]
    assert abs(bx0 - 1576.0 * 0.25) <= 2.0
    assert abs(bx1 - 1576.0 * 0.75) <= 2.0
    assert abs(by0 - 2050.0 * 0.40) <= 2.0
    assert abs(by1 - 2050.0 * 0.45) <= 2.0


def test_us1_v120_bookwide_auto_promotion_heavy_sig_strip_and_resume_e2e(
    tmp_path: Path,
    isolated_vpdf_env: dict[str, Path],
) -> None:
    """T008 (FR-002, FR-003, SC-001): End-to-end default `run` (WITHOUT --force-ocr) on a
    34-page scanned book with systematically misaligned hidden prior-OCR (2 overflowing + 32
    in-bounds shifted pages):
    - Triggers --confirm-heavy gate (Exit 7) across all 34 promoted pages
    - Enforces /Sig gate (Exit 4) when digitally signed
    - Strips old hidden prior-OCR tokens from ALL 34 promoted pages (0 duplicate old tokens)
    - Persists routing_mode='corrupt_prior_ocr' in cache so resumed runs reuse completed OCR pages.
    """
    from conftest import _render_text_to_png_bytes, _write_unicode_lines

    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }

    pw, ph = 595.0, 842.0
    scan_png = _render_text_to_png_bytes(
        [
            (72.0, 90.0, "CHƯƠNG MẪU: NỘI DUNG QUÉT SÁCH THAM KHẢO", 14.0),
            (72.0, 120.0, "Văn bản tiếng Việt chuẩn dấu ắ ặ ể ỗ ự đ trên trang quét.", 12.0),
            (72.0, 148.0, "Nội dung bổ sung bảo đảm mật độ mực trên phần đầu trang.", 12.0),
        ],
        width=pw,
        height=ph,
        dpi=72,
    )

    book_34 = tmp_path / "misaligned_book_34p.pdf"
    with pymupdf.open() as doc:
        for idx in range(34):
            page = doc.new_page(width=pw, height=ph)
            page.insert_image(page.rect, stream=scan_png)
            if idx < 2:
                _write_unicode_lines(
                    page,
                    [
                        (72.0, 90.0, f"OLD_MISALIGNED_TOKEN_P{idx + 1}", 12.0),
                        (72.0, 1320.0, "OLD_OVERFLOW_LINE_OUTSIDE_FRAME", 12.0),
                    ],
                    render_mode=3,
                )
            else:
                _write_unicode_lines(
                    page,
                    [(72.0, 620.0, f"OLD_MISALIGNED_TOKEN_P{idx + 1} nằm lệch xuống lề dưới", 12.0)],
                    render_mode=3,
                )
        doc.save(str(book_34), garbage=4, deflate=True)

    # 1. Default run WITHOUT --force-ocr and WITHOUT --confirm-heavy -> Exit 7 (34 > 30 promoted pages!)
    r_heavy = _run_vpdf_cli(["run", "--pdf", str(book_34), "--format", "pdf"], env_extra=env)
    assert r_heavy.returncode == 7, f"expected 7, got {r_heavy.returncode}: {r_heavy.stdout}"
    err_heavy = json.loads(r_heavy.stdout)
    validate_against_schema(err_heavy, "CliErrorEnvelope")
    assert err_heavy["error_code"] == "HEAVY_OR_SETUP_CONSENT_REQUIRED"

    # 2. Signed misaligned book -> Exit 4 (/Sig gate preserved under auto-promotion)
    signed_mis = tmp_path / "signed_misaligned.pdf"
    with pymupdf.open() as doc:
        for idx in range(2):
            page = doc.new_page(width=pw, height=ph)
            page.insert_image(page.rect, stream=scan_png)
            _write_unicode_lines(
                page,
                [(72.0, 1300.0 if idx == 0 else 620.0, "OLD_SIGNED_MISALIGNED", 12.0)],
                render_mode=3,
            )
        cat = doc.pdf_catalog()
        sig_xref = doc.get_new_xref()
        doc.update_object(
            sig_xref,
            "<< /Type /Sig /Filter /Adobe.PPKLite /SubFilter /adbe.pkcs7.detached "
            "/ByteRange [0 100 200 300] /Contents <01020304> >>",
        )
        doc.xref_set_key(cat, "VpdfSigRef", f"{sig_xref} 0 R")
        signed_mis.write_bytes(doc.tobytes(garbage=0, deflate=True))

    r_sig = _run_vpdf_cli(["run", "--pdf", str(signed_mis), "--format", "pdf"], env_extra=env)
    assert r_sig.returncode == 4, f"expected 4, got {r_sig.returncode}: {r_sig.stdout}"
    validate_against_schema(json.loads(r_sig.stdout), "CliErrorEnvelope")

    # 3. Partial run on pages 1-15 WITHOUT --force-ocr (simulate interrupted run)
    r_part1 = _run_vpdf_cli(
        [
            "run",
            "--pdf",
            str(book_34),
            "--pages",
            "1-15",
            "--format",
            "pdf",
            "--out-pdf",
            str(tmp_path / "book_34_part1.pdf"),
        ],
        env_extra=env,
    )
    assert r_part1.returncode == 0, f"stderr={r_part1.stderr}\nstdout={r_part1.stdout}"
    rec1 = json.loads(r_part1.stdout)
    validate_against_schema(rec1, "VerificationReceipt")
    assert rec1["status"] == "PASS"
    assert rec1["newly_ocred_pages"] == 15
    assert rec1["cached_pages_reused"] == 0

    # Verify cache persisted routing_mode == 'corrupt_prior_ocr' for promoted in-bounds pages (e.g., p10)
    sha16 = cs.sha256_file(book_34)[:16]
    cdir = cs.get_doc_cache_dir(sha16, "balanced", create=False)
    for pnum in (1, 10, 15):
        entry = cs.load_page_cache_entry(cdir, pnum)
        assert entry is not None
        assert entry["routing_mode"] == "corrupt_prior_ocr"
        assert entry["legacy_encoding"] is None

    # 4. Full resumed run (WITHOUT --force-ocr, WITH --confirm-heavy): reuses 15 cached pages,
    #    OCRs remaining 19 pages, strips old misaligned tokens across ALL 34 pages!
    out_34 = tmp_path / "misaligned_book_34p_ocr.pdf"
    r_full = _run_vpdf_cli(
        [
            "run",
            "--pdf",
            str(book_34),
            "--format",
            "pdf",
            "--confirm-heavy",
            "--out-pdf",
            str(out_34),
        ],
        env_extra=env,
    )
    assert r_full.returncode == 0, f"stderr={r_full.stderr}\nstdout={r_full.stdout}"
    rec_full = json.loads(r_full.stdout)
    validate_against_schema(rec_full, "VerificationReceipt")
    assert rec_full["status"] == "PASS"
    assert rec_full["cached_pages_reused"] == 15
    assert rec_full["newly_ocred_pages"] == 19
    assert rec_full["routing_counts"]["corrupt_prior_ocr"] == 34
    assert rec_full["alignment_audit"] is not None and rec_full["alignment_audit"]["passed"] is True

    with pymupdf.open(str(out_34)) as odoc:
        assert odoc.page_count == 34
        for idx in range(34):
            txt = odoc[idx].get_text("text")
            assert "OLD_MISALIGNED_TOKEN" not in txt, f"Old hidden text survived on page {idx + 1}"
            assert "OLD_OVERFLOW_LINE" not in txt, f"Old overflow text survived on page {idx + 1}"
            assert f"CHƯƠNG {idx + 1}: NỘI DUNG NHẬN DẠNG TIẾNG VIỆT" in txt
            assert unicodedata.is_normalized("NFC", txt)


def test_us1_v130_cached_export_repairs_2col_indent_cmap_and_nhuy_zero_reocr(
    tmp_path: Path,
    isolated_vpdf_env: dict[str, Path],
) -> None:
    """T007 (FR-001, FR-002, FR-003, FR-004, FR-006): Cache-only `export` on a pre-cached
    2-column Vietnamese book with legacy unsorted column_index=0 lines, first-line indent
    ('Sinh thái:'), '﴾4‐5 đôi﴿', '﴾ánh số 765﴿', and 'nhuy' repairs BOTH PDF and Markdown
    deliverables with newly_ocred_pages == 0.
    """
    from conftest import _render_text_to_png_bytes

    pw, ph = 595.0, 842.0
    # Render dark text ink in both columns matching the cached boxes so ink-hit audit passes
    ink_spec = [
        (40.0, 130.0, "Gân bên (4-5 đôi) nhụy ngắn rõ", 11.0),
        (40.0, 146.0, "đài hình chuông. Hoa (Ảnh số 765).", 11.0),
        (54.0, 162.0, "Sinh thái: Cây Ma trá Wight mọc", 11.0),
        (40.0, 178.0, "ở núi cao 5-7mm; thoái hoá, chuỳ.", 11.0),
        (315.0, 130.0, "Cột phải bắt đầu sau cột trái hoàn", 11.0),
        (315.0, 146.0, "toàn với tỷ lệ 4,5 và 15-20mm.", 11.0),
    ]
    png = _render_text_to_png_bytes(ink_spec, width=pw, height=ph, dpi=120)
    src_pdf = tmp_path / "cached_2col_book.pdf"
    with pymupdf.open() as d:
        p = d.new_page(width=pw, height=ph)
        p.insert_image(p.rect, stream=png)
        d.save(str(src_pdf), garbage=4, deflate=True)

    sha16 = cs.sha256_file(src_pdf)[:16]
    cdir = cs.get_doc_cache_dir(sha16, "accurate", create=True)
    # Seed legacy v1.2.0 cache entry with unsorted column_index=0, CMap leaks, double spaces, nhuy, (ánh số)
    legacy_lines = [
        {"bbox_pt": [40.0, 120.0, 275.0, 132.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "Gân bên  ﴾4‐5 đôi﴿  nhuy ngắn rõ", "confidence": 0.96, "column_index": 0},
        {"bbox_pt": [315.0, 120.0, 545.0, 132.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "Cột phải  bắt đầu sau cột trái hoàn", "confidence": 0.96, "column_index": 0},
        {"bbox_pt": [40.0, 136.0, 272.0, 148.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "đài hình chuông. hoa ﴾ánh số 765﴿.", "confidence": 0.96, "column_index": 0},
        {"bbox_pt": [315.0, 136.0, 540.0, 148.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "toàn với tỷ lệ 4,5 và 15-20mm.", "confidence": 0.96, "column_index": 0},
        {"bbox_pt": [54.0, 152.0, 275.0, 164.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "Sinh thái: Cây Ma trá Wight mọc", "confidence": 0.96, "column_index": 0},
        {"bbox_pt": [40.0, 168.0, 260.0, 180.0], "quad_pt": None, "angle_deg": 0.0, "text_nfc": "ở núi cao 5-7mm ; thoái hoá , chuỳ.", "confidence": 0.96, "column_index": 0},
    ]
    cs.save_page_cache_entry(
        cdir,
        {
            "schema_version": "1.0",
            "doc_sha256_16": sha16,
            "profile": "accurate",
            "page_num": 1,
            "routing_mode": "scanned_image",
            "legacy_encoding": None,
            "width_pt": pw,
            "height_pt": ph,
            "rotation_deg": 0,
            "is_2up_spread": False,
            "lines": legacy_lines,
            "mean_confidence": 0.96,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        },
    )

    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }
    res = _run_vpdf_cli(
        ["export", "--pdf", str(src_pdf), "--format", "both", "--profile", "accurate"],
        env_extra=env,
    )
    assert res.returncode == 0, f"stderr={res.stderr}\nstdout={res.stdout}"
    receipt = json.loads(res.stdout)
    validate_against_schema(receipt, "VerificationReceipt")
    assert receipt["status"] == "PASS"
    assert receipt["newly_ocred_pages"] == 0
    assert receipt["cached_pages_reused"] == 1
    assert receipt["tool_version"] == "1.3.0"

    out_pdf = tmp_path / "cached_2col_book_ocr.pdf"
    out_md = tmp_path / "cached_2col_book.md"
    assert out_pdf.is_file() and out_md.is_file()

    with pymupdf.open(str(out_pdf)) as doc:
        pdf_txt = doc[0].get_text("text")
        assert unicodedata.is_normalized("NFC", pdf_txt)
        assert "  " not in pdf_txt
        for leak in ("\ufd3e", "\ufd3f", "\u2010", "\u037e", "\u00a0"):
            assert leak not in pdf_txt
        assert "(4-5 đôi)" in pdf_txt
        assert "nhụy ngắn" in pdf_txt
        assert "(Ảnh số 765)." in pdf_txt
        assert "Ma trá Wight" in pdf_txt
        assert "5-7mm; thoái hoá, chuỳ." in pdf_txt
        assert pdf_txt.index("thoái hoá, chuỳ.") < pdf_txt.index("Cột phải bắt đầu")

    md_txt = out_md.read_text(encoding="utf-8")
    assert unicodedata.is_normalized("NFC", md_txt)
    assert "  " not in md_txt
    assert "(Ảnh số 765).\n\nSinh thái: Cây Ma trá Wight mọc ở núi cao 5-7mm; thoái hoá, chuỳ." in md_txt
    assert md_txt.index("thoái hoá, chuỳ.") < md_txt.index("Cột phải bắt đầu sau cột trái hoàn toàn với tỷ lệ 4,5 và 15-20mm.")


def test_us2_v130_worker_crop_padding_1024_width_and_column_cleaned_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T011 (FR-005, FR-006): Verify worker image_max_width == 1024, neighbor-clamped
    _compute_padded_crop_box() preserving unpadded bbox_pt/quad_pt, and column-ordered
    clean_ocr_line_text_vn() on saved PageCacheEntry items.
    """
    import contextlib
    import types

    # 1. Config image_max_width raised to 1024 for both profiles
    assert worker._build_builtin_vietocr_config("balanced")["dataset"]["image_max_width"] == 1024
    assert worker._build_builtin_vietocr_config("accurate")["dataset"]["image_max_width"] == 1024

    # 2. Neighbor-clamped crop padding helper checks
    boxes_upright = [
        (100, 100, 400, 130),  # box_h = 30 -> ideal pad_y=5, pad_x=4; gap below to idx 1 is 4 px -> clamp bot <= 1
        (100, 134, 400, 164),  # gap above to idx 0 is 4 px -> clamp top <= 1; no box below -> full bot pad 5
        (500, 131, 800, 161),  # non-overlapping right column -> MUST NOT clamp idx 0 or idx 1!
        (100, 2, 400, 22),     # near top image border -> clamped to >= 0
    ]
    p0 = worker._compute_padded_crop_box(0, boxes_upright, 1000, 1200)
    p1 = worker._compute_padded_crop_box(1, boxes_upright, 1000, 1200)
    p3 = worker._compute_padded_crop_box(3, boxes_upright, 1000, 1200)
    assert p0 == (96, 95, 404, 131), f"Unexpected padded box 0: {p0}"
    assert p1 == (96, 133, 404, 169), f"Unexpected padded box 1: {p1}"
    assert p0[3] < p1[1], "Neighbor-clamped crops must not bleed into each other"
    assert p3[1] == 0 and p3[0] == 97 and p3[2] == 403 and p3[3] == 26

    # Vertically slightly-overlapping X-overlapping neighbor boxes must clamp touching pad to 0
    # while keeping full outward vertical padding and horizontal padding intact (T023)
    overlap_boxes = [
        (100, 100, 400, 126),  # box_h = 26 -> ideal pad_y=5, pad_x=3; bottom overlaps idx 1 -> pad_y_bot == 0
        (100, 125, 400, 151),  # box_h = 26 -> ideal pad_y=5, pad_x=3; top overlaps idx 0 -> pad_y_top == 0
        (500, 110, 800, 140),  # non-X-overlapping column -> MUST NOT clamp idx 0 or idx 1
    ]
    ov_upper = worker._compute_padded_crop_box(0, overlap_boxes, 1000, 1200)
    ov_lower = worker._compute_padded_crop_box(1, overlap_boxes, 1000, 1200)
    assert ov_upper == (97, 95, 403, 126), f"Upper overlapping box must clamp pad_y_bot=0: {ov_upper}"
    assert ov_lower == (97, 125, 403, 156), f"Lower overlapping box must clamp pad_y_top=0: {ov_lower}"
    assert ov_upper[1] < 100 and ov_upper[3] == 126
    assert ov_lower[1] == 125 and ov_lower[3] > 151

    # 3. End-to-end _RealOpticalEngine.ocr_page() on 2-column page verifies padded recognition crop,
    #    unpadded bbox_pt/quad_pt, clean_ocr_line_text_vn(), and persisted column_index ordering!
    recorded_crops: list[tuple[int, int, int, int]] = []

    class _TrackImg:
        def __init__(self, width: int, height: int, box: tuple[int, int, int, int] | None = None) -> None:
            self.width = int(width)
            self.height = int(height)
            self.box = box

        def crop(self, box: tuple[int, int, int, int]) -> "_TrackImg":
            recorded_crops.append(box)
            return _TrackImg(max(1, box[2] - box[0]), max(1, box[3] - box[1]), box=box)

        def rotate(self, _angle: float, expand: bool = True, fillcolor: Any = None) -> "_TrackImg":
            return _TrackImg(self.width, self.height, box=self.box)

    fake_pil = types.ModuleType("PIL")
    fake_pil_image = types.ModuleType("PIL.Image")
    fake_pil_image.frombytes = lambda _m, sz, _s: _TrackImg(sz[0], sz[1])  # type: ignore[attr-defined]
    fake_pil.Image = fake_pil_image  # type: ignore[attr-defined]
    fake_np = types.ModuleType("numpy")
    fake_np.array = lambda img: img  # type: ignore[attr-defined]

    class _StubModel:
        def float(self) -> "_StubModel":
            return self

        def to(self, _dev: str) -> "_StubModel":
            return self

    class _StubPredictor:
        def __init__(self, cfg: Any) -> None:
            self.config = cfg
            self.device = cfg["device"]
            self.model = _StubModel()

        def predict_batch(self, crops: list[_TrackImg], return_prob: bool = True) -> tuple[list[str], list[float]]:
            texts: list[str] = []
            for c in crops:
                assert c.box is not None
                bx0, by0, _bx1, _by1 = c.box
                is_left = bx0 < 500
                is_top = by0 < 480
                if is_left and is_top:
                    texts.append("Gân bên  ﴾4‐5 đôi﴿  nhuy ngắn")
                elif is_left and not is_top:
                    texts.append("Xem ﴾ánh số 765﴿ . hoa màu trắng")
                elif not is_left and is_top:
                    texts.append("Cột phải dòng một Ma trá Wight")
                else:
                    texts.append("Cột phải dòng hai thoái hoá chuỳ")
            return (texts, [0.96] * len(crops))

    class _TwoColRapid:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __call__(self, img: _TrackImg, **_kw: Any) -> tuple[list[Any], float]:
            # Interleaved 2-column boxes (left [0.08..0.44], right [0.54..0.90]) with clear vertical spacing
            w, h = float(img.width), float(img.height)
            return (
                [
                    [[w * 0.08, h * 0.20], [w * 0.44, h * 0.20], [w * 0.44, h * 0.22], [w * 0.08, h * 0.22]],
                    [[w * 0.54, h * 0.20], [w * 0.90, h * 0.20], [w * 0.90, h * 0.22], [w * 0.54, h * 0.22]],
                    [[w * 0.08, h * 0.26], [w * 0.44, h * 0.26], [w * 0.44, h * 0.28], [w * 0.08, h * 0.28]],
                    [[w * 0.54, h * 0.26], [w * 0.90, h * 0.26], [w * 0.90, h * 0.28], [w * 0.54, h * 0.28]],
                ],
                0.01,
            )

        def text_cls(self, crops: list[_TrackImg]) -> tuple[list[_TrackImg], list[list[Any]], float]:
            return (crops, [["0", 0.99] for _ in crops], 0.005)

    fake_torch = types.ModuleType("torch")
    fake_torch.inference_mode = contextlib.nullcontext  # type: ignore[attr-defined]
    fake_torch.cuda = types.SimpleNamespace(is_available=lambda: False, empty_cache=lambda: None)  # type: ignore[attr-defined]
    fake_torch.backends = types.SimpleNamespace(cuda=types.SimpleNamespace(enable_flash_sdp=lambda _f: None))  # type: ignore[attr-defined]
    fake_rapid = types.ModuleType("rapidocr_onnxruntime")
    fake_rapid.RapidOCR = _TwoColRapid  # type: ignore[attr-defined]
    fake_vietocr = types.ModuleType("vietocr")
    fake_vietocr_tool = types.ModuleType("vietocr.tool")
    fake_vietocr_cfg = types.ModuleType("vietocr.tool.config")
    fake_vietocr_cfg.Cfg = types.SimpleNamespace()  # type: ignore[attr-defined]
    fake_vietocr_pred = types.ModuleType("vietocr.tool.predictor")
    fake_vietocr_pred.Predictor = _StubPredictor  # type: ignore[attr-defined]

    cache_dir = tmp_path / "us2_cache"
    models_dir = tmp_path / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    (models_dir / "vgg_seq2seq.pth").write_bytes(b"0" * 1_000_050)
    monkeypatch.setenv("VPDF_CACHE_DIR", str(cache_dir))

    for mod_name, mod_obj in (
        ("PIL", fake_pil),
        ("PIL.Image", fake_pil_image),
        ("numpy", fake_np),
        ("torch", fake_torch),
        ("rapidocr_onnxruntime", fake_rapid),
        ("vietocr", fake_vietocr),
        ("vietocr.tool", fake_vietocr_tool),
        ("vietocr.tool.config", fake_vietocr_cfg),
        ("vietocr.tool.predictor", fake_vietocr_pred),
    ):
        monkeypatch.setitem(sys.modules, mod_name, mod_obj)

    scan_pdf = make_scanned_pdf(tmp_path / "us2_2col_worker.pdf", page_texts=[["Trang 2 cột worker"]], dpi=150)
    monkeypatch.setenv("VPDF_OCR_MOCK_BACKEND", "0")
    summary = worker.process_pages(
        pdf_path=scan_pdf,
        pages=[1],
        profile="balanced",
        cache_dir=cache_dir,
        device="cpu",
        batch_size=8,
    )
    assert summary["status"] == "OK"
    entry = cs.load_page_cache_entry(cache_dir, 1)
    assert entry is not None
    validate_against_schema(entry, "PageCacheEntry")

    lines = entry["lines"]
    assert len(lines) == 4
    # Persisted reading order: Column 1 (left) first, then Column 2 (right)!
    assert [ln["column_index"] for ln in lines] == [1, 1, 2, 2]
    assert lines[0]["text_nfc"] == "Gân bên (4-5 đôi) nhụy ngắn"
    assert lines[1]["text_nfc"] == "Xem (Ảnh số 765). Hoa màu trắng"
    assert lines[2]["text_nfc"] == "Cột phải dòng một Ma trá Wight"
    assert lines[3]["text_nfc"] == "Cột phải dòng hai thoái hoá chuỳ"

    # Unpadded bbox_pt must stay at exact 0.20..0.22 of 842 pt (height ~16.84 pt, NOT padded!)
    assert abs(lines[0]["bbox_pt"][1] - 842.0 * 0.20) <= 1.0
    assert abs(lines[0]["bbox_pt"][3] - 842.0 * 0.22) <= 1.0
    # Recognition crops MUST have been padded beyond unpadded height (~2% of rendered height)
    # Last 4 crops in recorded_crops are the VietOCR recognition crops (first 4 were orientation samples)
    rec_crops = recorded_crops[-4:]
    assert all((c[3] - c[1]) > int(round((842.0 * 173.0 / 72.0) * 0.02)) + 4 for c in rec_crops)


def test_t024_non_ocr_cache_entries_persist_two_column_order(
    tmp_path: Path,
    isolated_vpdf_env: dict[str, Path],
) -> None:
    """T024 (FR-001): _populate_non_ocr_cache_entries() MUST apply vn.assign_columns_and_order()
    on non-blank clean_unicode and legacy_vn pages before saving PageCacheEntry JSON to disk,
    persisting accurate column_index (0/1/2) and strict reading order (0 -> Column 1 -> Column 2).
    """
    from conftest import _write_unicode_lines

    pw, ph = 595.0, 842.0
    src_pdf = tmp_path / "non_ocr_two_col.pdf"
    doc = pymupdf.open()

    # Page 1: 2-column clean_unicode page written in interleaved left/right order,
    # with a full-width top header (in top 12% chrome band) written LAST to prove reordering.
    p1 = doc.new_page(width=pw, height=ph)
    clean_interleaved = [
        (45.0, 160.0, "Cột trái dòng 1 văn bản", 11.0),
        (325.0, 160.0, "Cột phải dòng 1 văn bản", 11.0),
        (45.0, 185.0, "Cột trái dòng 2 tiếp nối", 11.0),
        (325.0, 185.0, "Cột phải dòng 2 tiếp nối", 11.0),
        (45.0, 210.0, "Cột trái dòng 3 giải thích", 11.0),
        (325.0, 210.0, "Cột phải dòng 3 giải thích", 11.0),
        (45.0, 235.0, "Cột trái dòng 4 kết thúc", 11.0),
        (325.0, 235.0, "Cột phải dòng 4 kết thúc", 11.0),
        (70.0, 68.0, "CHƯƠNG 1: TÀI LIỆU HAI CỘT CHUẨN UNICODE NFC TIẾNG VIỆT", 12.0),
    ]
    for item in clean_interleaved:
        _write_unicode_lines(p1, [item])

    # Page 2: 2-column legacy_vn (TCVN3 /.VnTime) page written in interleaved left/right order,
    # with a full-width top header written LAST.
    p2 = doc.new_page(width=pw, height=ph)
    legacy_interleaved = [
        (45.0, 160.0, "C\xe9t tr\xb8i d\xdfng 1 b\xb8o c\xb8o"),
        (325.0, 160.0, "C\xe9t ph\xb6i d\xdfng 1 n\xe9i dung"),
        (45.0, 185.0, "C\xe9t tr\xb8i d\xdfng 2 t\xe6ng h\xee\x70"),
        (325.0, 185.0, "C\xe9t ph\xb6i d\xdfng 2 gi\xb8o tr\xd7nh"),
        (45.0, 210.0, "C\xe9t tr\xb8i d\xdfng 3 \xae\xb8nh gi\xb8"),
        (325.0, 210.0, "C\xe9t ph\xb6i d\xdfng 3 nguy\xaan t\xbe\x63"),
        (45.0, 235.0, "C\xe9t tr\xb8i d\xdfng 4 ti\xd5ng Vi\xd6t"),
        (325.0, 235.0, "C\xe9t ph\xb6i d\xdfng 4 d\xf7 li\xd6u"),
        (70.0, 68.0, "B\xb8o c\xb8o t\xe6ng h\xee\x70 c\xac s\xeb \xae\xb8nh gi\xb8 gi\xb8o tr\xd7nh ti\xd5ng Vi\xd6t hai c\xe9t"),
    ]
    for x, y, raw_tcvn3 in legacy_interleaved:
        p2.insert_text((x, y), raw_tcvn3, fontname="helv", fontsize=11.0)
    for f_info in p2.get_fonts(full=True):
        doc.xref_set_key(f_info[0], "BaseFont", "/.VnTime")

    doc.save(str(src_pdf), garbage=4, deflate=True)
    doc.close()

    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }
    res = _run_vpdf_cli(["run", "--pdf", str(src_pdf), "--format", "md"], env_extra=env)
    assert res.returncode == 0, f"stderr={res.stderr}\nstdout={res.stdout}"
    receipt = json.loads(res.stdout)
    validate_against_schema(receipt, "VerificationReceipt")
    assert receipt["status"] == "PASS"
    assert receipt["newly_ocred_pages"] == 0
    assert receipt["routing_counts"]["clean_unicode"] == 1
    assert receipt["routing_counts"]["legacy_vn"] == 1

    sha16 = cs.sha256_file(src_pdf)[:16]
    cdir = isolated_vpdf_env["cache_dir"] / f"{sha16}_balanced"

    # Verify Page 1 (clean_unicode) persisted PageCacheEntry JSON
    entry1 = cs.load_page_cache_entry(cdir, 1)
    assert entry1 is not None
    validate_against_schema(entry1, "PageCacheEntry")
    assert entry1["routing_mode"] == "clean_unicode"
    lines1 = entry1["lines"]
    assert [ln["column_index"] for ln in lines1] == [0, 1, 1, 1, 1, 2, 2, 2, 2], (
        f"Expected persisted column_index [0, 1..1, 2..2], got {[ln['column_index'] for ln in lines1]}"
    )
    texts1 = [ln["text_nfc"] for ln in lines1]
    assert texts1 == [
        "CHƯƠNG 1: TÀI LIỆU HAI CỘT CHUẨN UNICODE NFC TIẾNG VIỆT",
        "Cột trái dòng 1 văn bản",
        "Cột trái dòng 2 tiếp nối",
        "Cột trái dòng 3 giải thích",
        "Cột trái dòng 4 kết thúc",
        "Cột phải dòng 1 văn bản",
        "Cột phải dòng 2 tiếp nối",
        "Cột phải dòng 3 giải thích",
        "Cột phải dòng 4 kết thúc",
    ]

    # Verify Page 2 (legacy_vn TCVN3) persisted PageCacheEntry JSON
    entry2 = cs.load_page_cache_entry(cdir, 2)
    assert entry2 is not None
    validate_against_schema(entry2, "PageCacheEntry")
    assert entry2["routing_mode"] == "legacy_vn"
    assert entry2["legacy_encoding"] == "TCVN3"
    lines2 = entry2["lines"]
    assert [ln["column_index"] for ln in lines2] == [0, 1, 1, 1, 1, 2, 2, 2, 2], (
        f"Expected persisted legacy column_index [0, 1..1, 2..2], got {[ln['column_index'] for ln in lines2]}"
    )
    texts2 = [ln["text_nfc"] for ln in lines2]
    assert texts2 == [
        "Báo cáo tổng hợp cơ sở đánh giá giáo trình tiếng Việt hai cột",
        "Cột trái dòng 1 báo cáo",
        "Cột trái dòng 2 tổng hợp",
        "Cột trái dòng 3 đánh giá",
        "Cột trái dòng 4 tiếng Việt",
        "Cột phải dòng 1 nội dung",
        "Cột phải dòng 2 giáo trình",
        "Cột phải dòng 3 nguyên tắc",
        "Cột phải dòng 4 dữ liệu",
    ]






