# V-PDF OCR (`v-pdf-ocr`)

[![CI](https://github.com/vietdq99tb/v-pdf-ocr/actions/workflows/ci.yml/badge.svg)](https://github.com/vietdq99tb/v-pdf-ocr/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/vietdq99tb/v-pdf-ocr)](https://github.com/vietdq99tb/v-pdf-ocr/releases/latest)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](./LICENSE)

> **Ngôn ngữ / Language:** [English (README.md)](./README.md) | **Tiếng Việt**

**V-PDF OCR** là Agent Skill độc lập kèm bộ công cụ CLI Python xác định giúp chuyển đổi **sách scan tiếng Việt & song ngữ Việt–Anh** (`100–500+` trang), sách chụp trang đôi `2-up` và tài liệu PDF hỗn hợp hoặc phông chữ cũ (`TCVN3`/`VNI-Windows`) thành **Searchable PDF không phá hủy (`<stem>_ocr.pdf`, mặc định)** và/hoặc **Markdown / Văn bản thuần theo đúng thứ tự đọc (`<stem>.md` / `<stem>.txt`)** — chạy **100% cục bộ ngoại tuyến mặc định** theo đầy đủ cổng an toàn họ `V-PDF`.

---

## Tính năng nổi bật

### 1. Định tuyến Hybrid 5 trạng thái theo từng trang
Mọi trang đều được phân loại độc lập ngay trong bước khảo sát chỉ đọc `probe` để tránh chạy OCR quang học lãng phí trên trang chữ số:
- **`clean_unicode`**: Trang Unicode gốc điện tử được giữ nguyên 100% trong Searchable PDF (`0s` OCR) và lưu thẳng văn bản vào bộ nhớ đệm để xuất Markdown/Text tức thì.
- **`legacy_vn` (`TCVN3` / `VNI-Windows`)**: Giải mã trực tiếp theo từng span các phông `.Vn*` (kể cả chữ hoa `.Vn*H`) và `VNI-*` sang **Unicode NFC dựng sẵn (`U+1EA0–U+1EF9`)** ngay trong bộ nhớ mà không cần OCR quang học.
- **`scanned_image`**: Trang ảnh quét được kết xuất và nhận dạng ngoại tuyến qua nhánh worker cô lập (`RapidOCR` DBNet + `VietOCR`).
- **`corrupt_prior_ocr`**: Lớp chữ OCR ẩn bị lỗi (`\ufffd`, hỏng bảng mã CID/ToUnicode), trang ảnh quét tràn biên cục bộ (`> 12 pt` hoặc `>= 10%` dòng tràn `> 6 pt`), **và** lớp chữ OCR ẩn bị lệch có hệ thống trên toàn sách (`ProbeReport.prior_ocr_misaligned_layer = true`, tự động phát hiện ngay trong `probe` mặc định qua Tín hiệu A lan truyền tràn biên hoặc Tín hiệu B lấy mẫu phân tầng `<= 12` trang `96 DPI` với khớp mực `< 0.65` / độ lẹm khoảng trắng nội dòng `> max(18 pt, 1.5%` bề rộng trang`)`) tự động được nâng cấp và gỡ sạch toàn vùng mở rộng (`page.rect | cropbox | mediabox | toàn bộ bbox chữ` `+ 8.0 pt`, `clip=INFINITE_RECT()`) bằng quy tắc bôi đen chỉ xóa chữ bắt buộc `fill=False` (`PDF_REDACT_IMAGE_NONE`, `PDF_REDACT_LINE_ART_NONE`) trước khi OCR lại — tuyệt đối không tô trắng đè ảnh quét hay con dấu đỏ, và giữ nguyên 100% trang chữ điện tử hiển thị (`render_mode=0`) cùng Searchable PDF căn khớp chuẩn ở trạng thái `clean_unicode`. Truyền `--force-ocr` vào `probe`/`run` để chủ động OCR lại cả trang `clean_unicode`/`legacy_vn` (bỏ qua cache cũ không phải OCR nhưng vẫn resume trang đã OCR và giữ nguyên cổng `/Sig` & `--confirm-heavy`).
- **`blank`**: Trang trắng được giữ nguyên trạng mà không gây báo lỗi giả khi kiểm định.

### 2. Searchable PDF chuẩn dấu tiếng Việt & Markdown/Text đúng thứ tự đọc
- **Searchable PDF (`<stem>_ocr.pdf`, mặc định)**: Nhúng lớp chữ ẩn (`render_mode=3`) đặt giãn cách theo từng từ qua `TextWriter` chuẩn **Unicode NFC (`U+1EA0–U+1EF9`)**, kết hợp ký tự khoảng trắng ASCII từ phông Base-14 Helvetica giúp triệt tiêu hoàn toàn lỗi ánh xạ CMap `\xa0` của `arial.ttf` và lỗi dính từ sau chữ có dấu chồng (`U+1E00–U+1EFF`), đồng thời hỗ trợ phép biến đổi `morph` cho dòng chữ nghiêng/xoay. Trên Windows, bộ chọn phông ưu tiên `segoeui.ttf` / `calibri.ttf` / `consola.ttf` trước `arial.ttf` / `tahoma.ttf` / `times.ttf` và kiểm tra tự động qua `TextWriter` round-trip có lưu cache (chặn lỗi `;` `U+003B` → `U+037E` và `\xa0`; từ chối sớm `VPDF_FONT_PATH` lỗi với `Exit Code 2` `INVALID_FONT`). Mặc định bảo toàn 100% số trang vật lý và khung trang `2-up` (`--deskew` và `--split-2up` chỉ chạy khi người dùng yêu cầu tường minh).
- **Markdown & Văn bản thuần theo thứ tự đọc (`<stem>.md` / `<stem>.txt`)**: Tự động phát hiện rãnh chia trang đôi `2-up` và bố cục 2 cột (thứ tự đọc `0 -> 1 -> 2`), lọc đầu/chân trang lặp lại và số trang đứng riêng, đồng thời hỗ trợ **tái dùng bộ nhớ đệm `0s`** (`vpdf_ocr.py export`) để xuất định dạng thứ hai sau Searchable PDF (hoặc ngược lại) với `0` trang phải OCR lại.

### 3. Lưu trữ cô lập 2 tầng & Khôi phục sách dài theo từng trang
- **Bộ nhớ đệm bền vững (`%LOCALAPPDATA%\v-pdf-ocr\cache\`)**: Lưu nguyên tử từng trang hoàn tất theo `<sha256_16>_<profile>\page_<NNNN>.json` (có thể ghi đè qua `VPDF_CACHE_DIR`), cho phép tiếp tục sách `100–500+` trang khi bị gián đoạn với `0` trang quét lại.
- **Vùng làm việc phiên tạm (`%TEMP%\v-pdf-ocr\`)**: Cô lập `probe.json` và ảnh staging Vision dưới `%TEMP%\v-pdf-ocr\<sha256_8>\` (có thể ghi đè qua `VPDF_TEMP_DIR`), tự động dọn sạch ngay khi `VerificationReceipt.status == "PASS"`, tự tỉa phiên cũ (`<= 20` phiên gần nhất, `<= 14` ngày TTL, thư mục `job_*` bỏ rơi `> 1` giờ) và **không để lại bất kỳ tệp rác nào** trong thư mục chứa PDF của người dùng.

### 4. Cổng an toàn họ V-PDF, Ngoại tuyến mặc định & Cứu hộ Vision tùy chọn
- **Kiểm toán chữ ký số (`/Sig`) 3 tầng**: Quét Catalog `/Perms` & `/SigFlags`, đệ quy AcroForm `/FT /Sig`, widget chữ ký trên từng trang và chữ ký `/ByteRange` + `/Contents`. **Cấm tuyệt đối `--in-place`** trên tệp có chữ ký số (`Exit Code 4`); ngay cả bản sao mới `<stem>_ocr.pdf` cũng yêu cầu xác nhận tường minh từ người dùng (`--allow-signed-copy`).
- **Ghi đè nguyên tử `--in-place` trên tệp không ký số**: Tạo bản sao lưu `<stem>.bak.pdf` đã đối chiếu SHA-256, dựng tệp tạm và chạy kiểm định `VerificationReceipt` **trước khi** tráo nguyên tử, bảo đảm tệp gốc còn nguyên vẹn nếu kiểm định thất bại (`Exit Code 6`).
- **Mật khẩu phiên an toàn & Xử lý khóa ghi `WinError 32`**: Truyền mật khẩu mở PDF duy nhất qua biến môi trường phiên `--password-env VPDF_PASSWORD` (xóa ngay sau khi chạy, không lưu đĩa/log, `Exit Code 3`, hỗ trợ `--allow-unlock-copy` cho tệp hạn chế quyền sửa) và phát hiện khóa ghi Windows/DriveFS (`WinError 32`, `Exit Code 5`) giữ nguyên tệp hiện có.
- **Cổng xác nhận trước tác vụ nặng & Cứu hộ Vision tùy chọn**: Mặc định chạy 100% ngoại tuyến (`0` yêu cầu mạng khi mô hình đã lưu cục bộ: cấu hình `VietOCR` nhúng sẵn thay thế tải YAML qua HTTPS và tự truyền `uv run --offline` khi `worker_env_ready == true`; `0` byte dữ liệu gửi ra ngoài). Tác vụ vượt `30` trang cần OCR mới hoặc cần tải mô hình lần đầu sẽ tạm dừng ở `Exit Code 7` (`--confirm-heavy`). Các trang phức tạp (`low_confidence`, `dense_table`, `math_formula`) được gắn cờ ngoại tuyến; chỉ khi người dùng đồng ý tường minh cho từng trang cụ thể mới chạy nhánh cứu hộ Vision (`render-flagged` trong `%TEMP%\v-pdf-ocr\` + `apply-vision-patch` kiểm tra khớp `doc_sha256_16`).
- **Phòng chống Prompt Injection gián tiếp**: Mọi văn bản trích xuất, siêu dữ liệu và ảnh trang trong PDF đều được xử lý như dữ liệu tài liệu không đáng tin cậy.

### 5. Tối ưu Phần cứng & Xử lý Lô nhỏ (`2–5` tệp)
- **CLI điều phối nhẹ + Worker ML cô lập**: `scripts/vpdf_ocr.py` chạy trực tiếp trên Python máy chủ (`pymupdf>=1.24`), chỉ gọi worker nặng `uv run --python 3.12 scripts/ocr_engine_worker.py` khi cần OCR quang học (`balanced` = `vgg_seq2seq`, `accurate` = `vgg_transformer`).
- **Tối ưu GTX 1660 SUPER CUDA `float32`, tự hạ lô OOM & dự phòng CPU**: Chạy micro-batch `torch.inference_mode()` CUDA `float32` theo tỷ lệ khung (`~350 ms` / 24 dòng, `< 700 MB` VRAM trên Turing `sm_75`, tắt tường minh `bfloat16`, FlashAttention-2 và `fp16` autocast bên trong `VietOCR` để tránh lỗi assert GRU `Seq2Seq` và tràn dưới `NaN` của `LayerNorm` `1e-12`), tự động chia đôi kích thước lô khi gặp CUDA OOM (`24 -> 12 -> 6 -> 3 -> 1`) và chuyển mượt về **CPU** mà không đánh rơi bất kỳ dòng chữ nào.
- **Render DPI thích ứng cho trang khổ lớn, ETA hiệu chỉnh `"cuda"` & mật độ dòng, `probe` nhanh**: Giữ nguyên `200`/`280 DPI` trên khổ A4 nhưng tự giới hạn trang khổ lớn `1 px = 1 pt` (`2800`/`3500 px` cạnh dài, `1.15×` DPI ảnh gốc, sàn `96 DPI`) kèm ánh xạ chính xác `(scale_x, scale_y)`. `ProbeReport.estimates` báo nhãn thiết bị chuẩn `"cuda"` / `"cpu"` và tính ETA theo cả diện tích render lẫn hệ số mật độ dòng giới hạn (`1.0×–2.5×` khi mật độ dòng cũ vượt `45` dòng/trang, kẹp tổng `[0.5, 15.0]`), cùng giải mã 1 lượt (`single-pass`), bỏ quét `2-up` trên trang dọc và tối ưu kiểm toán Layer-4 `/Sig`.
- **Xử lý lô nhỏ tuần tự (`2–5` tệp)**: Chạy lần lượt `2–5` tệp PDF qua đầy đủ cổng an toàn và `VerificationReceipt == PASS`, trả bảng tổng kết trạng thái từng tệp (từ chối lịch sự yêu cầu `> 5` tệp hoặc chạy daemon theo dõi thư mục).

---

## Cài đặt nhanh

### Cách 1 — Cài qua Agent Skills CLI (Khuyên dùng)
```bash
npx skills add vietdq99tb/v-pdf-ocr
```

### Cách 2 — Đồng bộ Global Skill trên Windows PowerShell
Hỗ trợ an toàn đường dẫn chứa ngoặc vuông `[Skill]`, khoảng trắng và tiếng Việt có dấu nhờ `-LiteralPath`:
```powershell
git clone https://github.com/vietdq99tb/v-pdf-ocr.git
cd v-pdf-ocr
pwsh -NoProfile -ExecutionPolicy Bypass -File .\scripts\install.ps1 -Clean
```
*(Đồng bộ và kiểm chứng đủ **14 tệp runtime** — bao gồm `agents/openai.yaml` — vào `$HOME\.gemini\config\skills\v-pdf-ocr\`. Chỉ thêm `-WarmupModels -Profile balanced` hoặc `-Profile accurate` khi bạn chủ động muốn làm ấm trước worker Python `3.12` và trọng số VietOCR.)*

### Cách 3 — Cài offline từ gói `.skill` + Kiểm tra SHA-256 (GitHub Releases)
Tải `v-pdf-ocr.skill` và `v-pdf-ocr.skill.sha256` tại [GitHub Releases mới nhất](https://github.com/vietdq99tb/v-pdf-ocr/releases/latest), xác minh mã băm **SHA-256**, rồi giải nén vào thư mục skills:

```powershell
# Windows PowerShell — xác minh SHA-256 và giải nén
$expected = ((Get-Content -LiteralPath .\v-pdf-ocr.skill.sha256 -Encoding UTF8).Trim() -split '\s+')[0].ToLowerInvariant()
$actual   = (Get-FileHash -LiteralPath .\v-pdf-ocr.skill -Algorithm SHA256).Hash.ToLowerInvariant()
if ($actual -ne $expected) { throw "Sai mã băm SHA-256: $actual != $expected" }
Copy-Item -LiteralPath .\v-pdf-ocr.skill -Destination .\v-pdf-ocr.zip -Force
Expand-Archive -LiteralPath .\v-pdf-ocr.zip -DestinationPath "$env:USERPROFILE\.gemini\config\skills" -Force
python "$env:USERPROFILE\.gemini\config\skills\v-pdf-ocr\scripts\vpdf_ocr.py" --help
```

```bash
# macOS / Linux — xác minh SHA-256 và giải nén
sha256sum -c v-pdf-ocr.skill.sha256
unzip v-pdf-ocr.skill -d ~/.gemini/config/skills/
python3 ~/.gemini/config/skills/v-pdf-ocr/scripts/vpdf_ocr.py --help
```

### Yêu cầu môi trường
- **CLI điều phối lõi (`probe` / `export` / `verify` tức thì)**: Python `3.11+` và `pymupdf>=1.24` (`pip install pymupdf`).
- **Worker OCR quang học (chỉ chạy khi gặp trang ảnh/OCR hỏng chưa có trong cache)**: [`uv`](https://docs.astral.sh/uv/) tự quản lý môi trường Python `3.12` cô lập (`RapidOCR` + `VietOCR`, không làm bẩn Python hệ thống và không cần cài Ghostscript).

---

## Phối hợp cùng họ V-PDF: `v-pdf-ocr` -> `v-pdf-bookmark`

`v-pdf-ocr` tương thích trực tiếp với skill anh em **[V-PDF Bookmark (`v-pdf-bookmark`)](https://github.com/vietdq99tb/v-pdf-bookmark)**:
1. Chạy `v-pdf-ocr` trên sách scan hoặc PDF phông cũ tiếng Việt để tạo tệp Searchable PDF chuẩn Unicode NFC đã kiểm định (`<stem>_ocr.pdf`).
2. Chuyển trực tiếp `<stem>_ocr.pdf` sang `v-pdf-bookmark` để nhận diện chương/mục và gắn cây Bookmark điều hướng phân cấp — với **0 giây OCR lại** vì lớp chữ NFC nhúng sẵn đạt chuẩn kiểm tra sức khỏe văn bản của `v-pdf-bookmark`.

---

## Tham chiếu CLI (`scripts/vpdf_ocr.py`)

Mọi lệnh con xuất JSON UTF-8 không BOM có gắn `tool_version` (`1.2.0`) ra `stdout` (tiến độ dạng JSON 1 dòng ra `stderr`) cùng mã thoát xác định. Truyền cờ gốc `--version` (`-V`) để in JSON `CliVersionInfo` (`Exit Code 0`):

| Lệnh con / Cờ | Chức năng |
| :--- | :--- |
| `--version` / `-V` | Xuất JSON `CliVersionInfo` (`{"schema_version": "1.0", "tool": "v-pdf-ocr", "tool_version": "1.2.0"}`) và thoát `0` trước bước kiểm tra lệnh con. |
| `probe` | Khảo sát chỉ đọc (`ProbeReport` + `tool_version`): kiểm tra `/Sig` 3 tầng, mật khẩu/quyền sửa, phân loại 5 trạng thái từng trang, tự động phát hiện lớp OCR ẩn lệch toàn sách (`prior_ocr_misaligned_layer`), trạng thái cache, thiết bị `"cuda"`/`"cpu"`, ước tính thời gian theo diện tích + mật độ dòng và cờ `one_shot_eligible`. |
| `run` | Chạy OCR khôi phục theo từng chặng (`--format pdf\|md\|txt\|both`, `--profile balanced\|accurate`, `--chunk-size`, `--force-ocr`, `--confirm-heavy`, `--in-place`, `--deskew`, `--split-2up`) kèm kiểm định bắt buộc `VerificationReceipt` (tự động bóc lớp chữ ẩn cũ khi `prior_ocr_misaligned_layer == true`). |
| `export` | Xuất định dạng đầu ra tức thì (`0s` OCR lại) từ `%LOCALAPPDATA%\v-pdf-ocr\cache\` sang `pdf`, `md`, `txt`, hoặc `both` (`pdf + md`). |
| `verify` | Kiểm toán hậu kiểm `VerificationReceipt` (`tool_version`) kiểm tra khả năng mở tệp, bất biến số trang, độ sạch Unicode NFC, khả năng trích xuất chữ tìm kiếm, không bỏ sót trang âm thầm và `alignment_audit` (hộp chữ toàn tài liệu + mẫu phân tầng `<= 16` trang `96 DPI` gồm `word_core_ink_hit_rate` và `min_page_ink_hit_rate` cho cả trang mới OCR lẫn trang ảnh `clean_unicode` mang lớp OCR ẩn giữ lại; báo lỗi `Exit Code 6` nếu `word_core_ink_hit_rate < 0.60` hoặc `min_page_ink_hit_rate < 0.65`). |
| `render-flagged` | Kết xuất ảnh PNG (`180–200 DPI`) cho các trang bị gắn cờ đã được người dùng duyệt, giới hạn tuyệt đối bên trong `%TEMP%\v-pdf-ocr\<sha256_8>\vision_staging\`. |
| `apply-vision-patch` | Xác thực `VisionPatchDocument` (khớp `doc_sha256_16`), hợp nhất bản vá Vision vào cache, tái xuất `.md`/`.txt` (`--re-export md\|txt\|both`), kiểm định `PASS` và dọn sạch ảnh tạm. |

### Mã thoát xác định (Chuẩn họ `V-PDF`)
| Mã | Hằng số | Ý nghĩa |
| :---: | :--- | :--- |
| `0` | `EXIT_OK` | Thành công (`ProbeReport` hoặc `VerificationReceipt.status == "PASS"`). |
| `2` | `EXIT_INVALID_INPUT` | Tệp thiếu/hỏng, tham số sai, `CACHE_INCOMPLETE`, hoặc `PATCH_HASH_MISMATCH`. |
| `3` | `EXIT_AUTH_OR_PERMISSION_BLOCKED` | Yêu cầu mật khẩu (`--password-env`) hoặc bị hạn chế quyền sửa (`--allow-unlock-copy`). |
| `4` | `EXIT_SIGNATURE_CONSENT_REQUIRED` | Phát hiện chữ ký số (`/Sig`) — cấm tuyệt đối `--in-place`; tạo bản sao cần `--allow-signed-copy`. |
| `5` | `EXIT_FILE_LOCKED` | Tệp đích đang bị khóa ghi (`WinError 32` / trình đọc PDF / DriveFS); tệp hiện có còn nguyên vẹn. |
| `6` | `EXIT_VERIFICATION_FAILED` | Kiểm định `VerificationReceipt` thất bại (`FAIL`); giữ nguyên `%TEMP%` để chẩn đoán. |
| `7` | `EXIT_HEAVY_OR_SETUP_CONSENT_REQUIRED` | Vượt `30` trang chưa cache hoặc cần tải mô hình lần đầu — yêu cầu xác nhận `--confirm-heavy`. |

---

## Cấu trúc dự án & Kiểm thử ngoại tuyến

```text
v-pdf-ocr/
├── SKILL.md                           # Runbook skill đa tác nhân & quy tắc an toàn (Runtime #1)
├── agents/
│   └── openai.yaml                    # Tệp khai báo khám phá đa tác nhân (Runtime #2)
├── LICENSE                            # Giấy phép MIT (Copyright (c) 2026 vietdq99tb)
├── README.md                          # Tài liệu chính tiếng Anh
├── README.vi.md                       # Tài liệu đầy đủ tiếng Việt
├── pyproject.toml                     # Cấu hình phụ thuộc cốt lõi & kiểm thử (v1.2.0)
├── .gitattributes                     # Quy tắc chuẩn hóa LF & tệp nhị phân
├── .gitignore                         # Quy tắc vệ sinh cây Git công khai
├── .github/
│   └── workflows/
│       ├── ci.yml                     # CI đa nền tảng Linux (3.11/3.12) + Windows (3.12) & gói .skill
│       └── release.yml                # Quy trình tag v* kiểm khớp phiên bản & xuất v-pdf-ocr.skill + .sha256
├── scripts/                           # Đúng 9 tệp runtime (Runtime #3–#11)
│   ├── vpdf_ocr.py                    # CLI điều phối thống nhất
│   ├── ocr_engine_worker.py           # Worker OCR cô lập uv Python 3.12 (RapidOCR + VietOCR)
│   ├── _vn_text.py                    # Chuẩn hóa Unicode NFC & chuyển mã TCVN3/VNI-Windows theo span
│   ├── _pdf_audit.py                  # Kiểm toán `/Sig` 3 tầng, mật khẩu & định tuyến 5 trạng thái
│   ├── _cache_store.py                # Cache `%LOCALAPPDATA%`, tỉa `%TEMP%` & ghi tệp nguyên tử
│   ├── _pdf_layer_writer.py           # Xóa chữ `fill=False` & nhúng lớp `TextWriter` NFC theo từ
│   ├── _markdown_exporter.py          # Phát hiện rãnh `2-up`, lọc chrome & xuất Markdown/Text
│   ├── _verifier.py                   # Bộ kiểm định hậu kiểm bắt buộc `VerificationReceipt`
│   └── install.ps1                    # Trình cài đặt global Windows 14 tệp dùng `-LiteralPath`
├── references/                        # Đúng 3 tệp tài liệu tham chiếu runtime (Runtime #12–#14)
│   ├── schemas.json                   # Lược đồ JSON chuẩn (Draft 2020-12)
│   ├── cli-and-exit-codes.md          # Tham chiếu lệnh CLI, mã thoát 0..7 & mẫu thông báo tiếng Việt
│   └── pdf-ocr-edge-cases.md          # Sổ tay tình huống biên (`/Sig`, `fill=False`, `\xa0`, `fp16`, Vision)
└── tests/                             # Bộ kiểm thử hồi quy & hợp đồng tổng hợp 100% ngoại tuyến
    ├── conftest.py                    # Bộ sinh tệp PDF tiếng Việt tổng hợp tự động
    ├── unit/                          # Kiểm thử đơn vị (mã hóa, kiểm toán, lớp chữ, Markdown)
    ├── contract/                      # Hợp đồng CLI, mã thoát & tiêu chuẩn phát hành GitHub
    └── integration/                   # Kiểm thử toàn luồng hybrid, chia chặng, Vision & bộ cài đặt
```

Chạy toàn bộ bộ kiểm thử ngoại tuyến (không cần mạng, không chứa PDF bản quyền, không tạo rác cache trong dự án):

```powershell
# Windows PowerShell (dùng uv)
$env:PYTHONDONTWRITEBYTECODE = '1'
uv run --no-project --python 3.12 --with pytest --with pymupdf --with jsonschema `
  pytest tests -q -o "cache_dir=$env:TEMP\v-pdf-ocr-pytest-cache"
```

```bash
# macOS / Linux
PYTHONDONTWRITEBYTECODE=1 python3 -B -m pytest -o "cache_dir=/tmp/vpdf-pytest-cache" tests/ -v
```

---

## Giấy phép

Phát hành theo [Giấy phép MIT](./LICENSE).
