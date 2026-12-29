# Vietnamese PDF OCR Edge-Case Runbook

Technical deep-dive covering the critical pitfalls mitigated in `v-pdf-ocr`.

---

## 1. 3-Layer Digital Signature Audit (`/Sig`)

A signed Vietnamese administrative or legal PDF can carry signature structures in multiple places even when `AcroForm` looks sparse. `scripts/_pdf_audit.py` inspects all layers before allowing any write:
1. **Layer 1 (`catalog_perms_sig`)**: Catalog `/Perms` dictionary (`/DocMDP`, `/UR3`, `/UR`) and `doc.get_sigflags() > 0` / AcroForm `/SigFlags > 0`.
2. **Layer 2 (`acroform_sig_count`)**: Cycle-safe recursive traversal of Catalog `/AcroForm -> /Fields -> /Kids` checking inheritable `/FT /Sig`.
3. **Layer 3 (`widget_sig_pages`)**: Per-page widget annotations (`PDF_WIDGET_TYPE_SIGNATURE`, `is_signed`, or annotation xref `/FT /Sig`).
4. **Cross-check (`byterange_sig_detected`)**: Xref scan for `/Type /Sig`, `/Type /DocTimeStamp`, `/SubFilter /ETSI.RFC3161`, or paired `/ByteRange` + `/Contents`.

**Policy**: `--in-place` is **permanently blocked** (Exit Code `4`, `SIGNATURE_IN_PLACE_FORBIDDEN`) even if `--allow-signed-copy` is passed. Creating an unsigned sibling copy `<stem>_ocr.pdf` requires explicit user confirmation + `--allow-signed-copy`.

---

## 2. Mandatory `fill=False` Redaction Pitfall (`corrupt_prior_ocr` Pages)

Older scanners frequently embed garbled invisible OCR text (`\ufffd`, broken `a'b1c` tokens, missing `/ToUnicode` CID fonts) directly over a scanned page image. Simply adding a new invisible layer on top creates duplicate search hits and garbled copy-paste output.

- **Dangerous Bug**: Calling `page.add_redact_annot(page.rect)` *without* `fill=False` paints an opaque white rectangle over the entire page image when `page.apply_redactions(...)` executes, destroying the scanned image visually.
- **Verified Safe Pattern (`scripts/_pdf_layer_writer.py`)**:
  Unions `page.rect`, `page.cropbox`, `page.mediabox`, and every finite text block/line/span bbox discovered via `page.get_text("dict", clip=pymupdf.INFINITE_RECT())`, expands by `+ 8.0 pt` on all four sides (eliminating spans overflowing `> 700 pt` outside the visible frame), then applies:
  ```python
  page.add_redact_annot(expanded_rect, fill=False)
  page.apply_redactions(
      images=pymupdf.PDF_REDACT_IMAGE_NONE,
      graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
  )
  ```
  This removes 100% of broken/out-of-bounds text operators while leaving raster XObjects, stamps, and vector graphics pixel-for-pixel intact.

---

## 3. PyMuPDF `arial.ttf` `\xa0` CMap & `U+1E00–U+1EFF` Word-Merging Pitfall

Live verification on `PyMuPDF 1.28.2` + Windows `arial.ttf` / `tahoma.ttf` revealed **two** compounding invisible-layer bugs:
1. **Glyph-3 `\xa0` NBSP Corruption**: Writing a full multi-word string via `TextWriter.append(pos, "Tiếng Việt", font=arial)` causes the subset TrueType `ToUnicode` CMap to map space glyph ID 3 to non-breaking space `\u00a0` (`\xa0`), breaking exact ASCII `' '` phrase searches in downstream tools.
2. **MuPDF `U+1E00–U+1EFF` Virtual Space Omission**: Even when placing words separately at `gap >= 0.30 * fs`, MuPDF's `stext` extractor omits synthesized virtual spaces after characters in Latin Extended Additional (`U+1E00–U+1EFF`, e.g., `ề`, `ữ`, `ắ`, `ặ`, `ể`, `ỗ`, `ự`), turning `"về Giải tích"` into `"vềGiải tích"` and `"ắ ặ ể"` into `"ắặể"`.

