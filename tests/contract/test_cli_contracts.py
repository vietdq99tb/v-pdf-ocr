"""Contract tests for storage isolation, exit codes, JSON schemas, and CLI gates (T006, extended in T011 & T025)."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

import pymupdf
import pytest

import _cache_store as cs
import vpdf_ocr
from conftest import (
    REPO_ROOT,
    make_clean_unicode_pdf,
    make_scanned_pdf,
    validate_against_schema,
)


def _run_cli(args: list[str], env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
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


def test_exit_code_constants_match_contract() -> None:
    assert cs.EXIT_OK == 0
    assert cs.EXIT_INVALID_INPUT == 2
    assert cs.EXIT_AUTH_OR_PERMISSION_BLOCKED == 3
    assert cs.EXIT_SIGNATURE_CONSENT_REQUIRED == 4
    assert cs.EXIT_FILE_LOCKED == 5
    assert cs.EXIT_VERIFICATION_FAILED == 6
    assert cs.EXIT_HEAVY_OR_SETUP_CONSENT_REQUIRED == 7


def test_error_envelope_conforms_to_schema() -> None:
    for code in (2, 3, 4, 5, 7):
        env = cs.make_error_envelope(f"ERR_{code}", code, "Thông báo lỗi tiếng Việt", {"k": code})
        validate_against_schema(env, "CliErrorEnvelope")


def test_atomic_json_write_utf8_no_bom_lf(tmp_path: Path) -> None:
    target = tmp_path / "Thư mục [Skill]" / "page_0001.json"
    payload = {"text": "Tiếng Việt chuẩn NFC: ắ ặ ể ỗ ự đ\nDòng 2"}
    written = cs.atomic_write_json(target, payload)
    assert written >= 1
    raw = target.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" not in raw
    assert cs.read_json_utf8(target) == payload


def test_page_cache_entry_persistence_separate_from_temp(
    isolated_vpdf_env: dict[str, Path],
) -> None:
    sha16 = "0123456789abcdef"
    sha8 = sha16[:8]
    cache_dir = cs.get_doc_cache_dir(sha16, "balanced")
    session_dir = cs.get_session_dir(sha8)
    assert cache_dir != session_dir
    assert str(isolated_vpdf_env["cache_dir"]) in str(cache_dir)
    assert str(isolated_vpdf_env["temp_dir"]) in str(session_dir)

    entry = {
        "schema_version": "1.0",
        "doc_sha256_16": sha16,
        "profile": "balanced",
        "page_num": 1,
        "routing_mode": "scanned_image",
        "legacy_encoding": None,
        "width_pt": 595.0,
        "height_pt": 842.0,
        "rotation_deg": 0,
        "is_2up_spread": False,
        "lines": [
            {
                "bbox_pt": [72.0, 80.0, 400.0, 96.0],
                "quad_pt": None,
                "angle_deg": 0.0,
                "text_nfc": "Tiếng Việt chuẩn NFC: ắ ặ ể ỗ ự đ",
                "confidence": 0.97,
                "column_index": 0,
            }
        ],
        "mean_confidence": 0.97,
        "complexity_flags": [],
        "vision_override": None,
        "updated_at_utc": cs.utc_now_iso(),
    }
    validate_against_schema(entry, "PageCacheEntry")
    saved = cs.save_page_cache_entry(cache_dir, entry)
    assert saved.name == "page_0001.json"

    loaded = cs.load_page_cache_entry(cache_dir, 1)
    assert loaded == entry
    assert cs.list_cached_pages(cache_dir, sha16, "balanced") == {1}

    # Cleaning %TEMP% session MUST NOT touch persistent %LOCALAPPDATA% cache
    (session_dir / "probe.json").write_text("{}", encoding="utf-8")
    assert cs.cleanup_session_temp(sha8) is True
    assert not session_dir.exists()
    assert cs.load_page_cache_entry(cache_dir, 1) == entry


def test_temp_session_pruning_policy(isolated_vpdf_env: dict[str, Path]) -> None:
    assert cs.TempSessionStorePolicy.MAX_RETAINED_SESSIONS == 20
    assert cs.TempSessionStorePolicy.SESSION_TTL_SECONDS == 14 * 86400
    assert cs.TempSessionStorePolicy.ABANDONED_JOB_GRACE_SECONDS == 3600

    temp_root = cs.get_temp_root()
    now = time.time()

    # 1. Create 23 recent <sha256_8> session dirs with staggered mtimes
    for i in range(23):
        d = temp_root / f"aaaa{i:04x}"
        d.mkdir(parents=True, exist_ok=True)
        ts = now - (23 - i) * 60
        os.utime(d, (ts, ts))

    # 2. Create 1 expired (>14 days) session dir
    expired = temp_root / "deadbeef"
    expired.mkdir(parents=True, exist_ok=True)
    old_ts = now - (15 * 86400)
    os.utime(expired, (old_ts, old_ts))

    # 3. Create 1 abandoned job_* dir (>1 hour), 1 active job_* dir (<1 hour),
    # plus 1 abandoned top-level job_* file (>1 hour) and 1 active top-level job_* file (<1 hour)
    abandoned_job = temp_root / "job_20260101000000"
    abandoned_job.mkdir(parents=True, exist_ok=True)
    os.utime(abandoned_job, (now - 7200, now - 7200))

    active_job = temp_root / "job_20261227120000"
    active_job.mkdir(parents=True, exist_ok=True)
    os.utime(active_job, (now - 300, now - 300))

    abandoned_job_file = temp_root / "job_20260101000000_probe.json"
    abandoned_job_file.write_text("{}", encoding="utf-8")
    os.utime(abandoned_job_file, (now - 7200, now - 7200))

    active_job_file = temp_root / "job_20261227120000_probe.json"
    active_job_file.write_text("{}", encoding="utf-8")
    os.utime(active_job_file, (now - 300, now - 300))

    stats = cs.prune_temp_sessions(now_ts=now)
    assert not expired.exists()
    assert not abandoned_job.exists()
    assert active_job.exists()
    assert not abandoned_job_file.exists()
    assert active_job_file.exists()
    remaining_sha_dirs = [p for p in temp_root.iterdir() if p.is_dir() and not p.name.startswith("job_")]
    assert len(remaining_sha_dirs) == 20
    assert stats["pruned_sessions"] >= 4
    assert stats["pruned_jobs"] == 2

    # Verify SKILL.md uses nested job_<timestamp>\probe.json directory (T041)
    skill_md = (REPO_ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert r"job_$(Get-Date -Format 'yyyyMMddHHmmss')\probe.json" in skill_md
    assert r"job_$(Get-Date -Format 'yyyyMMddHHmmss')_probe.json" not in skill_md


def test_cli_probe_and_invalid_input_exit_2(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path]
) -> None:
    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }
    # Missing file -> Exit 2
    missing = _run_cli(["probe", "--pdf", str(tmp_path / "missing.pdf")], env_extra=env)
    assert missing.returncode == 2
    validate_against_schema(json.loads(missing.stdout), "CliErrorEnvelope")

    # Non-PDF file -> Exit 2
    not_pdf = tmp_path / "fake.pdf"
    not_pdf.write_text("not a pdf", encoding="utf-8")
    bad = _run_cli(["probe", "--pdf", str(not_pdf)], env_extra=env)
    assert bad.returncode == 2
    validate_against_schema(json.loads(bad.stdout), "CliErrorEnvelope")

    # Valid PDF -> Exit 0 + ProbeReport schema
    valid_pdf = make_clean_unicode_pdf(tmp_path / "valid.pdf")
    out_probe = isolated_vpdf_env["temp_dir"] / "probe_out.json"
    ok = _run_cli(["probe", "--pdf", str(valid_pdf), "--out", str(out_probe)], env_extra=env)
    assert ok.returncode == 0, ok.stderr
    report = json.loads(ok.stdout)
    validate_against_schema(report, "ProbeReport")
    assert out_probe.is_file()


def test_cli_run_heavy_gate_exit_7_for_models_unready_and_over_30_pages(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path]
) -> None:
    short_scan = make_scanned_pdf(
        tmp_path / "short_scan.pdf",
        page_texts=[["Trang 1 tiếng Việt"], ["Trang 2 tiếng Việt"]],
        dpi=72,
    )
    # Models not ready -> Exit 7
    env_unready = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
        "VPDF_MOCK_MODELS_READY": "0",
    }
    res_setup = _run_cli(["run", "--pdf", str(short_scan), "--format", "pdf"], env_extra=env_unready)
    assert res_setup.returncode == 7
    env_payload = json.loads(res_setup.stdout)
    validate_against_schema(env_payload, "CliErrorEnvelope")
    assert env_payload["error_code"] == "HEAVY_OR_SETUP_CONSENT_REQUIRED"


def test_verifier_and_cli_verify_detect_pass_and_fail_exit_6(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path]
) -> None:
    import _verifier as verifier

    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }
    src = make_scanned_pdf(
        tmp_path / "verify_src.pdf",
        page_texts=[["Trang 1 văn bản"], ["Trang 2 văn bản"]],
        dpi=72,
    )
    run_res = _run_cli(["run", "--pdf", str(src), "--format", "pdf"], env_extra=env)
    assert run_res.returncode == 0, run_res.stderr
    out_pdf = tmp_path / "verify_src_ocr.pdf"

    # CLI verify PASS
    ver_ok = _run_cli(
        ["verify", "--source-pdf", str(src), "--output-pdf", str(out_pdf)],
        env_extra=env,
    )
    assert ver_ok.returncode == 0, ver_ok.stderr
    receipt_ok = json.loads(ver_ok.stdout)
    validate_against_schema(receipt_ok, "VerificationReceipt")
    assert receipt_ok["status"] == "PASS"

    # Corrupt output by deleting a page -> MUST return Exit 6 + status FAIL
    bad_pdf = tmp_path / "truncated_ocr.pdf"
    with pymupdf.open(str(out_pdf)) as doc:
        doc.delete_page(1)
        doc.save(str(bad_pdf))

    ver_fail = _run_cli(
        ["verify", "--source-pdf", str(src), "--output-pdf", str(bad_pdf)],
        env_extra=env,
    )
    assert ver_fail.returncode == 6
    receipt_fail = json.loads(ver_fail.stdout)
    validate_against_schema(receipt_fail, "VerificationReceipt")
    assert receipt_fail["status"] == "FAIL"
    assert receipt_fail["exit_code"] == 6
    assert receipt_fail["zero_silent_drops"] is False
    assert len(receipt_fail["errors"]) >= 1

    # Also test NFD text file detection directly in _verifier
    bad_md = tmp_path / "nfd_broken.md"
    bad_md.write_text(unicodedata.normalize("NFD", "Tiếng Việt bị NFD\n"), encoding="utf-8")
    receipt_nfd = verifier.verify_outputs(
        source_pdf=src,
        output_texts=[("md", bad_md)],
        profile="balanced",
        clean_temp_on_pass=False,
    )
    validate_against_schema(receipt_nfd, "VerificationReceipt")
    assert receipt_nfd["status"] == "FAIL"
    assert receipt_nfd["nfc_clean"] is False


def test_us4_signature_exit_4_ban_in_place_and_allow_signed_copy(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path]
) -> None:
    from conftest import make_signed_pdf

    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }
    signed = make_signed_pdf(tmp_path / "hopdong_kyso.pdf", layer="all")
    orig_sha = cs.sha256_file(signed)

    # 1. Default run without --allow-signed-copy -> Exit 4
    r_block = _run_cli(["run", "--pdf", str(signed), "--format", "pdf"], env_extra=env)
    assert r_block.returncode == 4
    validate_against_schema(json.loads(r_block.stdout), "CliErrorEnvelope")
    assert cs.sha256_file(signed) == orig_sha

    # 2. --in-place on signed PDF MUST be permanently forbidden EVEN WITH --allow-signed-copy!
    r_inplace = _run_cli(
        ["run", "--pdf", str(signed), "--format", "pdf", "--in-place", "--allow-signed-copy"],
        env_extra=env,
    )
    assert r_inplace.returncode == 4
    env_err = json.loads(r_inplace.stdout)
    validate_against_schema(env_err, "CliErrorEnvelope")
    assert env_err["error_code"] == "SIGNATURE_IN_PLACE_FORBIDDEN"
    assert cs.sha256_file(signed) == orig_sha

    # 3. Derivative copy with --allow-signed-copy succeeds and preserves original byte-for-byte
    r_copy = _run_cli(
        ["run", "--pdf", str(signed), "--format", "pdf", "--allow-signed-copy"],
        env_extra=env,
    )
    assert r_copy.returncode == 0, r_copy.stderr
    receipt = json.loads(r_copy.stdout)
    validate_against_schema(receipt, "VerificationReceipt")
    assert receipt["status"] == "PASS"
    assert receipt["source_untouched"] is True
    assert cs.sha256_file(signed) == orig_sha
    assert (tmp_path / "hopdong_kyso_ocr.pdf").is_file()


def test_us4_encrypted_password_env_exit_3_and_zero_secret_leakage(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path]
) -> None:
    from conftest import make_encrypted_pdf

    secret = "BiMatTuyetDoi_98765!"
    enc_pdf = make_encrypted_pdf(
        tmp_path / "baomat.pdf", user_pw=secret, allow_modify=False
    )
    base_env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }

    # Missing password -> Exit 3
    r_nopw = _run_cli(["run", "--pdf", str(enc_pdf), "--format", "pdf"], env_extra=base_env)
    assert r_nopw.returncode == 3
    validate_against_schema(json.loads(r_nopw.stdout), "CliErrorEnvelope")

    # Correct password without --allow-unlock-copy on modify-restricted PDF -> Exit 3
    pw_env = {**base_env, "VPDF_PASSWORD": secret}
    r_nomod = _run_cli(
        ["run", "--pdf", str(enc_pdf), "--format", "pdf", "--password-env", "VPDF_PASSWORD"],
        env_extra=pw_env,
    )
    assert r_nomod.returncode == 3
    assert secret not in r_nomod.stdout and secret not in r_nomod.stderr

    # With --allow-unlock-copy -> succeeds and zero secret leakage across stdout/stderr/temp/cache
    r_ok = _run_cli(
        [
            "run",
            "--pdf",
            str(enc_pdf),
            "--format",
            "pdf",
            "--password-env",
            "VPDF_PASSWORD",
            "--allow-unlock-copy",
        ],
        env_extra=pw_env,
    )
    assert r_ok.returncode == 0, r_ok.stderr
    assert secret not in r_ok.stdout and secret not in r_ok.stderr
    for root_dir in (isolated_vpdf_env["temp_dir"], isolated_vpdf_env["cache_dir"]):
        for f in root_dir.rglob("*"):
            if f.is_file():
                assert secret not in f.read_text(encoding="utf-8", errors="ignore")


def _run_locked_cli_in_process(
    args: list[str],
    locked_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[int, str]:
    """Portable POSIX lock simulation: force os.replace onto locked_target to raise PermissionError."""
    orig_replace = os.replace
    target_resolved = locked_target.resolve()

    def _fake_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        if Path(dst).resolve() == target_resolved:
            raise PermissionError(13, "Permission denied", str(locked_target))
        orig_replace(src, dst)

    buf = io.StringIO()
    with monkeypatch.context() as mp:
        mp.setenv("VPDF_OCR_MOCK_BACKEND", "1")
        mp.setattr(os, "replace", _fake_replace)
        mp.setattr(sys, "stdout", buf)
        rc = vpdf_ocr.main(args)
    return rc, buf.getvalue()


def test_us4_winerror_32_locked_target_exit_5_preserves_existing_file(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }
    src = make_scanned_pdf(tmp_path / "locked_demo.pdf", page_texts=[["Trang khóa ghi"]], dpi=72)
    r1 = _run_cli(["run", "--pdf", str(src), "--format", "pdf"], env_extra=env)
    assert r1.returncode == 0
    out_pdf = tmp_path / "locked_demo_ocr.pdf"
    before_bytes = out_pdf.read_bytes()

    if sys.platform == "win32":
        # Hold open handle on Windows so os.replace raises WinError 32 / PermissionError
        with open(out_pdf, "rb"):
            r_lock = _run_cli(["export", "--pdf", str(src), "--format", "pdf"], env_extra=env)
        lock_rc, lock_stdout = r_lock.returncode, r_lock.stdout
    else:
        lock_rc, lock_stdout = _run_locked_cli_in_process(
            ["export", "--pdf", str(src), "--format", "pdf"],
            out_pdf,
            monkeypatch,
        )

    assert lock_rc == 5, f"expected 5, got {lock_rc}: {lock_stdout}"
    err_env = json.loads(lock_stdout)
    validate_against_schema(err_env, "CliErrorEnvelope")
    assert err_env["error_code"] == "FILE_LOCKED"
    assert out_pdf.read_bytes() == before_bytes
    assert not list(tmp_path.glob("*.tmp.pdf"))


def test_us4_unsigned_in_place_bak_swap_and_opt_in_deskew_split_2up(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path]
) -> None:
    from conftest import make_2up_spread_pdf

    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }

    # 1. Unsigned --in-place creates verified <stem>.bak.pdf backup & swaps atomically
    src = make_scanned_pdf(tmp_path / "inplace_doc.pdf", page_texts=[["Trang 1 tiếng Việt"]], dpi=72)
    orig_sha = cs.sha256_file(src)
    r_ip = _run_cli(["run", "--pdf", str(src), "--format", "pdf", "--in-place"], env_extra=env)
    assert r_ip.returncode == 0, r_ip.stderr
    rec_ip = json.loads(r_ip.stdout)
    validate_against_schema(rec_ip, "VerificationReceipt")
    assert rec_ip["status"] == "PASS"
    assert rec_ip["source_untouched"] is False
    bak = tmp_path / "inplace_doc.bak.pdf"
    assert bak.is_file()
    assert rec_ip["backup_path"] == str(bak.resolve())
    assert cs.sha256_file(bak) == orig_sha
    with pymupdf.open(str(src)) as d:
        assert "TIẾNG VIỆT" in d[0].get_text("text")

    # 2. Opt-in --deskew
    skew_src = make_scanned_pdf(tmp_path / "skew_doc.pdf", page_texts=[["Trang nghiêng"]], dpi=72)
    r_deskew = _run_cli(["run", "--pdf", str(skew_src), "--format", "pdf", "--deskew"], env_extra=env)
    assert r_deskew.returncode == 0, r_deskew.stderr
    rec_d = json.loads(r_deskew.stdout)
    validate_against_schema(rec_d, "VerificationReceipt")
    assert rec_d["outputs"][0]["geometry_mode"] == "deskew"
    assert rec_d["page_count_after"] == 1

    # 3. Opt-in --split-2up doubles 2 spreads -> 4 single pages
    spread2 = make_2up_spread_pdf(tmp_path / "spread2.pdf", num_spreads=2, as_scanned=True)
    r_split = _run_cli(["run", "--pdf", str(spread2), "--format", "pdf", "--split-2up"], env_extra=env)
    assert r_split.returncode == 0, r_split.stderr
    rec_s = json.loads(r_split.stdout)
    validate_against_schema(rec_s, "VerificationReceipt")
    assert rec_s["status"] == "PASS"
    assert rec_s["outputs"][0]["geometry_mode"] == "split_2up"
    assert rec_s["page_count_before"] == 2
    assert rec_s["page_count_after"] == 4


def test_t036_in_place_verification_failure_leaves_source_untouched(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """T036 (FR-016): --in-place MUST stage & verify BEFORE os.replace so Exit 6 leaves src_path byte-for-byte untouched."""
    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }
    src = make_scanned_pdf(tmp_path / "inplace_fail.pdf", page_texts=[["Trang kiểm định lỗi"]], dpi=72)
    orig_bytes = src.read_bytes()
    orig_sha = cs.sha256_file(src)

    # Pre-seed cache with a non-empty lines list whose only text is whitespace so staged PDF extracts empty text -> Exit 6 FAIL
    cdir = cs.get_doc_cache_dir(orig_sha[:16], "balanced", create=True)
    cs.save_page_cache_entry(
        cdir,
        {
            "schema_version": "1.0",
            "doc_sha256_16": orig_sha[:16],
            "profile": "balanced",
            "page_num": 1,
            "routing_mode": "scanned_image",
            "legacy_encoding": None,
            "width_pt": 595.0,
            "height_pt": 842.0,
            "rotation_deg": 0,
            "is_2up_spread": False,
            "lines": [
                {
                    "bbox_pt": [72.0, 80.0, 300.0, 96.0],
                    "quad_pt": None,
                    "angle_deg": 0.0,
                    "text_nfc": "   ",
                    "confidence": 0.9,
                    "column_index": 0,
                }
            ],
            "mean_confidence": 0.9,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        },
    )

    res = _run_cli(["export", "--pdf", str(src), "--format", "pdf", "--in-place"], env_extra=env)
    assert res.returncode == 6, f"expected 6, got {res.returncode}: {res.stdout}\n{res.stderr}"
    receipt = json.loads(res.stdout)
    validate_against_schema(receipt, "VerificationReceipt")
    assert receipt["status"] == "FAIL"
    assert receipt["exit_code"] == 6
    assert receipt["searchable_text_valid"] is False
    assert receipt["source_untouched"] is True
    assert receipt["temp_cleaned"] is False
    # Source PDF MUST stay byte-for-byte untouched and staged temp file MUST be cleaned
    assert src.read_bytes() == orig_bytes
    assert cs.sha256_file(src) == orig_sha
    assert not list(tmp_path.glob("*.tmp.pdf"))

    # Also verify WinError 32 lock during --in-place atomic swap returns Exit 5 with src untouched
    lock_src = make_scanned_pdf(tmp_path / "inplace_lock.pdf", page_texts=[["Trang khóa ghi in-place"]], dpi=72)
    lock_orig_bytes = lock_src.read_bytes()
    # Populate valid cache first via normal sibling run
    r_cache = _run_cli(["run", "--pdf", str(lock_src), "--format", "pdf"], env_extra=env)
    assert r_cache.returncode == 0
    if sys.platform == "win32":
        with open(lock_src, "rb"):
            r_lock = _run_cli(["export", "--pdf", str(lock_src), "--format", "pdf", "--in-place"], env_extra=env)
        ip_lock_rc, ip_lock_stdout = r_lock.returncode, r_lock.stdout
    else:
        ip_lock_rc, ip_lock_stdout = _run_locked_cli_in_process(
            ["export", "--pdf", str(lock_src), "--format", "pdf", "--in-place"],
            lock_src,
            monkeypatch,
        )
    assert ip_lock_rc == 5, f"expected 5, got {ip_lock_rc}: {ip_lock_stdout}"
    validate_against_schema(json.loads(ip_lock_stdout), "CliErrorEnvelope")
    assert lock_src.read_bytes() == lock_orig_bytes
    assert not list(tmp_path.glob("*.tmp.pdf"))


def test_t038_apply_vision_patch_strict_schema_and_profile_resolution(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path]
) -> None:
    """T038: Strict VisionPatchDocument validation (additionalProperties=false, profile enum, strict int page_num)
    and --profile default=None inheriting patch_doc['profile'] while rejecting explicit mismatch.
    """
    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }
    src = make_scanned_pdf(
        tmp_path / "vision_strict.pdf",
        page_texts=[["Trang 1 mẫu"], ["Trang 2 mẫu"]],
        dpi=72,
    )
    # Cache under 'accurate' profile (NOT 'balanced'!)
    r_run = _run_cli(["run", "--pdf", str(src), "--format", "md", "--profile", "accurate"], env_extra=env)
    assert r_run.returncode == 0, r_run.stderr
    sha16 = cs.sha256_file(src)[:16]
    stage = isolated_vpdf_env["temp_dir"] / "vision_checks"
    stage.mkdir(parents=True, exist_ok=True)

    invalid_cases = [
        (
            "extra_root_prop.json",
            {
                "schema_version": "1.0",
                "doc_sha256_16": sha16,
                "profile": "accurate",
                "patches": [{"page_num": 1, "markdown_nfc": "OK"}],
                "unexpected_root": True,
            },
        ),
        (
            "extra_item_prop.json",
            {
                "schema_version": "1.0",
                "doc_sha256_16": sha16,
                "profile": "accurate",
                "patches": [{"page_num": 1, "markdown_nfc": "OK", "unexpected_item": 123}],
            },
        ),
        (
            "invalid_profile.json",
            {
                "schema_version": "1.0",
                "doc_sha256_16": sha16,
                "profile": "turbo",
                "patches": [{"page_num": 1, "markdown_nfc": "OK"}],
            },
        ),
        (
            "missing_profile.json",
            {
                "schema_version": "1.0",
                "doc_sha256_16": sha16,
                "patches": [{"page_num": 1, "markdown_nfc": "OK"}],
            },
        ),
        (
            "bool_page_num.json",
            {
                "schema_version": "1.0",
                "doc_sha256_16": sha16,
                "profile": "accurate",
                "patches": [{"page_num": True, "markdown_nfc": "OK"}],
            },
        ),
        (
            "bad_plain_text_type.json",
            {
                "schema_version": "1.0",
                "doc_sha256_16": sha16,
                "profile": "accurate",
                "patches": [{"page_num": 1, "markdown_nfc": "OK", "plain_text_nfc": 12345}],
            },
        ),
        (
            "bad_notes_type.json",
            {
                "schema_version": "1.0",
                "doc_sha256_16": sha16,
                "profile": "accurate",
                "patches": [{"page_num": 1, "markdown_nfc": "OK", "notes": ["bad"]}],
            },
        ),
    ]
    for fname, payload in invalid_cases:
        pfile = stage / fname
        cs.atomic_write_json(pfile, payload)
        res = _run_cli(["apply-vision-patch", "--pdf", str(src), "--patch", str(pfile)], env_extra=env)
        assert res.returncode == 2, f"{fname}: expected 2, got {res.returncode}: {res.stdout}"
        err = json.loads(res.stdout)
        validate_against_schema(err, "CliErrorEnvelope")
        assert err["error_code"] == "INVALID_INPUT"

    # Valid patch targeting 'accurate' profile
    valid_patch = stage / "valid_accurate.json"
    cs.atomic_write_json(
        valid_patch,
        {
            "schema_version": "1.0",
            "doc_sha256_16": sha16,
            "profile": "accurate",
            "patches": [{"page_num": 2, "markdown_nfc": "## Bản vá Accurate chuẩn NFC"}],
        },
    )

    # Explicit CLI --profile mismatching patch_doc['profile'] -> Exit 2
    r_mismatch = _run_cli(
        ["apply-vision-patch", "--pdf", str(src), "--patch", str(valid_patch), "--profile", "balanced"],
        env_extra=env,
    )
    assert r_mismatch.returncode == 2
    validate_against_schema(json.loads(r_mismatch.stdout), "CliErrorEnvelope")

    # Omitted --profile MUST inherit patch_doc['profile'] ('accurate') and succeed!
    r_ok = _run_cli(
        ["apply-vision-patch", "--pdf", str(src), "--patch", str(valid_patch)],
        env_extra=env,
    )
    assert r_ok.returncode == 0, f"stderr={r_ok.stderr}\nstdout={r_ok.stdout}"
    rec = json.loads(r_ok.stdout)
    validate_against_schema(rec, "VerificationReceipt")
    assert rec["status"] == "PASS"
    assert "Bản vá Accurate chuẩn NFC" in (tmp_path / "vision_strict.md").read_text(encoding="utf-8")


def test_t039_standalone_uncached_verify_and_in_place_backup_baseline(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path]
) -> None:
    """T039 (FR-020): Standalone verify without cache MUST fail Exit 6 on un-OCRed scanned PDFs,
    pass on valid OCRed PDFs, and use --in-place-backup as baseline for parse_page_spec.
    """
    import shutil
    from conftest import make_2up_spread_pdf

    empty_cache = tmp_path / "empty_cache_dir"
    empty_cache.mkdir(parents=True, exist_ok=True)
    uncached_env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(empty_cache),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }

    # 1. Un-OCRed scanned PDF passed as --output-pdf with NO cache -> MUST fail Exit 6!
    raw_scan = make_scanned_pdf(
        tmp_path / "unocred_scan.pdf",
        page_texts=[["Trang scan chưa có lớp chữ"], ["Trang 2 scan chưa OCR"]],
        dpi=72,
    )
    raw_copy = tmp_path / "unocred_copy.pdf"
    shutil.copy2(str(raw_scan), str(raw_copy))

    ver_unocred = _run_cli(
        ["verify", "--source-pdf", str(raw_scan), "--output-pdf", str(raw_copy)],
        env_extra=uncached_env,
    )
    assert ver_unocred.returncode == 6, f"expected 6, got {ver_unocred.returncode}: {ver_unocred.stdout}"
    rec_fail = json.loads(ver_unocred.stdout)
    validate_against_schema(rec_fail, "VerificationReceipt")
    assert rec_fail["status"] == "FAIL"
    assert rec_fail["searchable_text_valid"] is False
    assert rec_fail["routing_counts"]["scanned_image"] == 2

    # 2. Legitimately OCRed PDF verified with NO cache present -> MUST pass Exit 0!
    run_env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }
    r_ocr = _run_cli(["run", "--pdf", str(raw_scan), "--format", "pdf"], env_extra=run_env)
    assert r_ocr.returncode == 0
    ocr_pdf = tmp_path / "unocred_scan_ocr.pdf"

    ver_ok = _run_cli(
        ["verify", "--source-pdf", str(raw_scan), "--output-pdf", str(ocr_pdf)],
        env_extra=uncached_env,
    )
    assert ver_ok.returncode == 0, ver_ok.stdout
    rec_ok = json.loads(ver_ok.stdout)
    validate_against_schema(rec_ok, "VerificationReceipt")
    assert rec_ok["status"] == "PASS"
    assert rec_ok["searchable_text_valid"] is True

    # 3. Standalone verify with --in-place-backup uses backup page count as baseline for parse_page_spec
    spread_ip = make_2up_spread_pdf(tmp_path / "spread_ip.pdf", num_spreads=2, as_scanned=True)
    r_ip_split = _run_cli(
        ["run", "--pdf", str(spread_ip), "--format", "pdf", "--in-place", "--split-2up"],
        env_extra=run_env,
    )
    assert r_ip_split.returncode == 0, r_ip_split.stderr
    bak = tmp_path / "spread_ip.bak.pdf"
    assert bak.is_file()

    # Now spread_ip has 4 pages while bak has 2 pages: passing --pages 3-4 against 2-page backup MUST fail Exit 2!
    ver_oob = _run_cli(
        [
            "verify",
            "--source-pdf",
            str(spread_ip),
            "--output-pdf",
            str(spread_ip),
            "--in-place-backup",
            str(bak),
            "--pages",
            "3-4",
            "--expect-split-2up",
        ],
        env_extra=uncached_env,
    )
    assert ver_oob.returncode == 2
    validate_against_schema(json.loads(ver_oob.stdout), "CliErrorEnvelope")

    # Passing --pages 1-2 against 2-page backup MUST pass Exit 0 with page_count_before==2, page_count_after==4
    ver_ip = _run_cli(
        [
            "verify",
            "--source-pdf",
            str(spread_ip),
            "--output-pdf",
            str(spread_ip),
            "--in-place-backup",
            str(bak),
            "--pages",
            "1-2",
            "--expect-split-2up",
        ],
        env_extra=uncached_env,
    )
    assert ver_ip.returncode == 0, ver_ip.stdout
    rec_ip = json.loads(ver_ip.stdout)
    validate_against_schema(rec_ip, "VerificationReceipt")
    assert rec_ip["status"] == "PASS"
    assert rec_ip["page_count_before"] == 2
    assert rec_ip["page_count_after"] == 4


def test_t042_argparse_errors_emit_cli_error_envelope_and_help_exits_0() -> None:
    """T042: Invalid flags, missing required args, and unknown subcommands MUST emit CliErrorEnvelope JSON on stdout (Exit 2),
    while --help still exits 0 cleanly.
    """
    for bad_args in (
        ["probe", "--unknown-flag-xyz"],
        ["probe"],
        ["not-a-subcommand"],
    ):
        res = _run_cli(bad_args)
        assert res.returncode == 2, f"args={bad_args}: expected 2, got {res.returncode}"
        payload = json.loads(res.stdout)
        validate_against_schema(payload, "CliErrorEnvelope")
        assert payload["status"] == "ERROR"
        assert payload["error_code"] == "INVALID_INPUT"
        assert payload["exit_code"] == 2

    for help_args in (["--help"], ["probe", "--help"], ["run", "--help"]):
        res_h = _run_cli(help_args)
        assert res_h.returncode == 0, f"args={help_args}: stderr={res_h.stderr}"
        assert "usage:" in res_h.stdout.lower()


def test_t046_apply_vision_patch_atomic_cache_validation_and_cached_pages_reused(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path]
) -> None:
    """T046 (FR-019): cmd_apply_vision_patch MUST validate all target_pages & patched pages exist in cache
    BEFORE writing any vision_override to disk (0 cache mutations on CACHE_INCOMPLETE Exit 2), AND
    report accurate cached_pages_reused from report['cache_status']['cached_pages'].
    """
    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }

    # 1. Build & cache a 3-page scanned PDF, then remove page 2 from cache
    src_scan = make_scanned_pdf(
        tmp_path / "atomic_patch_3p.pdf",
        page_texts=[["Trang 1 gốc"], ["Trang 2 gốc"], ["Trang 3 gốc"]],
        dpi=72,
    )
    r_run = _run_cli(["run", "--pdf", str(src_scan), "--format", "pdf"], env_extra=env)
    assert r_run.returncode == 0, r_run.stderr

    sha16 = cs.sha256_file(src_scan)[:16]
    cdir = isolated_vpdf_env["cache_dir"] / f"{sha16}_balanced"
    p1_file = cdir / "page_0001.json"
    p2_file = cdir / "page_0002.json"
    p3_file = cdir / "page_0003.json"
    assert p1_file.is_file() and p2_file.is_file() and p3_file.is_file()

    # Delete page 2 to simulate incomplete cache, snapshot page 1 & page 3 bytes
    p2_file.unlink()
    p1_before = p1_file.read_bytes()
    p3_before = p3_file.read_bytes()

    stage = isolated_vpdf_env["temp_dir"] / "t046_stage"
    stage.mkdir(parents=True, exist_ok=True)

    # 1a. Patch targets [1, 2] where page 1 IS cached and page 2 is missing -> Exit 2, ZERO mutations!
    patch_12 = stage / "patch_12.json"
    cs.atomic_write_json(
        patch_12,
        {
            "schema_version": "1.0",
            "doc_sha256_16": sha16,
            "profile": "balanced",
            "patches": [
                {"page_num": 1, "markdown_nfc": "## Bản vá trang 1 không được ghi"},
                {"page_num": 2, "markdown_nfc": "## Bản vá trang 2 thiếu cache"},
            ],
        },
    )
    r_inc_12 = _run_cli(["apply-vision-patch", "--pdf", str(src_scan), "--patch", str(patch_12)], env_extra=env)
    assert r_inc_12.returncode == 2, f"expected 2, got {r_inc_12.returncode}: {r_inc_12.stdout}"
    err_12 = json.loads(r_inc_12.stdout)
    validate_against_schema(err_12, "CliErrorEnvelope")
    assert err_12["error_code"] == "CACHE_INCOMPLETE"
    assert 2 in err_12["details"]["missing_pages"]
    assert p1_file.read_bytes() == p1_before, "page_0001.json was mutated despite CACHE_INCOMPLETE!"
    assert p3_file.read_bytes() == p3_before
    assert not p2_file.exists()

    # 1b. Patch targets ONLY page [1] while unpatched target page 2 is missing -> Exit 2, ZERO mutations!
    patch_1 = stage / "patch_1.json"
    cs.atomic_write_json(
        patch_1,
        {
            "schema_version": "1.0",
            "doc_sha256_16": sha16,
            "profile": "balanced",
            "patches": [{"page_num": 1, "markdown_nfc": "## Bản vá trang 1 vẫn không được ghi"}],
        },
    )
    r_inc_1 = _run_cli(["apply-vision-patch", "--pdf", str(src_scan), "--patch", str(patch_1)], env_extra=env)
    assert r_inc_1.returncode == 2, f"expected 2, got {r_inc_1.returncode}: {r_inc_1.stdout}"
    err_1 = json.loads(r_inc_1.stdout)
    validate_against_schema(err_1, "CliErrorEnvelope")
    assert err_1["error_code"] == "CACHE_INCOMPLETE"
    assert 2 in err_1["details"]["missing_pages"]
    assert p1_file.read_bytes() == p1_before, "page_0001.json was mutated when unpatched target page was missing!"
    assert p3_file.read_bytes() == p3_before

    # 2. Verify accurate cached_pages_reused on an uncached clean_unicode PDF (0 on first pass, 2 on second)
    clean_pdf = make_clean_unicode_pdf(tmp_path / "clean_patch_reuse.pdf")
    clean_sha16 = cs.sha256_file(clean_pdf)[:16]
    clean_patch = stage / "clean_patch.json"
    cs.atomic_write_json(
        clean_patch,
        {
            "schema_version": "1.0",
            "doc_sha256_16": clean_sha16,
            "profile": "balanced",
            "patches": [{"page_num": 1, "markdown_nfc": "## Bản vá trang 1 chuẩn NFC"}],
        },
    )
    r_c1 = _run_cli(["apply-vision-patch", "--pdf", str(clean_pdf), "--patch", str(clean_patch)], env_extra=env)
    assert r_c1.returncode == 0, f"stderr={r_c1.stderr}\nstdout={r_c1.stdout}"
    rec_c1 = json.loads(r_c1.stdout)
    validate_against_schema(rec_c1, "VerificationReceipt")
    assert rec_c1["status"] == "PASS"
    assert rec_c1["cached_pages_reused"] == 0
    assert rec_c1["newly_ocred_pages"] == 0

    r_c2 = _run_cli(["apply-vision-patch", "--pdf", str(clean_pdf), "--patch", str(clean_patch)], env_extra=env)
    assert r_c2.returncode == 0, f"stderr={r_c2.stderr}\nstdout={r_c2.stdout}"
    rec_c2 = json.loads(r_c2.stdout)
    validate_against_schema(rec_c2, "VerificationReceipt")
    assert rec_c2["status"] == "PASS"
    assert rec_c2["cached_pages_reused"] == 2
    assert rec_c2["newly_ocred_pages"] == 0


def test_t048_verifier_zero_silent_drops_false_on_missing_truncated_unreadable_outputs(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path]
) -> None:
    """T048 (data-model.md §5): verify_outputs MUST set zero_silent_drops=False whenever no outputs
    are specified, a PDF output is missing/empty/unreadable or drops pages (non-split or split-2up),
    or a text deliverable is missing/empty/unreadable.
    """
    import _verifier as verifier

    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }
    src = make_scanned_pdf(
        tmp_path / "drop_audit_src.pdf",
        page_texts=[["Trang 1 kiểm định"], ["Trang 2 kiểm định"]],
        dpi=72,
    )
    run_res = _run_cli(["run", "--pdf", str(src), "--format", "pdf"], env_extra=env)
    assert run_res.returncode == 0, run_res.stderr
    valid_out_pdf = tmp_path / "drop_audit_src_ocr.pdf"

    # 1. No outputs specified -> Exit 6 & zero_silent_drops is False & alignment_audit is None
    r_none = _run_cli(["verify", "--source-pdf", str(src)], env_extra=env)
    assert r_none.returncode == 6
    rec_none = json.loads(r_none.stdout)
    validate_against_schema(rec_none, "VerificationReceipt")
    assert rec_none["status"] == "FAIL"
    assert rec_none["zero_silent_drops"] is False
    assert rec_none["alignment_audit"] is None

    expected_failed_audit = {
        "checked_pages": 0,
        "out_of_bounds_pages": [],
        "max_overflow_pt": 0.0,
        "sampled_ink_pages": [],
        "word_core_ink_hit_rate": None,
        "min_page_ink_hit_rate": None,
        "passed": False,
    }

    # 2. Missing PDF output -> Exit 6 & zero_silent_drops is False & failed non-null alignment_audit
    r_missing_pdf = _run_cli(
        ["verify", "--source-pdf", str(src), "--output-pdf", str(tmp_path / "does_not_exist.pdf")],
        env_extra=env,
    )
    assert r_missing_pdf.returncode == 6
    rec_missing_pdf = json.loads(r_missing_pdf.stdout)
    validate_against_schema(rec_missing_pdf, "VerificationReceipt")
    assert rec_missing_pdf["status"] == "FAIL"
    assert rec_missing_pdf["zero_silent_drops"] is False
    assert rec_missing_pdf["alignment_audit"] == expected_failed_audit

    # 3. Empty (0-byte) PDF output -> Exit 6 & zero_silent_drops is False & failed non-null alignment_audit
    empty_pdf = tmp_path / "empty_out.pdf"
    empty_pdf.write_bytes(b"")
    r_empty_pdf = _run_cli(
        ["verify", "--source-pdf", str(src), "--output-pdf", str(empty_pdf)],
        env_extra=env,
    )
    assert r_empty_pdf.returncode == 6
    rec_empty_pdf = json.loads(r_empty_pdf.stdout)
    validate_against_schema(rec_empty_pdf, "VerificationReceipt")
    assert rec_empty_pdf["status"] == "FAIL"
    assert rec_empty_pdf["zero_silent_drops"] is False
    assert rec_empty_pdf["alignment_audit"] == expected_failed_audit

    # 4. Unreadable/corrupt PDF output -> Exit 6 & zero_silent_drops is False & failed non-null alignment_audit
    corrupt_pdf = tmp_path / "corrupt_out.pdf"
    corrupt_pdf.write_bytes(b"NOT_A_VALID_PDF_STREAM")
    r_corrupt_pdf = _run_cli(
        ["verify", "--source-pdf", str(src), "--output-pdf", str(corrupt_pdf)],
        env_extra=env,
    )
    assert r_corrupt_pdf.returncode == 6
    rec_corrupt_pdf = json.loads(r_corrupt_pdf.stdout)
    validate_against_schema(rec_corrupt_pdf, "VerificationReceipt")
    assert rec_corrupt_pdf["status"] == "FAIL"
    assert rec_corrupt_pdf["zero_silent_drops"] is False
    assert rec_corrupt_pdf["alignment_audit"] == expected_failed_audit

    # 4b. Valid PDF header with 0 pages -> Exit 6 & zero_silent_drops is False & failed non-null alignment_audit
    zero_page_pdf = tmp_path / "zero_page_out.pdf"
    zero_page_pdf.write_bytes(
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [] /Count 0 >> endobj\n"
        b"xref\n0 3\n"
        b"0000000000 65535 f \n"
        b"0000000009 00000 n \n"
        b"0000000058 00000 n \n"
        b"trailer << /Size 3 /Root 1 0 R >>\n"
        b"startxref\n111\n%%EOF\n"
    )
    r_zero_pdf = _run_cli(
        ["verify", "--source-pdf", str(src), "--output-pdf", str(zero_page_pdf)],
        env_extra=env,
    )
    assert r_zero_pdf.returncode == 6
    rec_zero_pdf = json.loads(r_zero_pdf.stdout)
    validate_against_schema(rec_zero_pdf, "VerificationReceipt")
    assert rec_zero_pdf["status"] == "FAIL"
    assert rec_zero_pdf["zero_silent_drops"] is False
    assert rec_zero_pdf["alignment_audit"] == expected_failed_audit

    # 5. Truncated PDF (1 page instead of 2) in BOTH non-split and --expect-split-2up modes
    trunc_pdf = tmp_path / "truncated_1p.pdf"
    with pymupdf.open(str(valid_out_pdf)) as doc:
        doc.delete_page(1)
        doc.save(str(trunc_pdf))

    for extra_flags in ([], ["--expect-split-2up"]):
        r_trunc = _run_cli(
            ["verify", "--source-pdf", str(src), "--output-pdf", str(trunc_pdf), *extra_flags],
            env_extra=env,
        )
        assert r_trunc.returncode == 6
        rec_trunc = json.loads(r_trunc.stdout)
        validate_against_schema(rec_trunc, "VerificationReceipt")
        assert rec_trunc["status"] == "FAIL"
        assert rec_trunc["zero_silent_drops"] is False

    # 6. Direct verify_outputs call on an uncached PDF where non-split target_pages has p > page_count_after
    uncached_clean = make_clean_unicode_pdf(tmp_path / "uncached_clean_2p.pdf")
    rec_oob = verifier.verify_outputs(
        source_pdf=uncached_clean,
        output_pdf=uncached_clean,
        profile="balanced",
        target_pages=[1, 2, 3],
        cache_dir=None,
        clean_temp_on_pass=False,
    )
    validate_against_schema(rec_oob, "VerificationReceipt")
    assert rec_oob["status"] == "FAIL"
    assert rec_oob["zero_silent_drops"] is False
    assert any("vượt quá" in err for err in rec_oob["errors"])

    # 7. Missing text deliverable -> Exit 6 & zero_silent_drops is False & alignment_audit is None
    r_missing_md = _run_cli(
        ["verify", "--source-pdf", str(src), "--output-text", str(tmp_path / "missing.md")],
        env_extra=env,
    )
    assert r_missing_md.returncode == 6
    rec_missing_md = json.loads(r_missing_md.stdout)
    validate_against_schema(rec_missing_md, "VerificationReceipt")
    assert rec_missing_md["status"] == "FAIL"
    assert rec_missing_md["zero_silent_drops"] is False
    assert rec_missing_md["alignment_audit"] is None

    # 8. Empty (0-byte) text deliverable -> Exit 6 & zero_silent_drops is False & alignment_audit is None
    empty_md = tmp_path / "empty.md"
    empty_md.write_bytes(b"")
    r_empty_md = _run_cli(
        ["verify", "--source-pdf", str(src), "--output-text", str(empty_md)],
        env_extra=env,
    )
    assert r_empty_md.returncode == 6
    rec_empty_md = json.loads(r_empty_md.stdout)
    validate_against_schema(rec_empty_md, "VerificationReceipt")
    assert rec_empty_md["status"] == "FAIL"
    assert rec_empty_md["zero_silent_drops"] is False
    assert rec_empty_md["alignment_audit"] is None

    # 9. Unreadable (invalid UTF-8) text deliverable -> Exit 6 & zero_silent_drops is False & alignment_audit is None
    bad_utf8_md = tmp_path / "bad_utf8.md"
    bad_utf8_md.write_bytes(b"\xff\xfe\x80\x81")
    r_bad_md = _run_cli(
        ["verify", "--source-pdf", str(src), "--output-text", str(bad_utf8_md)],
        env_extra=env,
    )
    assert r_bad_md.returncode == 6
    rec_bad_md = json.loads(r_bad_md.stdout)
    validate_against_schema(rec_bad_md, "VerificationReceipt")
    assert rec_bad_md["status"] == "FAIL"
    assert rec_bad_md["zero_silent_drops"] is False
    assert rec_bad_md["alignment_audit"] is None


def test_us1_invalid_explicit_vpdf_font_path_aborts_early_exit_2(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path]
) -> None:
    """T007 (FR-003): Explicit VPDF_FONT_PATH failing existence, glyph coverage, or NFC/semicolon
    round-trip self-test MUST abort early with Exit Code 2 (INVALID_FONT CliErrorEnvelope) before
    writing any output PDF.
    """
    src = make_scanned_pdf(tmp_path / "font_check.pdf", page_texts=[["Nội dung mẫu; kiểm tra."]], dpi=72)
    out_pdf = tmp_path / "font_check_ocr.pdf"
    base_env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }

    # Case 1: Explicit non-existent VPDF_FONT_PATH -> Exit 2 INVALID_FONT
    env_missing = {**base_env, "VPDF_FONT_PATH": str(tmp_path / "does_not_exist.ttf")}
    r_miss = _run_cli(["run", "--pdf", str(src), "--format", "pdf", "--out-pdf", str(out_pdf)], env_extra=env_missing)
    assert r_miss.returncode == 2, f"expected 2, got {r_miss.returncode}: {r_miss.stdout}"
    err_miss = json.loads(r_miss.stdout)
    validate_against_schema(err_miss, "CliErrorEnvelope")
    assert err_miss["error_code"] == "INVALID_FONT"
    assert not out_pdf.exists()

    # Case 2: On Windows, explicit arial.ttf (if failing U+003B -> U+037E self-test) -> Exit 2 INVALID_FONT
    if sys.platform == "win32":
        import _pdf_layer_writer as writer

        arial_path = Path(r"C:\Windows\Fonts\arial.ttf")
        if arial_path.is_file():
            ok_arial, _ = writer._font_passes_nfc_cmap_self_test(str(arial_path))
            if not ok_arial:
                env_bad = {**base_env, "VPDF_FONT_PATH": str(arial_path)}
                r_bad = _run_cli(
                    ["run", "--pdf", str(src), "--format", "pdf", "--out-pdf", str(out_pdf)],
                    env_extra=env_bad,
                )
                assert r_bad.returncode == 2, f"expected 2, got {r_bad.returncode}: {r_bad.stdout}"
                err_bad = json.loads(r_bad.stdout)
                validate_against_schema(err_bad, "CliErrorEnvelope")
                assert err_bad["error_code"] == "INVALID_FONT"
                assert not out_pdf.exists()


def test_us2_force_ocr_probe_run_cache_invalidation_and_safety_gates(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path]
) -> None:
    """T013 (FR-006): Verify probe --force-ocr and run --force-ocr:
    - Set ProbeReport.force_ocr == True
    - Route clean_unicode and legacy_vn pages to corrupt_prior_ocr while preserving blank
    - Bypass stale clean_unicode/legacy_vn cache entries while preserving scanned_image/corrupt_prior_ocr hits
    - Enforce /Sig (Exit 4) and >30-page --confirm-heavy (Exit 7) gates
    """
    from conftest import make_legacy_vn_pdf, make_signed_pdf

    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }

    # Build a 4-page PDF: p1=clean_unicode, p2=legacy_vn(TCVN3), p3=scanned_image, p4=blank
    p_clean = make_clean_unicode_pdf(tmp_path / "f_clean.pdf", pages_text=[["Trang chữ sạch gốc số một"]])
    p_legacy = make_legacy_vn_pdf(tmp_path / "f_legacy.pdf", encoding="TCVN3", num_pages=1)
    p_scan = make_scanned_pdf(tmp_path / "f_scan.pdf", page_texts=[["Trang scan"], []], blank_pages={2}, dpi=72)
    mixed_pdf = tmp_path / "force_mixed_4p.pdf"
    with pymupdf.open() as merged:
        for part in (p_clean, p_legacy, p_scan):
            with pymupdf.open(str(part)) as d:
                merged.insert_pdf(d)
        merged.save(str(mixed_pdf), garbage=4, deflate=True)

    # First normal run populates cache for all 4 pages (clean_unicode, legacy_vn, scanned_image, blank)
    r_init = _run_cli(["run", "--pdf", str(mixed_pdf), "--format", "pdf"], env_extra=env)
    assert r_init.returncode == 0, r_init.stderr

    # Probe WITH --force-ocr: stale clean_unicode (p1) & legacy_vn (p2) MUST be uncached OCR targets!
    # Resumable scanned_image (p3) & blank (p4) MUST remain cached hits!
    r_pforce = _run_cli(["probe", "--pdf", str(mixed_pdf), "--force-ocr"], env_extra=env)
    assert r_pforce.returncode == 0, r_pforce.stderr
    rep_f = json.loads(r_pforce.stdout)
    validate_against_schema(rep_f, "ProbeReport")
    assert rep_f["force_ocr"] is True
    by_page = {p["page_num"]: p for p in rep_f["pages"]}
    assert by_page[1]["routing_mode"] == "corrupt_prior_ocr" and by_page[1]["cached"] is False
    assert by_page[2]["routing_mode"] == "corrupt_prior_ocr" and by_page[2]["cached"] is False
    assert by_page[3]["routing_mode"] == "scanned_image" and by_page[3]["cached"] is True
    assert by_page[4]["routing_mode"] == "blank" and by_page[4]["cached"] is True
    assert rep_f["cache_status"]["cached_pages"] == 2
    assert rep_f["cache_status"]["uncached_ocr_pages"] == 2

    # Run WITH --force-ocr: re-OCRs ONLY p1 & p2 (newly_ocred_pages == 2), reuses p3 & p4 (cached_pages_reused == 2)
    forced_out = tmp_path / "forced_out.pdf"
    r_rforce = _run_cli(
        ["run", "--pdf", str(mixed_pdf), "--format", "pdf", "--force-ocr", "--out-pdf", str(forced_out)],
        env_extra=env,
    )
    assert r_rforce.returncode == 0, f"stderr={r_rforce.stderr}\nstdout={r_rforce.stdout}"
    rec_f = json.loads(r_rforce.stdout)
    validate_against_schema(rec_f, "VerificationReceipt")
    assert rec_f["status"] == "PASS"
    assert rec_f["newly_ocred_pages"] == 2
    assert rec_f["cached_pages_reused"] == 2

    # T026: Verify cached entries for forced p1 & p2 persist routing_mode='corrupt_prior_ocr'
    # and forced_out.pdf stripped prior clean_unicode/legacy_vn text (zero duplicate old text).
    mixed_sha16 = cs.sha256_file(mixed_pdf)[:16]
    mixed_cdir = cs.get_doc_cache_dir(mixed_sha16, "balanced", create=False)
    for forced_pnum in (1, 2):
        forced_entry = cs.load_page_cache_entry(mixed_cdir, forced_pnum)
        assert forced_entry is not None
        assert forced_entry["routing_mode"] == "corrupt_prior_ocr"
        assert forced_entry["legacy_encoding"] is None
    with pymupdf.open(str(forced_out)) as fdoc:
        p1_text = fdoc[0].get_text("text")
        p2_text = fdoc[1].get_text("text")
        assert "Trang chữ sạch gốc số một" not in p1_text
        assert "CHƯƠNG 1: NỘI DUNG NHẬN DẠNG TIẾNG VIỆT" in p1_text
        # Old TCVN3 raw line "B¸o c¸o..." / "(1)" must be stripped cleanly on page 2
        assert "B\xb8o" not in p2_text
        assert "c\xac" not in p2_text
        assert "(1)" not in p2_text
        assert "CHƯƠNG 2: NỘI DUNG NHẬN DẠNG TIẾNG VIỆT" in p2_text

    # Second probe --force-ocr now sees p1 & p2 as resumable corrupt_prior_ocr cache hits!
    r_pforce2 = _run_cli(["probe", "--pdf", str(mixed_pdf), "--force-ocr"], env_extra=env)
    assert r_pforce2.returncode == 0
    rep_f2 = json.loads(r_pforce2.stdout)
    assert rep_f2["cache_status"]["cached_pages"] == 4
    assert rep_f2["cache_status"]["uncached_ocr_pages"] == 0

    # /Sig gate MUST stay enforced (Exit 4) under --force-ocr
    signed_pdf = make_signed_pdf(tmp_path / "signed_force.pdf", layer="all")
    r_sig = _run_cli(["run", "--pdf", str(signed_pdf), "--format", "pdf", "--force-ocr"], env_extra=env)
    assert r_sig.returncode == 4
    validate_against_schema(json.loads(r_sig.stdout), "CliErrorEnvelope")

    # >30 clean_unicode pages under --force-ocr MUST trigger Exit 7 (--confirm-heavy gate)
    clean32 = make_clean_unicode_pdf(
        tmp_path / "clean_32p.pdf",
        pages_text=[[f"Trang số {i} văn bản Unicode sạch gốc điện tử."] for i in range(1, 33)],
    )
    r_heavy = _run_cli(["run", "--pdf", str(clean32), "--format", "pdf", "--force-ocr"], env_extra=env)
    assert r_heavy.returncode == 7
    err_h = json.loads(r_heavy.stdout)
    validate_against_schema(err_h, "CliErrorEnvelope")
    assert err_h["error_code"] == "HEAVY_OR_SETUP_CONSENT_REQUIRED"


def test_us4_alignment_audit_pass_fail_null_and_in_place_rollback(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path]
) -> None:
    """T021 (FR-010, FR-011, SC-006): Verify VerificationReceipt.alignment_audit:
    - PASS on aligned OCR PDF & blank/near-blank PDFs (hit_rate=None when no ink)
    - null on text-only md/txt exports
    - FAIL Exit 6 on >6pt CropBox-overflowing words or zero-area/non-finite coords
    - FAIL Exit 6 on shifted/flipped overlays with word_core_ink_hit_rate < 0.60
    - --in-place rolls back and leaves source untouched on Exit 6 alignment failure
    """
    import _verifier as verifier
    from conftest import _write_unicode_lines

    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }

    # 1. Text-only export -> alignment_audit is null
    src_blank = make_scanned_pdf(tmp_path / "blank_only.pdf", page_texts=[[]], blank_pages={1}, dpi=72)
    r_md = _run_cli(["run", "--pdf", str(src_blank), "--format", "md"], env_extra=env)
    assert r_md.returncode == 0, r_md.stderr
    rec_md = json.loads(r_md.stdout)
    validate_against_schema(rec_md, "VerificationReceipt")
    assert rec_md["alignment_audit"] is None

    # 2. Blank PDF export -> alignment_audit.passed True, word_core_ink_hit_rate None
    r_bpdf = _run_cli(["run", "--pdf", str(src_blank), "--format", "pdf"], env_extra=env)
    assert r_bpdf.returncode == 0, r_bpdf.stderr
    rec_bpdf = json.loads(r_bpdf.stdout)
    validate_against_schema(rec_bpdf, "VerificationReceipt")
    aa_blank = rec_bpdf["alignment_audit"]
    assert aa_blank is not None
    assert aa_blank["passed"] is True
    assert aa_blank["checked_pages"] == 1
    assert aa_blank["out_of_bounds_pages"] == []
    assert aa_blank["word_core_ink_hit_rate"] is None

    # 3. Aligned OCR PDF -> PASS with alignment_audit.passed == True
    src_aligned = make_scanned_pdf(
        tmp_path / "aligned_scan.pdf",
        page_texts=[["CHƯƠNG 1: NỘI DUNG TIẾNG VIỆT", "Đoạn văn kiểm tra độ trùng khớp mực in."]],
        dpi=96,
    )
    r_al = _run_cli(["run", "--pdf", str(src_aligned), "--format", "pdf"], env_extra=env)
    assert r_al.returncode == 0, f"stderr={r_al.stderr}\nstdout={r_al.stdout}"
    rec_al = json.loads(r_al.stdout)
    validate_against_schema(rec_al, "VerificationReceipt")
    aa_al = rec_al["alignment_audit"]
    assert aa_al is not None and aa_al["passed"] is True
    assert aa_al["checked_pages"] == 1
    assert aa_al["out_of_bounds_pages"] == []
    assert aa_al["max_overflow_pt"] <= 6.0

    # 4. Out-of-bounds (> 6 pt CropBox overflow) word on newly OCRed page -> FAIL Exit 6
    src_oob = make_scanned_pdf(tmp_path / "oob_verify.pdf", page_texts=[["Trang kiểm tra tràn lề"]], dpi=72)
    oob_sha16 = cs.sha256_file(src_oob)[:16]
    oob_out = tmp_path / "oob_verify_out.pdf"
    doc = pymupdf.open(str(src_oob))
    _write_unicode_lines(doc[0], [(72.0, 900.0, "Chữ tràn ra ngoài biên dưới trang", 12.0)], render_mode=3)
    doc.save(str(oob_out))
    doc.close()
    cdir_oob = cs.get_doc_cache_dir(oob_sha16, "balanced", create=True)
    cs.save_page_cache_entry(
        cdir_oob,
        {
            "schema_version": "1.0",
            "doc_sha256_16": oob_sha16,
            "profile": "balanced",
            "page_num": 1,
            "routing_mode": "scanned_image",
            "legacy_encoding": None,
            "width_pt": 595.0,
            "height_pt": 842.0,
            "rotation_deg": 0,
            "is_2up_spread": False,
            "lines": [
                {
                    "bbox_pt": [72.0, 888.0, 320.0, 904.0],
                    "quad_pt": None,
                    "angle_deg": 0.0,
                    "text_nfc": "Chữ tràn ra ngoài biên dưới trang",
                    "confidence": 0.95,
                    "column_index": 0,
                }
            ],
            "mean_confidence": 0.95,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        },
    )
    rec_oob = verifier.verify_outputs(
        source_pdf=src_oob,
        output_pdf=oob_out,
        profile="balanced",
        cache_dir=cdir_oob,
        clean_temp_on_pass=False,
    )
    validate_against_schema(rec_oob, "VerificationReceipt")
    assert rec_oob["status"] == "FAIL"
    assert rec_oob["exit_code"] == 6
    assert rec_oob["alignment_audit"]["passed"] is False
    assert 1 in rec_oob["alignment_audit"]["out_of_bounds_pages"]
    assert rec_oob["alignment_audit"]["max_overflow_pt"] > 6.0

    # 5. Shifted / flipped OCR overlay on white background with substantial ink ONLY at top (y=85..260),
    #    while OCR words sit down at y=680..700 -> word_core_ink_hit_rate < 0.60 -> FAIL Exit 6
    src_shift = make_scanned_pdf(
        tmp_path / "shifted_overlay.pdf",
        page_texts=[
            [
                "CHƯƠNG 1: DÒNG MỰC IN PHÍA TRÊN CÙNG",
                "Đoạn văn bản thứ nhất cung cấp mật độ mực in thực tế trên nửa trên của trang.",
                "Đoạn văn bản thứ hai tiếp tục nội dung tiếng Việt có dấu ắ ặ ể ỗ ự đ.",
                "Đoạn văn bản thứ ba bảo đảm trang có đủ mực để kiểm toán độ lệch chữ.",
                "Đoạn văn bản thứ tư hoàn thiện vùng nội dung phía trên trang giấy A4.",
                "Đoạn văn bản thứ năm giữ toàn bộ nửa dưới trang màu trắng hoàn toàn.",
            ]
        ],
        dpi=96,
    )
    shift_sha = cs.sha256_file(src_shift)
    shift_orig_bytes = src_shift.read_bytes()
    cdir_shift = cs.get_doc_cache_dir(shift_sha[:16], "balanced", create=True)
    cs.save_page_cache_entry(
        cdir_shift,
        {
            "schema_version": "1.0",
            "doc_sha256_16": shift_sha[:16],
            "profile": "balanced",
            "page_num": 1,
            "routing_mode": "scanned_image",
            "legacy_encoding": None,
            "width_pt": 595.0,
            "height_pt": 842.0,
            "rotation_deg": 0,
            "is_2up_spread": False,
            "lines": [
                {
                    "bbox_pt": [72.0, 680.0, 480.0, 700.0],
                    "quad_pt": None,
                    "angle_deg": 0.0,
                    "text_nfc": "Chữ đặt lệch hoàn toàn xuống vùng trắng phía dưới",
                    "confidence": 0.95,
                    "column_index": 0,
                }
            ],
            "mean_confidence": 0.95,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        },
    )
    # Also verifies --in-place rollback protection when alignment_audit fails!
    r_ip_fail = _run_cli(["export", "--pdf", str(src_shift), "--format", "pdf", "--in-place"], env_extra=env)
    assert r_ip_fail.returncode == 6, f"expected 6, got {r_ip_fail.returncode}: {r_ip_fail.stdout}"
    rec_ip_fail = json.loads(r_ip_fail.stdout)
    validate_against_schema(rec_ip_fail, "VerificationReceipt")
    assert rec_ip_fail["status"] == "FAIL"
    assert rec_ip_fail["alignment_audit"]["passed"] is False
    assert rec_ip_fail["alignment_audit"]["word_core_ink_hit_rate"] is not None
    assert rec_ip_fail["alignment_audit"]["word_core_ink_hit_rate"] < 0.60
    assert rec_ip_fail["source_untouched"] is True
    assert src_shift.read_bytes() == shift_orig_bytes
    assert not list(tmp_path.glob("*.tmp.pdf"))


def test_t027_verifier_alignment_audit_rotated_90_and_270_pages(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path]
) -> None:
    """T027 (FR-010): _audit_pdf_alignment MUST check against derotated page.rect (not unrotated
    page.cropbox) so valid OCRed /Rotate 90 and /Rotate 270 pages pass alignment_audit without
    false-positive Exit Code 6.
    """
    import _verifier as verifier
    from conftest import _write_unicode_lines

    rot_pdf = tmp_path / "rotated_90_270.pdf"
    rot_out = tmp_path / "rotated_90_270_ocr.pdf"

    # Build a 2-page PDF with /Rotate 90 (p1) and /Rotate 270 (p2):
    # - unrotated cropbox = 595 x 842 pt
    # - derotated page.rect = 842 x 595 pt
    # Paint dark text-like ink inside derotated [100..780, 90..112] and embed OCR line across it
    # so the right end (x > 595) overflows unrotated cropbox by > 170 pt while staying inside page.rect.
    sample_line = "Đây là dòng chữ tiếng Việt hợp lệ trải dài qua vùng x lớn hơn 595 trên trang xoay ngang."
    doc = pymupdf.open()
    for rot_deg in (90, 270):
        page = doc.new_page(width=595.0, height=842.0)
        page.set_rotation(rot_deg)
        assert page.rotation == rot_deg
        assert page.cropbox.x1 == 595.0
        assert page.rect.x1 == 842.0
        # Draw horizontal ink band spanning x=80..790, y=82..118 in derotated page.rect space
        # by transforming with page.derotation_matrix into unrotated content stream coords.
        ink_rect = pymupdf.Rect(80.0, 82.0, 790.0, 118.0) * page.derotation_matrix
        page.draw_rect(ink_rect, color=None, fill=(0.0, 0.0, 0.0))
        # Extra ink lines to stay well above the 0.002 dark-pixel threshold at 96 DPI
        for ry in (150.0, 200.0, 250.0):
            page.draw_rect(
                pymupdf.Rect(80.0, ry, 720.0, ry + 18.0) * page.derotation_matrix,
                color=None,
                fill=(0.1, 0.1, 0.1),
            )
    doc.save(str(rot_pdf), garbage=4, deflate=True)
    doc.close()

    rot_sha16 = cs.sha256_file(rot_pdf)[:16]
    cdir = cs.get_doc_cache_dir(rot_sha16, "balanced", create=True)
    with pymupdf.open(str(rot_pdf)) as out_doc:
        for p_idx, rot_deg in ((0, 90), (1, 270)):
            page = out_doc[p_idx]
            _write_unicode_lines(
                page,
                [(200.0, 104.0, sample_line, 13.0)],
                render_mode=3,
            )
            # Confirm words genuinely extend past unrotated cropbox.x1 (595 pt) while inside page.rect (842 pt)
            words = page.get_text("words", clip=pymupdf.INFINITE_RECT())
            max_wx1 = max(w[2] for w in words)
            assert max_wx1 > page.cropbox.x1 + 50.0
            assert max_wx1 <= page.rect.x1

            cs.save_page_cache_entry(
                cdir,
                {
                    "schema_version": "1.0",
                    "doc_sha256_16": rot_sha16,
                    "profile": "balanced",
                    "page_num": p_idx + 1,
                    "routing_mode": "scanned_image",
                    "legacy_encoding": None,
                    "width_pt": round(float(page.rect.width), 2),
                    "height_pt": round(float(page.rect.height), 2),
                    "rotation_deg": rot_deg,
                    "is_2up_spread": False,
                    "lines": [
                        {
                            "bbox_pt": [200.0, 88.0, round(max_wx1, 2), 110.0],
                            "quad_pt": None,
                            "angle_deg": 0.0,
                            "text_nfc": sample_line,
                            "confidence": 0.96,
                            "column_index": 0,
                        }
                    ],
                    "mean_confidence": 0.96,
                    "complexity_flags": [],
                    "vision_override": None,
                    "updated_at_utc": cs.utc_now_iso(),
                },
            )
        out_doc.save(str(rot_out), garbage=4, deflate=True)

    rec = verifier.verify_outputs(
        source_pdf=rot_pdf,
        output_pdf=rot_out,
        profile="balanced",
        cache_dir=cdir,
        clean_temp_on_pass=False,
    )
    validate_against_schema(rec, "VerificationReceipt")
    assert rec["status"] == "PASS", f"Unexpected FAIL: {rec['errors']}"
    assert rec["exit_code"] == 0
    assert rec["alignment_audit"] is not None
    assert rec["alignment_audit"]["passed"] is True
    assert rec["alignment_audit"]["checked_pages"] == 2
    assert rec["alignment_audit"]["out_of_bounds_pages"] == []
    assert rec["alignment_audit"]["max_overflow_pt"] == 0.0
    assert rec["alignment_audit"]["word_core_ink_hit_rate"] is not None
    assert rec["alignment_audit"]["word_core_ink_hit_rate"] >= 0.60


def test_t028_dispatch_ocr_worker_offline_flag_and_narrow_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T028 (FR-001): _dispatch_ocr_worker_chunk MUST pass --offline when offline=True (worker_env_ready),
    MUST NOT retry without --offline on generic runtime worker errors (FileNotFoundError, cuda.empty_cache,
    Traceback), and MUST retry without --offline ONLY on explicit uv offline/missing-wheel resolution errors.
    """
    import _pdf_audit as audit

    monkeypatch.setenv("VPDF_OCR_MOCK_BACKEND", "0")
    monkeypatch.setattr(audit, "_find_uv_binary", lambda: "uv")

    pdf_path = tmp_path / "dummy.pdf"
    cache_dir = tmp_path / "cache"
    chunk_out = tmp_path / "chunk_0001.json"

    # 1. Worker runtime errors containing generic words ('cache', 'not found', 'resolve', 'network')
    #    MUST NOT trigger an online retry.
    for fake_stderr in (
        "FileNotFoundError: [Errno 2] No such file or directory: model not found",
        "AttributeError: module 'torch.cuda' has no attribute 'empty_cache'",
        "Traceback (most recent call last):\n  RuntimeError: failed to fetch token inside worker",
        "RuntimeError: network interface reset during inference",
        "ValueError: cannot resolve page rotation angle",
    ):
        calls: list[list[str]] = []

        def _fake_run_no_retry(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
            calls.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=fake_stderr)

        monkeypatch.setattr(subprocess, "run", _fake_run_no_retry)
        with pytest.raises(RuntimeError, match="OCR worker thất bại"):
            vpdf_ocr._dispatch_ocr_worker_chunk(
                pdf_path=pdf_path,
                chunk_pages=[1],
                profile="balanced",
                cache_dir=cache_dir,
                device="cpu",
                batch_size=8,
                password_env=None,
                chunk_out=chunk_out,
                offline=True,
                force_ocr=True,
            )
        assert len(calls) == 1, f"Unexpected online retry for stderr={fake_stderr!r}: {calls}"
        assert "--offline" in calls[0]
        assert "--force-ocr" in calls[0]

    # 2. Explicit uv offline resolution failure MUST retry once without --offline.
    for uv_err in (
        "error: Failed to fetch: `https://pypi.org/simple/pymupdf/`\n  Caused by: Network connectivity is disabled",
        "error: No solution found when resolving dependencies (because the cache is empty)",
        "error: Failed to download `torch==2.14.1+cu126`",
    ):
        calls_retry: list[list[str]] = []

        def _fake_run_retry(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
            calls_retry.append(list(cmd))
            if "--offline" in cmd:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=uv_err)
            return subprocess.CompletedProcess(cmd, 0, stdout='{"status": "OK"}', stderr="")

        monkeypatch.setattr(subprocess, "run", _fake_run_retry)
        res = vpdf_ocr._dispatch_ocr_worker_chunk(
            pdf_path=pdf_path,
            chunk_pages=[1],
            profile="balanced",
            cache_dir=cache_dir,
            device="cpu",
            batch_size=8,
            password_env=None,
            chunk_out=chunk_out,
            offline=True,
        )
        assert res == {"status": "OK"}
        assert len(calls_retry) == 2
        assert "--offline" in calls_retry[0]
        assert "--offline" not in calls_retry[1]


