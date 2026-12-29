# CLI & Exit Codes Reference: V-PDF OCR

## 1. Entrypoints

- **Coordinator CLI** *(host Python `>= 3.11` + `pymupdf>=1.24`)*:
  ```powershell
  python "<skill_dir>\scripts\vpdf_ocr.py" <subcommand> [options]
  ```
- **Isolated Optical OCR Worker** *(invoked internally via `uv run --python 3.12` for uncached scanned/corrupt pages)*:
  ```powershell
  uv run --python 3.12 "<skill_dir>\scripts\ocr_engine_worker.py" `
    --pdf "<path\to\input.pdf>" --pages "1-40" --profile balanced `
    --cache-dir "<cache_dir>" --device auto --batch-size 24 --out "<chunk.json>"
  ```
- **Stream Discipline**:
  - `stdout`: strictly UTF-8 without BOM machine-parseable JSON (`CliVersionInfo`, `ProbeReport`, `VerificationReceipt`, or `CliErrorEnvelope`), stamped uniformly with `"tool_version"` (`1.2.0`).
  - `stderr`: single-line JSON progress events (`{"event":"chunk_progress",...}`) and runtime diagnostics only.

---

## 2. Root Flags & Subcommand Reference

### `--version` / `-V` — CLI Version Traceability
```powershell
python "<skill_dir>\scripts\vpdf_ocr.py" --version
python "<skill_dir>\scripts\vpdf_ocr.py" -V
```
Exits with `Exit Code 0` before subcommand validation and emits `CliVersionInfo` (`references/schemas.json#/$defs/CliVersionInfo`):
```json
{
  "schema_version": "1.0",
  "tool": "v-pdf-ocr",
  "tool_version": "1.2.0"
}
```

### `probe` — Read-Only Pre-Flight Inspection
```powershell
python "<skill_dir>\scripts\vpdf_ocr.py" probe `
  --pdf "<path\to\input.pdf>" [--pages "1-10,25-30"] [--profile balanced|accurate] `
  [--force-ocr] [--password-env VPDF_PASSWORD] [--out "<temp\probe.json>"]
```
Emits `ProbeReport` (`references/schemas.json#/$defs/ProbeReport`, including `tool_version` and `prior_ocr_misaligned_layer`). Never modifies source PDF or downloads ML weights.
- **Automatic Book-Wide Misaligned Prior-OCR Detection**: On default `probe` (without `--force-ocr`), evaluates full-image (`>= 85%`) invisible-OCR (`>= 90%` invisible chars via `page.get_texttrace()`) target pages via **Signal A** (overflow contagion: `>= 5` anomalous pages representing `>= 2%`, or `>= 10%` when `>= 2` pages) and **Signal B** (stratified `<= 12`-page `96 DPI` grayscale check for `< 0.65` ink hit on `>= 20`-word pages OR median internal horizontal line white-space overhang `> max(18.0, 0.015 * page_w_pt)`). When triggered, sets `prior_ocr_misaligned_layer: true`, promotes all full-image invisible-OCR `clean_unicode` target pages to `corrupt_prior_ocr`, invalidates stale `clean_unicode`/`legacy_vn` cache entries while preserving OCR resume hits, and leaves born-digital visible-text pages (`render_mode=0`) untouched as `clean_unicode`.
- **Calibrated `estimates`**: Reports `estimates.device` as `"cuda"` (when CUDA is available) or `"cpu"` (never `"cuda_fp16"`), scaling runtime by `clamp(area_multiplier * line_density_multiplier, 0.5, 15.0)` where `line_density_multiplier = clamp(avg_prior_lines / 45.0, 1.0, 2.5)` for dense `> 45`-line/page books.
- Passing `--force-ocr` routes non-blank target pages directly to `corrupt_prior_ocr` (or keeps `scanned_image`), ignores stale `clean_unicode`/`legacy_vn` cache entries while preserving resumable OCR hits, and sets `force_ocr: true`, `prior_ocr_misaligned_layer: false`.