**Verified Fix (`scripts/_pdf_layer_writer.py`)**:
- **Windows Safe Font Priority & Cached NFC/`;` Self-Test**: Auto-discovery on Windows probes `segoeui.ttf`, `calibri.ttf`, and `consola.ttf` **before** `arial.ttf`, `tahoma.ttf`, and `times.ttf` (which map `;` `U+003B` → `;` `U+037E` on Windows builds, failing NFC round-trip checks). Every candidate is verified via `@functools.lru_cache(maxsize=32)` `_font_passes_nfc_cmap_self_test(font_path)` probing `"Tiếng Việt ắ ặ ể ỗ ự đ ; : , . - ( ) / 0123"`. Failing auto-discovered fonts are skipped; failing explicit `VPDF_FONT_PATH` aborts early with `Exit Code 2` (`INVALID_FONT`).
- Place each Unicode NFC word individually with the verified Vietnamese TrueType font (`VPDF_FONT_PATH` / `segoeui.ttf` / `NotoSans-Regular.ttf`) using linear width+gap scaling (`s_min = 0.30 * fs`, scaling `fs` proportionally when `W_req > W_t`).
- Explicitly append an ASCII space `" "` immediately after each non-final word using PDF Base-14 `pymupdf.Font("helv")` (whose space glyph ALWAYS maps cleanly to ASCII `U+0020`, never `\xa0`, and forces deterministic word separation after every `U+1E00–U+1EFF` glyph).
- For tilted lines (`abs(angle_deg) > 1.5`), commit via per-line `TextWriter.write_text(..., morph=(pivot, pymupdf.Matrix(angle_deg)))`.

---

## 4. Hybrid & Legacy `TCVN3` / `VNI-Windows` Per-Page Routing

Each page is classified independently during `probe`:
- `clean_unicode`: Left 100% untouched in Searchable PDF (`0` OCR time, crisp vector fonts preserved); text lines extracted directly to cache for instant Markdown export.
- `legacy_vn`: Detected per-span via `.Vn*` (`TCVN3`, including all-caps `.VnTimeH`/`.VnArialH`) or `VNI-*` (`VNI-Windows`) font names, decoded directly in-process to Unicode NFC (`U+1EA0–U+1EF9`). When writing Searchable PDF on a born-digital `legacy_vn` page (no full-page background scan image), the legacy glyphs are stripped with `fill=False` and replaced visibly (`render_mode=0`) using the Vietnamese Unicode TrueType font so the page is both readable without legacy fonts installed and 100% searchable.
- `corrupt_prior_ocr`: Broken hidden text, per-page overflowing prior text (`> 12.0 pt` or `>= 10%` lines `> 6.0 pt`), **or** systematically misaligned hidden prior-OCR layers across an entire book (**the 95% Hidden Prior-OCR Iceberg** observed on 1,544-page `T02` and 1,676-page `T01` reference books where only `~5%` overflowed while `~95%` remained inside page margins with severe horizontal misalignment). During default `probe`, `scripts/_vn_text.py` inspects `page.get_texttrace()` (only when `full_image_coverage >= 0.85` and `non_ws_chars >= 6`) to identify invisible prior-OCR overlays (`>= 90%` chars with `type == 3` or `opacity <= 0.01`) without touching born-digital visible-text pages (`render_mode=0`) over full-bleed artwork. `scripts/_pdf_audit.py` then evaluates **Signal A** (overflow contagion: `(anomalous_count >= 5 and anomalous_ratio >= 0.02)` or `(len(invisible_pages) >= 2 and anomalous_ratio >= 0.10)`, zero rasterization) and **Signal B** (stratified `<= 12`-page `96 DPI` grayscale check for `< 0.65` ink hit on `>= 20`-word pages OR median internal `[lx0, lx1]` horizontal line white-space overhang `> max(18.0, 0.015 * page_w_pt)` on `>= 2` sampled pages, or `1` when only `1` qualifies). When either signal triggers, `ProbeReport.prior_ocr_misaligned_layer = true` promotes all invisible-OCR full-image target pages to `corrupt_prior_ocr`, invalidates stale `clean_unicode`/`legacy_vn` cache hits while keeping OCR resume hits, and guarantees worker `corrupt_prior_ocr` persistence so every promoted page is stripped across the expanded union bbox (`+ 8.0 pt`, `fill=False`) before fresh OCR. Explicit `--force-ocr` on `probe`/`run` overrides `clean_unicode`/`legacy_vn` directly (`prior_ocr_misaligned_layer = false`).
- `scanned_image`: Rendered adaptively (`200 DPI` `balanced` / `280 DPI` `accurate`, capped at `2800`/`3500 px` long edge and `1.15×` native scan DPI with `96 DPI` floor for oversize `1 px = 1 pt` scans) with exact `(scale_x, scale_y)` back-mapping and OCRed offline using built-in local `VietOCR` config dicts (`0` outbound HTTPS YAML fetches, `uv run --offline` when `worker_env_ready == true`). `ProbeReport.estimates` reports `"cuda"` or `"cpu"` and scales ETA by both pixel area and dense-line density (`1.0×–2.5×` for `> 45` lines/page, clamped `[0.5, 15.0]`).
- `VerificationReceipt.alignment_audit`: Checks full-document word bbox sanity + `6.0 pt` CropBox tolerance on newly written OCR/transcoded pages plus a stratified `<= 16`-page `96 DPI` grayscale ink-overlap sample covering **both** newly OCR-embedded pages **and** retained `clean_unicode` full-image invisible-OCR scan pages (`is_page_invisible_prior_ocr(page) == True`) strictly within `target_pages` (standard and `--split-2up`, excluding born-digital visible text and out-of-scope pages). Computes both aggregate `word_core_ink_hit_rate` (`< 0.60` -> `FAIL Exit Code 6`) and per-page `min_page_ink_hit_rate` across sampled pages with `>= 20` eligible words (`< 0.65` -> `FAIL Exit Code 6`, catching single-page misalignment masked by dense 2-column averages and blocking `--in-place` atomic swap; `null` when no sampled page has `>= 20` eligible words or on missing/unreadable PDF fallbacks).
- `blank`: Preserved untouched with `0` lines; never triggers false verification failures (and Markdown/Text exports emit at least a trailing `\n` byte so `bytes_written >= 1`).