def test_t029_model_cache_lookup_and_weight_reuse_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T029 (FR-001): _check_local_models_cached and _ensure_persistent_vietocr_weights MUST share
    exact candidate paths (models/ + ~/.cache/vietocr/, skipping volatile %TEMP%) and > 1_000_000 byte threshold.
    """
    import urllib.request
    import _pdf_audit as audit
    import ocr_engine_worker as worker

    fake_home = tmp_path / "fake_home"
    fake_temp = tmp_path / "fake_temp"
    fake_cache = tmp_path / "localappdata" / "cache"
    for d in (fake_home, fake_temp, fake_cache):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setenv("VPDF_CACHE_DIR", str(fake_cache))
    monkeypatch.setenv("TEMP", str(fake_temp))

    def _forbid_urlopen(*args: object, **kwargs: object) -> object:
        raise AssertionError(f"Unexpected network download attempt: {args!r}")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_urlopen)

    # 1. Volatile %TEMP% weight (even > 1 MB) MUST NOT count as persistent cache
    temp_weight = fake_temp / "vgg_seq2seq.pth"
    temp_weight.write_bytes(b"T" * 1_100_000)
    assert audit._check_local_models_cached("balanced") is False

    # 2. Tiny 2 KB corrupt stub in ~/.cache/vietocr/ MUST return models_ready=False
    home_vietocr = fake_home / ".cache" / "vietocr"
    home_vietocr.mkdir(parents=True, exist_ok=True)
    home_weight = home_vietocr / "vgg_seq2seq.pth"
    home_weight.write_bytes(b"X" * 2048)
    assert audit._check_local_models_cached("balanced") is False
    assert audit.find_cached_vietocr_weight("balanced") is None

    # 3. Valid > 1 MB weight in ~/.cache/vietocr/ MUST report models_ready=True AND be reused with 0 urlopen calls
    home_weight.write_bytes(b"W" * 1_050_000)
    assert audit._check_local_models_cached("balanced") is True
    cfg = worker._build_builtin_vietocr_config("balanced")
    worker._ensure_persistent_vietocr_weights("balanced", cfg)
    assert Path(cfg["weights"]).resolve() == home_weight.resolve()


def test_t030_verifier_zero_area_nonfinite_and_16_page_ink_cap(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """T030 (FR-013): Verify zero-area / non-finite word bboxes trigger FAIL Exit Code 6 AND
    a > 16-page scanned PDF caps alignment_audit.sampled_ink_pages at exactly 16 stratified pages.
    """
    import _verifier as verifier

    # 1. Zero-area and non-finite (NaN) word bounding boxes -> FAIL Exit Code 6
    src_1p = make_scanned_pdf(tmp_path / "geom_bad_1p.pdf", page_texts=[["Trang kiểm định"]], dpi=72)
    orig_get_text = pymupdf.Page.get_text
    for label, fake_word in (
        ("zero_area", (50.0, 50.0, 50.0, 62.0, "ZeroW", 0, 0, 0)),
        ("nan_coord", (float("nan"), 50.0, 120.0, 62.0, "NanW", 0, 0, 0)),
    ):
        def _fake_get_text(self: pymupdf.Page, option: str = "text", *args: object, **kwargs: object) -> object:
            if option == "words":
                return [fake_word]
            return orig_get_text(self, option, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(pymupdf.Page, "get_text", _fake_get_text)
            rec_bad = verifier.verify_outputs(
                source_pdf=src_1p,
                output_pdf=src_1p,
                profile="balanced",
                clean_temp_on_pass=False,
            )
        validate_against_schema(rec_bad, "VerificationReceipt")
        assert rec_bad["status"] == "FAIL", f"Expected FAIL for {label}"
        assert rec_bad["exit_code"] == 6, f"Expected Exit 6 for {label}"
        assert rec_bad["alignment_audit"]["passed"] is False
        assert rec_bad["alignment_audit"]["out_of_bounds_pages"] == [1]

    # 2. 20-page scanned PDF (> 16 pages) -> len(sampled_ink_pages) == 16 stratified pages
    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }
    src_20p = make_scanned_pdf(
        tmp_path / "ink_cap_20p.pdf",
        page_texts=[[f"CHƯƠNG {i}: TRANG MỰC IN SỐ {i}", f"Nội dung kiểm tra trang {i}."] for i in range(1, 21)],
        dpi=72,
    )
    r_20 = _run_cli(
        ["run", "--pdf", str(src_20p), "--format", "pdf", "--out-pdf", str(tmp_path / "ink_cap_20p_ocr.pdf")],
        env_extra=env,
    )
    assert r_20.returncode == 0, f"stderr={r_20.stderr}\nstdout={r_20.stdout}"
    rec_20 = json.loads(r_20.stdout)
    validate_against_schema(rec_20, "VerificationReceipt")
    aa_20 = rec_20["alignment_audit"]
    assert aa_20 is not None
    assert aa_20["passed"] is True
    assert aa_20["checked_pages"] == 20
    assert len(aa_20["sampled_ink_pages"]) == 16
    assert aa_20["sampled_ink_pages"][0] == 1
    assert aa_20["sampled_ink_pages"][-1] == 20
    assert aa_20["sampled_ink_pages"] == sorted(set(aa_20["sampled_ink_pages"]))


def test_t032_split_2up_alignment_audit_ink_hit_and_passthrough(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path]
) -> None:
    """T032 (FR-010): _audit_pdf_alignment in --split-2up mode MUST map each output page back to its
    source PageCacheEntry (2 pages per spread, 1 per non-spread) so OCR split halves are ink-audited
    (FAIL Exit Code 6 on misaligned overlay) and pass-through clean_unicode pages are not falsely
    flagged for > 6.0 pt overflow.
    """
    import _pdf_layer_writer as writer
    import _verifier as verifier
    from conftest import _write_unicode_lines

    spread_w, spread_h = 840.0, 595.0
    left_lines_spec = [
        (50.0, 100.0, "CHƯƠNG 1: NỘI DUNG TRANG TRÁI", 14.0),
        (50.0, 130.0, "Đoạn văn bên trái chứa dấu tiếng Việt ắ ặ ể ỗ ự đ.", 12.0),
        (50.0, 160.0, "Dòng mực in thứ hai để bảo đảm mật độ mực trên 96 DPI.", 12.0),
        (50.0, 190.0, "Dòng mực in thứ ba giữ nửa dưới trang trắng hoàn toàn.", 12.0),
    ]
    right_lines_spec = [
        (470.0, 100.0, "CHƯƠNG 2: NỘI DUNG TRANG PHẢI", 14.0),
        (470.0, 130.0, "Đoạn văn bên phải chứa dấu tiếng Việt ắ ặ ể ỗ ự đ.", 12.0),
        (470.0, 160.0, "Dòng mực in thứ hai trên trang phải ở nửa trên.", 12.0),
        (470.0, 190.0, "Dòng mực in thứ ba giữ vùng lề dưới màu trắng sạch.", 12.0),
    ]
    all_specs = left_lines_spec + right_lines_spec

    # Render spread image and measure exact bounding boxes of the rendered lines
    vec_doc = pymupdf.open()
    vp = vec_doc.new_page(width=spread_w, height=spread_h)
    vp.draw_rect(vp.rect, color=None, fill=(1.0, 1.0, 1.0))
    _write_unicode_lines(vp, all_specs)
    spread_png = vp.get_pixmap(dpi=120, alpha=False).tobytes("png")
    measured_lines: list[dict[str, object]] = []
    for blk in vp.get_text("dict").get("blocks", []):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            txt = "".join(sp.get("text", "") for sp in ln.get("spans", [])).strip()
            if not txt:
                continue
            bx0, by0, bx1, by1 = (float(v) for v in ln["bbox"])
            measured_lines.append(
                {
                    "bbox_pt": [round(bx0, 2), round(by0, 2), round(bx1, 2), round(by1, 2)],
                    "quad_pt": None,
                    "angle_deg": 0.0,
                    "text_nfc": txt,
                    "confidence": 0.96,
                    "column_index": 0 if bx0 < spread_w * 0.5 else 1,
                }
            )
    vec_doc.close()
    assert len(measured_lines) >= 8

    def _build_spread_plus_clean_pdf(path: Path) -> Path:
        doc = pymupdf.open()
        p1 = doc.new_page(width=spread_w, height=spread_h)
        p1.insert_image(p1.rect, stream=spread_png)
        p2 = doc.new_page(width=595.0, height=842.0)
        # Pass-through clean_unicode page with a word intentionally extending > 6.0 pt past page.rect.x1
        _write_unicode_lines(
            p2,
            [(480.0, 100.0, "TừRấtDàiTrànBiênPhảiHơn6pt", 18.0)],
            render_mode=0,
        )
        doc.save(str(path), garbage=4, deflate=True)
        doc.close()
        return path

    # (a) Aligned --split-2up OCR PDF + overflowing pass-through clean_unicode page
    src_aligned = _build_spread_plus_clean_pdf(tmp_path / "split_2up_aligned_src.pdf")
    out_aligned = tmp_path / "split_2up_aligned_out.pdf"
    sha_aligned = cs.sha256_file(src_aligned)[:16]
    cdir_aligned = cs.get_doc_cache_dir(sha_aligned, "balanced", create=True)
    entry_p1_aligned = {
        "schema_version": "1.0",
        "doc_sha256_16": sha_aligned,
        "profile": "balanced",
        "page_num": 1,
        "routing_mode": "scanned_image",
        "legacy_encoding": None,
        "width_pt": spread_w,
        "height_pt": spread_h,
        "rotation_deg": 0,
        "is_2up_spread": True,
        "lines": measured_lines,
        "mean_confidence": 0.96,
        "complexity_flags": [],
        "vision_override": None,
        "updated_at_utc": cs.utc_now_iso(),
    }
    entry_p2_clean = {
        "schema_version": "1.0",
        "doc_sha256_16": sha_aligned,
        "profile": "balanced",
        "page_num": 2,
        "routing_mode": "clean_unicode",
        "legacy_encoding": None,
        "width_pt": 595.0,
        "height_pt": 842.0,
        "rotation_deg": 0,
        "is_2up_spread": False,
        "lines": [],
        "mean_confidence": 1.0,
        "complexity_flags": [],
        "vision_override": None,
        "updated_at_utc": cs.utc_now_iso(),
    }
    cs.save_page_cache_entry(cdir_aligned, entry_p1_aligned)
    cs.save_page_cache_entry(cdir_aligned, entry_p2_clean)

    writer.write_searchable_pdf(
        src_aligned,
        out_aligned,
        {1: entry_p1_aligned, 2: entry_p2_clean},
        split_2up=True,
    )
    # Inject a word genuinely extending > 6.0 pt past page.rect.x1 on pass-through clean_unicode page 3
    # (show_pdf_page clips Form XObjects, so injecting directly onto out_aligned[2] simulates an unclipped
    # pass-through word on a split PDF and proves _audit_pdf_alignment does not false-flag it).
    out_aligned_patched = tmp_path / "split_2up_aligned_out_patched.pdf"
    with pymupdf.open(str(out_aligned)) as od:
        assert od.page_count == 3
        _write_unicode_lines(
            od[2],
            [(520.0, 140.0, "TừVượtBiênPassThroughHơn6pt", 18.0)],
            render_mode=0,
        )
        p3_words = od[2].get_text("words", clip=pymupdf.INFINITE_RECT())
        assert any(float(w[2]) > od[2].rect.x1 + 6.0 for w in p3_words)
        od.save(str(out_aligned_patched), garbage=4, deflate=True)

    rec_ok = verifier.verify_outputs(
        source_pdf=src_aligned,
        output_pdf=out_aligned_patched,
        profile="balanced",
        cache_dir=cdir_aligned,
        expect_split_2up=True,
        geometry_mode="split_2up",
        clean_temp_on_pass=False,
    )
    validate_against_schema(rec_ok, "VerificationReceipt")
    assert rec_ok["status"] == "PASS", f"Unexpected FAIL: {rec_ok['errors']}"
    assert rec_ok["exit_code"] == 0
    assert rec_ok["page_count_after"] == 3
    aa_ok = rec_ok["alignment_audit"]
    assert aa_ok is not None
    assert aa_ok["passed"] is True
    assert aa_ok["out_of_bounds_pages"] == []
    assert len(aa_ok["sampled_ink_pages"]) == 2
    assert aa_ok["sampled_ink_pages"] == [1, 2]
    assert aa_ok["word_core_ink_hit_rate"] is not None
    assert aa_ok["word_core_ink_hit_rate"] >= 0.60

    # (b) Misaligned --split-2up OCR PDF: invisible OCR lines placed on white margin areas inside page.rect
    src_mis = _build_spread_plus_clean_pdf(tmp_path / "split_2up_misaligned_src.pdf")
    out_mis = tmp_path / "split_2up_misaligned_out.pdf"
    sha_mis = cs.sha256_file(src_mis)[:16]
    cdir_mis = cs.get_doc_cache_dir(sha_mis, "balanced", create=True)
    misaligned_lines = [
        {
            "bbox_pt": [60.0, 500.0, 340.0, 520.0],
            "quad_pt": None,
            "angle_deg": 0.0,
            "text_nfc": "Chữ đặt lệch trên lề trắng nửa trái",
            "confidence": 0.95,
            "column_index": 0,
        },
        {
            "bbox_pt": [480.0, 500.0, 760.0, 520.0],
            "quad_pt": None,
            "angle_deg": 0.0,
            "text_nfc": "Chữ đặt lệch trên lề trắng nửa phải",
            "confidence": 0.95,
            "column_index": 1,
        },
    ]
    entry_p1_mis = {
        **entry_p1_aligned,
        "doc_sha256_16": sha_mis,
        "lines": misaligned_lines,
    }
    entry_p2_mis = {
        **entry_p2_clean,
        "doc_sha256_16": sha_mis,
    }
    cs.save_page_cache_entry(cdir_mis, entry_p1_mis)
    cs.save_page_cache_entry(cdir_mis, entry_p2_mis)

    writer.write_searchable_pdf(
        src_mis,
        out_mis,
        {1: entry_p1_mis, 2: entry_p2_mis},
        split_2up=True,
    )
    rec_fail = verifier.verify_outputs(
        source_pdf=src_mis,
        output_pdf=out_mis,
        profile="balanced",
        cache_dir=cdir_mis,
        expect_split_2up=True,
        geometry_mode="split_2up",
        clean_temp_on_pass=False,
    )
    validate_against_schema(rec_fail, "VerificationReceipt")
    assert rec_fail["status"] == "FAIL"
    assert rec_fail["exit_code"] == 6
    aa_fail = rec_fail["alignment_audit"]
    assert aa_fail is not None
    assert aa_fail["passed"] is False
    assert aa_fail["out_of_bounds_pages"] == []
    assert aa_fail["max_overflow_pt"] == 0.0
    assert len(aa_fail["sampled_ink_pages"]) >= 1
    assert aa_fail["word_core_ink_hit_rate"] is not None
    assert aa_fail["word_core_ink_hit_rate"] < 0.60


def test_t033_non_split_target_pages_subset_ignores_untouched_pages(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path]
) -> None:
    """T033 (FR-010): In non-split mode with target_pages subset (e.g., --pages 1),
    _audit_pdf_alignment MUST guard untouched non-target pages so they are not defaulted
    to scanned_image (neither flagged for > 6.0 pt overflow nor sampled in sampled_ink_pages).
    """
    import _pdf_layer_writer as writer
    import _verifier as verifier
    from conftest import _write_unicode_lines

    page_w, page_h = 595.0, 842.0
    p1_specs = [
        (60.0, 100.0, "CHƯƠNG 1: TRANG QUÉT CẦN OCR", 14.0),
        (60.0, 130.0, "Đoạn văn tiếng Việt chứa dấu ắ ặ ể ỗ ự đ.", 12.0),
        (60.0, 160.0, "Dòng mực in thứ hai để bảo đảm mật độ mực trên 96 DPI.", 12.0),
        (60.0, 190.0, "Dòng mực in thứ ba trên trang mục tiêu số một.", 12.0),
    ]

    vec_doc = pymupdf.open()
    vp = vec_doc.new_page(width=page_w, height=page_h)
    vp.draw_rect(vp.rect, color=None, fill=(1.0, 1.0, 1.0))
    _write_unicode_lines(vp, p1_specs)
    p1_png = vp.get_pixmap(dpi=120, alpha=False).tobytes("png")
    measured_lines: list[dict[str, object]] = []
    for blk in vp.get_text("dict").get("blocks", []):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            txt = "".join(sp.get("text", "") for sp in ln.get("spans", [])).strip()
            if not txt:
                continue
            bx0, by0, bx1, by1 = (float(v) for v in ln["bbox"])
            measured_lines.append(
                {
                    "bbox_pt": [round(bx0, 2), round(by0, 2), round(bx1, 2), round(by1, 2)],
                    "quad_pt": None,
                    "angle_deg": 0.0,
                    "text_nfc": txt,
                    "confidence": 0.97,
                    "column_index": 0,
                }
            )
    vec_doc.close()
    assert len(measured_lines) >= 4

    src_pdf = tmp_path / "subset_pages_src.pdf"
    out_pdf = tmp_path / "subset_pages_out.pdf"
    doc = pymupdf.open()
    # Page 1: scanned image page (target)
    p1 = doc.new_page(width=page_w, height=page_h)
    p1.insert_image(p1.rect, stream=p1_png)
    # Page 2: untouched clean_unicode page with a word overflowing > 6.0 pt beyond page.rect
    # AND a word sitting over white margin (so without the guard it triggers both OOB and ink sampling).
    p2 = doc.new_page(width=page_w, height=page_h)
    _write_unicode_lines(
        p2,
        [
            (520.0, 140.0, "TừTrànBiênTrangKhôngMụcTiêuHơn6pt", 18.0),
            (60.0, 700.0, "ChữTrênLềTrắngKhôngThuộcTrangĐích", 12.0),
        ],
        render_mode=0,
    )
    p2_words = p2.get_text("words", clip=pymupdf.INFINITE_RECT())
    assert any(float(w[2]) > p2.rect.x1 + 6.0 for w in p2_words)
    doc.save(str(src_pdf), garbage=4, deflate=True)
    doc.close()

    sha16 = cs.sha256_file(src_pdf)[:16]
    cdir = cs.get_doc_cache_dir(sha16, "balanced", create=True)
    entry_p1 = {
        "schema_version": "1.0",
        "doc_sha256_16": sha16,
        "profile": "balanced",
        "page_num": 1,
        "routing_mode": "scanned_image",
        "legacy_encoding": None,
        "width_pt": page_w,
        "height_pt": page_h,
        "rotation_deg": 0,
        "is_2up_spread": False,
        "lines": measured_lines,
        "mean_confidence": 0.97,
        "complexity_flags": [],
        "vision_override": None,
        "updated_at_utc": cs.utc_now_iso(),
    }
    # Populate cache ONLY for page 1, matching a real `run --pages 1`
    cs.save_page_cache_entry(cdir, entry_p1)

    writer.write_searchable_pdf(
        src_pdf,
        out_pdf,
        {1: entry_p1},
        target_pages=[1],
    )

    rec = verifier.verify_outputs(
        source_pdf=src_pdf,
        output_pdf=out_pdf,
        profile="balanced",
        target_pages=[1],
        cache_dir=cdir,
        clean_temp_on_pass=False,
    )
    validate_against_schema(rec, "VerificationReceipt")
    assert rec["status"] == "PASS", f"Unexpected FAIL: {rec['errors']}"
    assert rec["exit_code"] == 0
    aa = rec["alignment_audit"]
    assert aa is not None
    assert aa["passed"] is True
    assert aa["out_of_bounds_pages"] == []
    assert aa["sampled_ink_pages"] == [1]
    assert aa["word_core_ink_hit_rate"] is not None
    assert aa["word_core_ink_hit_rate"] >= 0.60


def test_us2_v120_verifier_retained_invisible_ocr_min_page_ink_hit_and_immunity(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path]
) -> None:
    """T012 (FR-005, FR-006, SC-003):
    - Audits retained clean_unicode full-image invisible-OCR scan pages within target_pages
      (both standard and --split-2up) without applying 6.0pt newly-written cropbox rule to them
    - Computes min_page_ink_hit_rate across sampled pages with >= 20 eligible words
    - Fails Exit Code 6 (and blocks --in-place swap) when min_page_ink_hit_rate < 0.65 even when
      aggregate word_core_ink_hit_rate >= 0.85
    - Ignores sparse <20-word pages (min_page_ink_hit_rate=None), blank pages, born-digital
      visible-text pages (even over >=85% full-bleed images), and out-of-scope --pages.
    """
    import _pdf_layer_writer as writer
    import _verifier as verifier
    from conftest import _render_text_to_png_bytes, _write_unicode_lines

    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }

    pw, ph = 595.0, 842.0
    # 24 words rendered visibly onto top half of scan image (y=90..190)
    top_24_specs = [
        (72.0, 90.0, "Một hai ba bốn năm sáu bảy tám chín mười mười một", 12.0),
        (72.0, 120.0, "Văn bản tiếng Việt chuẩn dấu ắ ặ ể ỗ ự đ trên ảnh quét", 12.0),
        (72.0, 150.0, "Nội dung bổ sung bảo đảm mật độ mực trên phần đầu trang giấy", 12.0),
    ]
    aligned_png = _render_text_to_png_bytes(top_24_specs, width=pw, height=ph, dpi=96)
    misaligned_24_specs = [
        (72.0, 560.0, "Một hai ba bốn năm sáu bảy tám chín mười mười một", 12.0),
        (72.0, 590.0, "Văn bản tiếng Việt ẩn đặt lệch hoàn toàn xuống lề trắng phía dưới", 12.0),
    ]

    # Measure aligned lines for accurate cache entries
    vec_doc = pymupdf.open()
    vp = vec_doc.new_page(width=pw, height=ph)
    _write_unicode_lines(vp, top_24_specs)
    measured_aligned_lines: list[dict[str, object]] = []
    for blk in vp.get_text("dict").get("blocks", []):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            txt = "".join(sp.get("text", "") for sp in ln.get("spans", [])).strip()
            if txt:
                bx0, by0, bx1, by1 = (float(v) for v in ln["bbox"])
                measured_aligned_lines.append(
                    {
                        "bbox_pt": [round(bx0, 2), round(by0, 2), round(bx1, 2), round(by1, 2)],
                        "quad_pt": None,
                        "angle_deg": 0.0,
                        "text_nfc": txt,
                        "confidence": 0.98,
                        "column_index": 0,
                    }
                )
    vec_doc.close()

    def _entry(sha16: str, pnum: int, mode: str, lines: list[dict[str, object]], w: float = pw, h: float = ph) -> dict[str, object]:
        return {
            "schema_version": "1.0",
            "doc_sha256_16": sha16,
            "profile": "balanced",
            "page_num": pnum,
            "routing_mode": mode,
            "legacy_encoding": None,
            "width_pt": w,
            "height_pt": h,
            "rotation_deg": 0,
            "is_2up_spread": w > h * 1.25,
            "lines": lines,
            "mean_confidence": 0.98,
            "complexity_flags": [],
            "vision_override": None,
            "updated_at_utc": cs.utc_now_iso(),
        }

    # 1. Retained clean_unicode full-image invisible-OCR page (misaligned) MUST be audited and FAIL Exit 6
    src_retained = tmp_path / "retained_misaligned_clean.pdf"
    with pymupdf.open() as doc:
        p1 = doc.new_page(width=pw, height=ph)
        p1.insert_image(p1.rect, stream=aligned_png)
        _write_unicode_lines(p1, misaligned_24_specs, render_mode=3)
        doc.save(str(src_retained), garbage=4, deflate=True)

    sha_ret = cs.sha256_file(src_retained)
    ret_bytes_before = src_retained.read_bytes()
    cdir_ret = cs.get_doc_cache_dir(sha_ret[:16], "balanced", create=True)
    cs.save_page_cache_entry(cdir_ret, _entry(sha_ret[:16], 1, "clean_unicode", []))

    rec_ret = verifier.verify_outputs(
        source_pdf=src_retained,
        output_pdf=src_retained,
        profile="balanced",
        cache_dir=cdir_ret,
        clean_temp_on_pass=False,
    )
    validate_against_schema(rec_ret, "VerificationReceipt")
    assert rec_ret["status"] == "FAIL"
    assert rec_ret["exit_code"] == 6
    aa_ret = rec_ret["alignment_audit"]
    assert aa_ret is not None
    assert aa_ret["sampled_ink_pages"] == [1]
    assert aa_ret["min_page_ink_hit_rate"] is not None
    assert aa_ret["min_page_ink_hit_rate"] < 0.65
    assert aa_ret["passed"] is False

    # --in-place export MUST be blocked on FAIL Exit 6 and leave source untouched
    r_ip_ret = _run_cli(["export", "--pdf", str(src_retained), "--format", "pdf", "--in-place"], env_extra=env)
    assert r_ip_ret.returncode == 6, f"expected 6, got {r_ip_ret.returncode}: {r_ip_ret.stdout}"
    rec_ip_ret = json.loads(r_ip_ret.stdout)
    validate_against_schema(rec_ip_ret, "VerificationReceipt")
    assert rec_ip_ret["status"] == "FAIL"
    assert rec_ip_ret["source_untouched"] is True
    assert src_retained.read_bytes() == ret_bytes_before

    # 2. Multi-page PDF where aggregate word_core_ink_hit_rate >= 0.85 (6 aligned pages)
    #    but 1 page (>= 20 words) scores < 0.65 -> FAIL Exit 6 on min_page_ink_hit_rate!
    src_masked = tmp_path / "high_avg_one_bad_page_7p.pdf"
    with pymupdf.open() as doc:
        for idx in range(7):
            pg = doc.new_page(width=pw, height=ph)
            pg.insert_image(pg.rect, stream=aligned_png)
            if idx < 6:
                _write_unicode_lines(pg, top_24_specs, render_mode=3)
            else:
                _write_unicode_lines(pg, misaligned_24_specs, render_mode=3)
        doc.save(str(src_masked), garbage=4, deflate=True)

    sha_mask = cs.sha256_file(src_masked)
    mask_bytes_before = src_masked.read_bytes()
    cdir_mask = cs.get_doc_cache_dir(sha_mask[:16], "balanced", create=True)
    for pnum in range(1, 8):
        cs.save_page_cache_entry(cdir_mask, _entry(sha_mask[:16], pnum, "clean_unicode", []))

    r_mask_ip = _run_cli(["export", "--pdf", str(src_masked), "--format", "pdf", "--in-place"], env_extra=env)
    assert r_mask_ip.returncode == 6, f"expected 6, got {r_mask_ip.returncode}: {r_mask_ip.stdout}"
    rec_mask = json.loads(r_mask_ip.stdout)
    validate_against_schema(rec_mask, "VerificationReceipt")
    aa_mask = rec_mask["alignment_audit"]
    assert aa_mask is not None
    assert aa_mask["word_core_ink_hit_rate"] is not None
    assert aa_mask["word_core_ink_hit_rate"] >= 0.85, f"Expected aggregate >= 0.85, got {aa_mask['word_core_ink_hit_rate']}"
    assert aa_mask["min_page_ink_hit_rate"] is not None
    assert aa_mask["min_page_ink_hit_rate"] < 0.65
    assert aa_mask["passed"] is False
    assert any("min_page_ink_hit_rate" in err for err in rec_mask["errors"])
    assert rec_mask["source_untouched"] is True
    assert src_masked.read_bytes() == mask_bytes_before

    # 3. Retained clean_unicode invisible-OCR spread in --split-2up mode MUST be ink-audited & FAIL Exit 6
    spread_w, spread_h = 842.0, 595.0
    spread_ink_png = _render_text_to_png_bytes(
        [
            (50.0, 80.0, "CHƯƠNG TRÁI MỰC IN TRÊN NỬA TRÊN", 13.0),
            (50.0, 110.0, "Dòng mực in bổ sung nửa trái của trang đôi.", 12.0),
            (470.0, 80.0, "CHƯƠNG PHẢI MỰC IN TRÊN NỬA TRÊN", 13.0),
            (470.0, 110.0, "Dòng mực in bổ sung nửa phải của trang đôi.", 12.0),
        ],
        width=spread_w,
        height=spread_h,
        dpi=96,
    )
    src_split_ret = tmp_path / "split_retained_inv_src.pdf"
    out_split_ret = tmp_path / "split_retained_inv_out.pdf"
    with pymupdf.open() as doc:
        sp = doc.new_page(width=spread_w, height=spread_h)
        sp.insert_image(sp.rect, stream=spread_ink_png)
        # Put 24 invisible words on white bottom area of left half + 24 on right half
        _write_unicode_lines(
            sp,
            [
                (40.0, 440.0, "Một hai ba bốn năm sáu bảy tám chín mười mười một", 10.0),
                (40.0, 465.0, "Lớp chữ ẩn bị lệch xuống vùng trắng nửa trái hoàn toàn", 10.0),
                (460.0, 440.0, "Một hai ba bốn năm sáu bảy tám chín mười mười một", 10.0),
                (460.0, 465.0, "Lớp chữ ẩn bị lệch xuống vùng trắng nửa phải hoàn toàn", 10.0),
            ],
            render_mode=3,
        )
        p_born = doc.new_page(width=pw, height=ph)
        p_born.insert_image(p_born.rect, stream=aligned_png)
        _write_unicode_lines(p_born, misaligned_24_specs, render_mode=0)  # visible text over full-bleed!
        doc.save(str(src_split_ret), garbage=4, deflate=True)

    sha_sp = cs.sha256_file(src_split_ret)[:16]
    cdir_sp = cs.get_doc_cache_dir(sha_sp, "balanced", create=True)
    e_sp1 = _entry(sha_sp, 1, "clean_unicode", [], w=spread_w, h=spread_h)
    e_sp2 = _entry(sha_sp, 2, "clean_unicode", [], w=pw, h=ph)
    cs.save_page_cache_entry(cdir_sp, e_sp1)
    cs.save_page_cache_entry(cdir_sp, e_sp2)
    writer.write_searchable_pdf(src_split_ret, out_split_ret, {1: e_sp1, 2: e_sp2}, split_2up=True)

    rec_sp = verifier.verify_outputs(
        source_pdf=src_split_ret,
        output_pdf=out_split_ret,
        profile="balanced",
        cache_dir=cdir_sp,
        expect_split_2up=True,
        geometry_mode="split_2up",
        clean_temp_on_pass=False,
    )
    validate_against_schema(rec_sp, "VerificationReceipt")
    assert rec_sp["status"] == "FAIL"
    assert rec_sp["exit_code"] == 6
    aa_sp = rec_sp["alignment_audit"]
    assert aa_sp is not None
    # Split halves (pages 1, 2) sampled; born-digital visible-text page 3 EXCLUDED!
    assert aa_sp["sampled_ink_pages"] == [1, 2]
    assert aa_sp["min_page_ink_hit_rate"] is not None
    assert aa_sp["min_page_ink_hit_rate"] < 0.65
    assert aa_sp["passed"] is False

    # 4. Sparse (< 20 words) + blank + born-digital full-bleed visible-text + out-of-scope --pages -> PASS!
    src_immune = tmp_path / "verifier_immunity.pdf"
    with pymupdf.open() as doc:
        # Page 1: sparse < 20 words (5 words on ink) + retained invisible OCR -> eligible < 20 -> min_page_ink_hit_rate=None
        p1 = doc.new_page(width=pw, height=ph)
        p1.insert_image(p1.rect, stream=aligned_png)
        _write_unicode_lines(p1, [(72.0, 90.0, "Chú thích ngắn năm từ", 12.0)], render_mode=3)
        # Page 2: blank page
        doc.new_page(width=pw, height=ph)
        # Page 3: born-digital visible text (render_mode=0) over full-bleed image -> MUST NOT be sampled
        p3 = doc.new_page(width=pw, height=ph)
        p3.insert_image(p3.rect, stream=aligned_png)
        _write_unicode_lines(p3, misaligned_24_specs, render_mode=0)
        # Page 4: misaligned invisible-OCR page OUTSIDE target_pages=[1, 2, 3] -> MUST NOT fail!
        p4 = doc.new_page(width=pw, height=ph)
        p4.insert_image(p4.rect, stream=aligned_png)
        _write_unicode_lines(p4, misaligned_24_specs, render_mode=3)
        doc.save(str(src_immune), garbage=4, deflate=True)

    sha_imm = cs.sha256_file(src_immune)[:16]
    cdir_imm = cs.get_doc_cache_dir(sha_imm, "balanced", create=True)
    cs.save_page_cache_entry(cdir_imm, _entry(sha_imm, 1, "clean_unicode", []))
    cs.save_page_cache_entry(cdir_imm, _entry(sha_imm, 2, "blank", []))
    cs.save_page_cache_entry(cdir_imm, _entry(sha_imm, 3, "clean_unicode", []))

    rec_imm = verifier.verify_outputs(
        source_pdf=src_immune,
        output_pdf=src_immune,
        profile="balanced",
        target_pages=[1, 2, 3],
        cache_dir=cdir_imm,
        clean_temp_on_pass=False,
    )
    validate_against_schema(rec_imm, "VerificationReceipt")
    assert rec_imm["status"] == "PASS", f"Unexpected FAIL: {rec_imm['errors']}"
    assert rec_imm["exit_code"] == 0
    aa_imm = rec_imm["alignment_audit"]
    assert aa_imm is not None
    assert aa_imm["sampled_ink_pages"] == [1]  # only page 1; p2 blank, p3 visible, p4 out-of-scope
    assert aa_imm["min_page_ink_hit_rate"] is None  # < 20 eligible words on p1
    assert aa_imm["passed"] is True


def test_us3_v120_cli_version_flag_and_tool_version_on_all_json_envelopes(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path]
) -> None:
    """T014 (FR-011): Root --version and -V emit CliVersionInfo JSON (Exit 0) before
    subcommand validation, and ProbeReport, VerificationReceipt, and CliErrorEnvelope all carry
    tool_version == cs.TOOL_VERSION == '1.3.0'.
    """
    assert cs.TOOL_VERSION == "1.3.0"

    # 1. --version and -V exit 0 with canonical CliVersionInfo JSON
    for flag in ("--version", "-V"):
        res = _run_cli([flag])
        assert res.returncode == 0, f"{flag}: rc={res.returncode}, stderr={res.stderr}, stdout={res.stdout}"
        payload = json.loads(res.stdout)
        validate_against_schema(payload, "CliVersionInfo")
        assert payload == {
            "schema_version": "1.0",
            "tool": "v-pdf-ocr",
            "tool_version": "1.3.0",
        }

    env = {
        "VPDF_TEMP_DIR": str(isolated_vpdf_env["temp_dir"]),
        "VPDF_CACHE_DIR": str(isolated_vpdf_env["cache_dir"]),
        "VPDF_OCR_MOCK_BACKEND": "1",
    }

    # 2. ProbeReport carries tool_version == "1.3.0"
    src = make_scanned_pdf(tmp_path / "ver_trace.pdf", page_texts=[["Trang kiểm định phiên bản"]], dpi=72)
    r_probe = _run_cli(["probe", "--pdf", str(src)], env_extra=env)
    assert r_probe.returncode == 0, r_probe.stderr
    rep = json.loads(r_probe.stdout)
    validate_against_schema(rep, "ProbeReport")
    assert rep["tool_version"] == "1.3.0"

    # 3. VerificationReceipt (from run and verify) carries tool_version == "1.3.0"
    r_run = _run_cli(["run", "--pdf", str(src), "--format", "pdf"], env_extra=env)
    assert r_run.returncode == 0, r_run.stderr
    rec_run = json.loads(r_run.stdout)
    validate_against_schema(rec_run, "VerificationReceipt")
    assert rec_run["tool_version"] == "1.3.0"

    r_ver = _run_cli(
        ["verify", "--source-pdf", str(src), "--output-pdf", str(tmp_path / "ver_trace_ocr.pdf")],
        env_extra=env,
    )
    assert r_ver.returncode == 0, r_ver.stderr
    rec_ver = json.loads(r_ver.stdout)
    validate_against_schema(rec_ver, "VerificationReceipt")
    assert rec_ver["tool_version"] == "1.3.0"

    # 4. CliErrorEnvelope (missing file + argparse error) carries tool_version == "1.3.0"
    for bad_args in (["probe", "--pdf", str(tmp_path / "missing.pdf")], ["probe", "--bad-flag"]):
        r_err = _run_cli(bad_args, env_extra=env)
        assert r_err.returncode == 2
        err_env = json.loads(r_err.stdout)
        validate_against_schema(err_env, "CliErrorEnvelope")
        assert err_env["tool_version"] == "1.3.0"


def test_us3_v130_default_chunk_size_80_and_denoised_complexity_flags() -> None:
    """T014 (FR-008, FR-009, SC-005): Verify default run --chunk-size == 80, zero false
    math_formula flags on Vietnamese prose ('hòa tan'/'tan'/'gỗ lim'), zero false dense_table
    flags on 2-column numbered prose, and 100% detection on genuine formulas & >=3-col tables.
    """
    import ocr_engine_worker as worker

    # 1. Default run --chunk-size == 80
    args = vpdf_ocr.build_parser().parse_args(["run", "--pdf", "sample.pdf"])
    assert args.chunk_size == 80

    # 2. Dense Vietnamese prose packed with 'hòa tan', 'tan', 'gỗ lim', ranges & dates -> 0 math_formula
    vn_prose_lines = [
        {
            "bbox_pt": [40.0, 60.0 + i * 14.0, 270.0, 72.0 + i * 14.0],
            "text_nfc": (
                f"Dòng {i + 1}: Hoạt chất dễ hòa tan trong nước ấm, tan nhanh; gỗ lim xanh dài 5-7mm (2026-12-29)."
            ),
            "confidence": 0.96,
        }
        for i in range(60)
    ]
    assert "math_formula" not in worker.detect_complexity_flags(vn_prose_lines, 0.96)

    # 3. 2-column Vietnamese numbered prose (standalone list markers <= 18pt left of column text) -> 0 dense_table
    two_col_numbered: list[dict[str, object]] = []
    for row in range(10):
        ry = 80.0 + row * 18.0
        two_col_numbered.extend(
            [
                {"bbox_pt": [40.0, ry, 52.0, ry + 12.0], "text_nfc": f"{row + 1}.", "confidence": 0.95},
                {"bbox_pt": [60.0, ry, 250.0, ry + 12.0], "text_nfc": f"Mục trái {row + 1}", "confidence": 0.95},
                {"bbox_pt": [315.0, ry, 500.0, ry + 12.0], "text_nfc": f"Mục phải {row + 1}", "confidence": 0.95},
            ]
        )
    assert "dense_table" not in worker.detect_complexity_flags(two_col_numbered, 0.95)

    # 4. Genuine math formula page -> math_formula flagged
    math_lines = [
        {"bbox_pt": [50.0, 80.0, 360.0, 96.0], "text_nfc": "f(x) = sin(x) + cos(x) * 2", "confidence": 0.92},
        {"bbox_pt": [50.0, 105.0, 360.0, 121.0], "text_nfc": "dy/dx = 2x + 1", "confidence": 0.92},
        {"bbox_pt": [50.0, 130.0, 360.0, 146.0], "text_nfc": "lim_{x->0} tan(x) / x = 1", "confidence": 0.92},
        {"bbox_pt": [50.0, 155.0, 360.0, 171.0], "text_nfc": "y = log_2(n) + x^2", "confidence": 0.92},
    ]
    assert "math_formula" in worker.detect_complexity_flags(math_lines, 0.92)

    # 5. Genuine 3-column x 5-row structured table -> dense_table flagged
    table_lines: list[dict[str, object]] = []
    for r in range(5):
        ry = 100.0 + r * 20.0
        for c, cx0 in enumerate((60.0, 210.0, 370.0)):
            table_lines.append(
                {"bbox_pt": [cx0 + (r % 2) * 3.0, ry, cx0 + 100.0, ry + 14.0], "text_nfc": f"Giá trị {r}.{c}", "confidence": 0.95}
            )
    assert "dense_table" in worker.detect_complexity_flags(table_lines, 0.95)


def test_us3_v130_verifier_dark_crimson_cover_aligned_pass_vs_misaligned_fail_and_blank_guard(
    tmp_path: Path, isolated_vpdf_env: dict[str, Path]
) -> None:
    """T014 (FR-010, SC-006): VerificationReceipt.alignment_audit MUST pass aligned light-colored
    text over dark crimson covers (RGB(134, 25, 31)), fail Exit Code 6 on misaligned >=20-word
    layers over empty dark crimson background, and ignore solid dark blank pages cleanly.
    """
    import _verifier as verifier
    from conftest import _write_unicode_lines

    pw, ph = 595.0, 842.0
    crimson = (134.0 / 255.0, 25.0 / 255.0, 31.0 / 255.0)
    white = (1.0, 1.0, 1.0)
    title_24_specs = [
        (60.0, 140.0, "TỪ ĐIỂN CÂY THUỐC VÀ ĐỘNG VẬT LÀM THUỐC Ở VIỆT NAM", 13.0),
        (60.0, 175.0, "NHÀ XUẤT BẢN KHOA HỌC VÀ KỸ THUẬT HÀ NỘI TẬP MỘT", 13.0),
        (60.0, 210.0, "VIỆN DƯỢC LIỆU BỘ Y TẾ BIÊN SOẠN CHI TIẾT", 13.0),
    ]

    vec = pymupdf.open()
    vp = vec.new_page(width=pw, height=ph)
    vp.draw_rect(vp.rect, color=None, fill=crimson)
    _write_unicode_lines(vp, title_24_specs, render_mode=0, color=white)
    cover_png = vp.get_pixmap(dpi=120, alpha=False).tobytes("png")
    vec.close()

    # 1. Aligned white-on-crimson cover -> PASS
    p_cover_src = tmp_path / "crimson_cover_src.pdf"
    p_cover_ok = tmp_path / "crimson_cover_ok.pdf"
    with pymupdf.open() as d:
        pg = d.new_page(width=pw, height=ph)
        pg.insert_image(pg.rect, stream=cover_png)
        d.save(str(p_cover_src), garbage=4, deflate=True)

    with pymupdf.open(str(p_cover_src)) as d:
        _write_unicode_lines(d[0], title_24_specs, render_mode=3)
        d.save(str(p_cover_ok), garbage=4, deflate=True)

    rec_ok = verifier.verify_outputs(
        source_pdf=p_cover_src,
        output_pdf=p_cover_ok,
        profile="accurate",
        clean_temp_on_pass=False,
    )
    validate_against_schema(rec_ok, "VerificationReceipt")
    assert rec_ok["status"] == "PASS", f"Expected dark-cover PASS, got errors: {rec_ok['errors']}"
    assert rec_ok["exit_code"] == 0
    aa_ok = rec_ok["alignment_audit"]
    assert aa_ok is not None and aa_ok["passed"] is True
    assert aa_ok["min_page_ink_hit_rate"] is not None and aa_ok["min_page_ink_hit_rate"] >= 0.85

    # 2. Misaligned >=20 words on empty dark crimson bottom area -> FAIL Exit Code 6!
    p_cover_bad = tmp_path / "crimson_cover_misaligned.pdf"
    with pymupdf.open(str(p_cover_src)) as d:
        _write_unicode_lines(
            d[0],
            [
                (60.0, 560.0, "Một hai ba bốn năm sáu bảy tám chín mười mười một mười hai", 12.0),
                (60.0, 595.0, "Chữ ẩn đặt lệch trên vùng nền bìa đỏ sẫm trống không có chữ sáng", 12.0),
            ],
            render_mode=3,
        )
        d.save(str(p_cover_bad), garbage=4, deflate=True)

    rec_bad = verifier.verify_outputs(
        source_pdf=p_cover_src,
        output_pdf=p_cover_bad,
        profile="accurate",
        clean_temp_on_pass=False,
    )
    validate_against_schema(rec_bad, "VerificationReceipt")
    assert rec_bad["status"] == "FAIL"
    assert rec_bad["exit_code"] == 6
    aa_bad = rec_bad["alignment_audit"]
    assert aa_bad is not None and aa_bad["passed"] is False
    assert aa_bad["min_page_ink_hit_rate"] is not None and aa_bad["min_page_ink_hit_rate"] < 0.65

    # 3. Solid uniform dark crimson blank page -> (0, 0) via blank activity guard
    vec_b = pymupdf.open()
    vpb = vec_b.new_page(width=pw, height=ph)
    vpb.draw_rect(vpb.rect, color=None, fill=crimson)
    solid_dark_png = vpb.get_pixmap(dpi=72, alpha=False).tobytes("png")
    vec_b.close()
    with pymupdf.open() as d:
        pg = d.new_page(width=pw, height=ph)
        pg.insert_image(pg.rect, stream=solid_dark_png)
        assert verifier._page_words_core_ink_stats(pg, [(60.0, 100.0, 140.0, 114.0, "Word", 0, 0, 0)]) == (0, 0)