### `run` — End-to-End Resumable Chunked OCR + Export + Verify
```powershell
python "<skill_dir>\scripts\vpdf_ocr.py" run `
  --pdf "<path\to\input.pdf>" [--format pdf|md|txt|both] `
  [--out-pdf "<path>"] [--out-text "<path>"] `
  [--profile balanced|accurate] [--pages "<spec>"] `
  [--chunk-size 40] [--device auto|cuda|cpu] [--batch-size 24] `
  [--force-ocr] [--confirm-heavy] [--in-place] `
  [--allow-signed-copy] [--allow-unlock-copy] `
  [--deskew] [--split-2up] `
  [--password-env VPDF_PASSWORD] [--receipt-out "<temp\receipt.json>"]
```
- `--format both` produces `<stem>_ocr.pdf` **and** `<stem>.md`.
- Automatically propagates worker stripping (`corrupt_prior_ocr` persistence + full-extent `fill=False` redaction) whenever `prior_ocr_misaligned_layer == true` or `--force-ocr` is passed (always enforcing `/Sig` Exit `4` and `> 30`-page `--confirm-heavy` Exit `7`).
- When `runtime_readiness.worker_env_ready == true`, worker chunks run with built-in local `VietOCR` config and `uv run --offline` (`0` outbound network calls; retries without `--offline` only if cached wheels are missing during setup).
- Validates explicit `VPDF_FONT_PATH` early against Vietnamese NFC and semicolon (`U+003B` vs `U+037E`) round-trip checks, exiting `2` (`INVALID_FONT`) before writing outputs.
- Persists every completed page atomically to `%LOCALAPPDATA%\v-pdf-ocr\cache\<sha256_16>_<profile>\page_<NNNN>.json`.
- Emits `VerificationReceipt` (including `tool_version` and `alignment_audit` with `min_page_ink_hit_rate`) and cleans `%TEMP%\v-pdf-ocr\<sha256_8>\` ONLY when `status == "PASS"`.

### `export` — Zero-Re-OCR Deliverable Generation from Cache
```powershell
python "<skill_dir>\scripts\vpdf_ocr.py" export `
  --pdf "<path\to\input.pdf>" --format pdf|md|txt|both `
  [--profile balanced|accurate] [--pages "<spec>"] `
  [--out-pdf "<path>"] [--out-text "<path>"] `
  [--in-place] [--allow-signed-copy] [--allow-unlock-copy] `
  [--deskew] [--split-2up] [--password-env VPDF_PASSWORD] [--receipt-out "<receipt.json>"]
```
Fails cleanly with Exit Code `2` (`CACHE_INCOMPLETE`) listing `missing_pages` if any required scanned/corrupt page has not yet been cached.

### `verify` — Deterministic Post-Write Audit
```powershell
python "<skill_dir>\scripts\vpdf_ocr.py" verify `
  --source-pdf "<path\to\source.pdf>" [--output-pdf "<path\to\out_ocr.pdf>"] `
  [--output-text "<path\to\out.md>"] [--profile balanced|accurate] `
  [--pages "<spec>"] [--expect-split-2up] [--in-place-backup "<path\to\source.bak.pdf>"] `
  [--password-env VPDF_PASSWORD] [--out "<receipt.json>"]
```
Returns Exit Code `0` (`PASS`) or Exit Code `6` (`FAIL` with diagnostic `errors[]`). `alignment_audit` audits both newly OCR-embedded pages and retained `clean_unicode` full-image invisible-OCR scan pages within `target_pages` (standard and `--split-2up`), failing with `Exit Code 6` (and blocking `--in-place` swap) if `out_of_bounds_pages` is non-empty, aggregate `word_core_ink_hit_rate < 0.60`, or per-page `min_page_ink_hit_rate < 0.65` (computed across sampled pages with `>= 20` eligible words; `null` if none qualify).

### `render-flagged` — Opt-In Vision Staging PNG Renderer
```powershell
python "<skill_dir>\scripts\vpdf_ocr.py" render-flagged `
  --pdf "<path\to\input.pdf>" --pages "42,87" [--out-dir "<temp\v-pdf-ocr\...>"] `
  [--dpi 200] [--password-env VPDF_PASSWORD]
```
- Omitting `--out-dir` defaults to `%TEMP%\v-pdf-ocr\<sha256_8>\vision_staging` (or `$VPDF_TEMP_DIR\<sha256_8>\vision_staging`).
- Passing any `--out-dir` resolving outside `%TEMP%\v-pdf-ocr` (or `$VPDF_TEMP_DIR`) is rejected immediately with Exit Code `2` (`INVALID_INPUT`).

### `apply-vision-patch` — Merge User-Approved Vision Overrides
```powershell
python "<skill_dir>\scripts\vpdf_ocr.py" apply-vision-patch `
  --pdf "<path\to\input.pdf>" --patch "<temp\vision_patch.json>" `
  [--profile balanced|accurate] [--re-export md|txt|both] `
  [--out-text "<path>"] [--password-env VPDF_PASSWORD] [--receipt-out "<receipt.json>"]