---

## 5. `2-up` Spreads & Running Chrome Filtering

- **Searchable PDF Default (`geometry_mode = "preserve"`)**: Original unsplit `2-up` spread frames and page counts are preserved untouched so physical page numbering never breaks. Physical `--split-2up` or `--deskew` runs ONLY when explicitly requested.
- **Markdown / Plain-Text (`geometry_mode = "reading_order"`)**:
  - Scans central X-projection band `[0.38 * width_pt, 0.62 * width_pt]` to detect vertical gutters (`< 3%` crossing lines, `>= 25%` lines on each half), assigning `column_index` (`0` = spanning header, `1` = left page/column, `2` = right page/column) and reading `0 -> 1 -> 2` top-to-bottom.
  - Running headers/footers in the top/bottom 12% vertical bands with body-sized height (`<= 1.12 * median_h`) are fingerprinted via diacritic-folded digit-masked `_chrome_key` (so large structural chapter headings near the top margin are never accidentally stripped). Standalone printed page numbers (`12`, `Trang 12`, `iv`) are also filtered.

---

## 6. Windows / Google DriveFS Path, Lock (`WinError 32`) & GPU Memory Resilience

- **Bracketed & Vietnamese Paths**: Paths such as `g:\Drive của tôi\Antigravity\[Skill] V-PDF OCR` contain PowerShell wildcard characters `[` and `]`. Every PowerShell operation (`Test-Path`, `Get-Content`, `Copy-Item`, `Remove-Item`, `Set-Location`) MUST pass `-LiteralPath` and `-Encoding UTF8`.
- **File Locks (`WinError 32` -> Exit Code `5`)**: All PDF/JSON/Markdown writes stage to a hidden sibling temp file and swap via `os.replace`. If the target is open in Acrobat/Foxit/Edge or locked by Google DriveFS sync, the temp file is deleted cleanly, the existing target remains untouched, and Exit Code `5` is returned.
- **Unsigned `--in-place`**: Strictly prohibited on `/Sig` files; on unsigned files, first stages the new PDF to a sibling temp file, copies & SHA-256 verifies `<stem>.bak.pdf`, closes source PDF file handles, runs `VerificationReceipt` audit against the staged PDF, and commits the atomic Windows `os.replace` ONLY after `PASS` (leaving the original source untouched on `FAIL` Exit Code `6` or `WinError 32` Exit Code `5`).
- **GTX 1660 SUPER 6 GB (Turing `sm_75`)**: Uses CUDA `float32` `torch.inference_mode()` micro-batching sorted by crop aspect ratio (`batch_size=24`, `~350 ms` / 24 lines, `< 700 MB` VRAM), explicitly disabling `bfloat16`, FlashAttention-2, and `fp16` autocast inside `VietOCR` (upstream `Seq2Seq` asserts exact `(output == hidden).all()` which fails under cuDNN `fp16` GRU rounding, and `LanguageTransformer` uses `LayerNorm(variance_epsilon=1e-12)` which underflows `fp16` to `0.0 -> NaN -> <pad>`). On any CUDA OOM error, clears CUDA cache and halves batch size (`24 -> 12 -> 6 -> 3 -> 1`), then falls back cleanly to CPU with zero dropped lines.

---

## 7. Opt-In Vision Rescue Scope & Semantics

- Offline OCR flags difficult pages (`low_confidence`, `dense_table`, `math_formula`) in `VerificationReceipt.flagged_pages` with **zero** network calls.
- Only after explicit user opt-in for specific page numbers does the workflow call:
  1. `render-flagged` — writes `180–200 DPI` PNGs strictly inside `%TEMP%\v-pdf-ocr\<sha256_8>\vision_staging` (rejecting any `--out-dir` outside temp root with Exit Code `2`).
  2. `apply-vision-patch` — validates `doc_sha256_16` (preventing cross-document patches), derives deterministic plain-text NFC when `plain_text_nfc` is `null`, saves `PageCacheEntry.vision_override`, re-exports `.md`/`.txt` (`--re-export both` = `md + txt`), re-verifies (`PASS`), and cleans staging PNGs.