```
- `--re-export` defaults to `md`; `--re-export both` exports **both `.md` and `.txt`** (distinct from `run`/`export --format both` = `pdf + md`).
- When `VisionPagePatch.plain_text_nfc` is `null` or omitted, `VisionOverride.plain_text_nfc` is derived deterministically by stripping Markdown syntax from `markdown_nfc` (normalized to Unicode NFC).

---

## 3. Exit Code Matrix (`V-PDF` Family Standard)

| Exit Code | Constant | `error_code` / Payload | Required Action |
| :---: | :--- | :--- | :--- |
| `0` | `EXIT_OK` | `CliVersionInfo` / `ProbeReport` / `VerificationReceipt (PASS)` | Operation succeeded and verified. |
| `2` | `EXIT_INVALID_INPUT` | `INVALID_INPUT`, `INVALID_FONT`, `CACHE_INCOMPLETE`, `PATCH_HASH_MISMATCH` | Stop and report exact input/font/path/cache validation error in Vietnamese. |
| `3` | `EXIT_AUTH_OR_PERMISSION_BLOCKED` | `AUTH_OR_PERMISSION_BLOCKED`, `MODIFY_PERMISSION_RESTRICTED` | Prompt user for ephemeral session password (`--password-env VPDF_PASSWORD`) or confirm `--allow-unlock-copy`. |
| `4` | `EXIT_SIGNATURE_CONSENT_REQUIRED` | `SIGNATURE_CONSENT_REQUIRED`, `SIGNATURE_IN_PLACE_FORBIDDEN` | Permanently refuse `--in-place`; warn in Vietnamese and require explicit confirmation + `--allow-signed-copy`. |
| `5` | `EXIT_FILE_LOCKED` | `FILE_LOCKED` (`WinError 32`) | Target file is open/locked (untouched). Prompt user to close viewer & reply *"thử lại"* or *"lưu tên mới"*. |
| `6` | `EXIT_VERIFICATION_FAILED` | `VerificationReceipt (FAIL)` | Block handoff, retain `%TEMP%` diagnostics, surface `receipt.errors`. |
| `7` | `EXIT_HEAVY_OR_SETUP_CONSENT_REQUIRED` | `HEAVY_OR_SETUP_CONSENT_REQUIRED` | Present pre-flight Vietnamese summary (page routing counts, runtime estimate, `balanced`/`accurate` profile) and await approval before `--confirm-heavy`. |

---

## 4. Environment Variables

| Variable | Purpose |
| :--- | :--- |
| `VPDF_PASSWORD` *(or `--password-env <VAR>`)* | Ephemeral session PDF open password; clear immediately via `Remove-Item Env:VPDF_PASSWORD`; never logged or persisted. |
| `VPDF_TEMP_DIR` | Overrides default `%TEMP%\v-pdf-ocr` ephemeral session root. |
| `VPDF_CACHE_DIR` | Overrides default `%LOCALAPPDATA%\v-pdf-ocr\cache` persistent per-page checkpoint root. |
| `VPDF_FONT_PATH` | Explicit Unicode TrueType `.ttf` path covering Vietnamese `U+1EA0–U+1EF9`. |
| `VPDF_OCR_MOCK_BACKEND` | Offline test-only mock hook (`1`) bypassing ML weight downloads in automated regression suites. |

---

## 5. Canonical Vietnamese Safety Message Templates

### Exit Code `4` — Chữ ký số (`/Sig`)
> ⚠️ **Phát hiện chữ ký số trong tệp PDF**: Tạo bản sao Searchable PDF (`<tên_gốc>_ocr.pdf`) sẽ làm **mất hiệu lực chữ ký số trên bản sao** (tệp gốc vẫn giữ nguyên vẹn 100%, tuyệt đối không hỗ trợ `--in-place`). Bạn có muốn tiếp tục tạo bản sao không còn chữ ký số hợp lệ không?

### Exit Code `3` — Mật khẩu / Giới hạn quyền chỉnh sửa
> 🔐 **Tệp PDF được bảo vệ**: Tệp yêu cầu mật khẩu mở (hoặc giới hạn quyền chỉnh sửa). Vui lòng nhập mật khẩu tạm cho phiên này (hệ thống chỉ truyền qua biến môi trường tạm và xóa ngay sau khi xong, tuyệt đối không lưu đĩa hay in nhật ký) / xác nhận cho phép xuất bản sao mở khóa mới.

### Exit Code `5` — Khóa ghi tệp (`WinError 32`)
> 🔒 **Tệp đích đang bị khóa ghi (`WinError 32`)**: Tệp `<tên_đích>` hiện đang mở trong trình đọc PDF hoặc đang đồng bộ Google DriveFS (dữ liệu hiện có vẫn nguyên vẹn). Vui lòng đóng tệp rồi nhắn **"thử lại"**, hoặc nhắn **"lưu tên mới"** để xuất sang tệp khác.

### Exit Code `7` — Tác vụ OCR nặng (`> 30` trang) hoặc tải mô hình lần đầu
> 📄 **Khảo sát trước khi OCR (`probe`)**:
> - Tổng số trang: `<N>` (`<clean>` trang chữ Unicode sạch giữ nguyên, `<legacy>` trang font cũ `TCVN3`/`VNI` chuyển mã trực tiếp, `<ocr>` trang scan/OCR hỏng cần nhận dạng, `<blank>` trang trắng; đã có sẵn `<cached>` trang trong bộ nhớ đệm).
> - Thời gian ước tính trên `<GPU/CPU>`: khoảng **`<M>` phút** (chạy 100% ngoại tuyến trên máy).
> - Chọn chế độ nhận dạng: **`balanced`** *(mặc định, nhanh — khuyên dùng cho sách 100–500+ trang)* hoặc **`accurate`** *(chậm hơn ~2x, tối ưu bản scan mờ/chữ nhỏ)*.
> Bạn xác nhận bắt đầu chạy OCR không?
