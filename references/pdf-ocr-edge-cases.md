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

## 3. Hybrid Base-14 `helv` + TrueType CMap, Single-Space Justified Placement & 2-Column `BT ... ET` (`v1.3.0`)

Live verification on `PyMuPDF 1.28.2` across Windows core TrueType fonts revealed **three** compounding invisible-layer bugs:
1. **OpenType Subset `ToUnicode` Reverse-Mapping Leaks**: Writing ASCII punctuation through subset TrueType fonts causes MuPDF to map shared glyph IDs to higher Unicode codepoints — `segoeui.ttf` maps `'('` -> `'﴾'` (`U+FD3E`), `')'` -> `'﴿'` (`U+FD3F`), `'-'` -> `'‐'` (`U+2010`); `calibri.ttf`/`consola.ttf` map `'-'` -> `'‐'`; `arial.ttf`/`tahoma.ttf`/`times.ttf` map `';'` -> `';'` (`U+037E`), `'-'` -> `'\u00ad'`, and space glyph ID 3 -> `\u00a0` (`\xa0`).
2. **MuPDF `U+1E00–U+1EFF` Word Merging vs Justified Double-Space Synthesis**: Omitting explicit `" "` causes MuPDF `stext` to merge words ending in stacked Vietnamese glyphs (`U+1E00–U+1EFF`), while placing `" "` flush-left inside wide justified gaps leaves a `> 0.30 * fs` `Tm` jump after `" "` that causes PDFium/Foxit/Acrobat to synthesize duplicate spaces (`"  "`).
3. **2-Column Horizontal Line Splicing & Missed Indented Paragraphs**: Emitting all horizontal lines in a single Y-sorted `TextWriter` causes PDF readers to interleave Column 1 Line `i` with Column 2 Line `i` and merge first-line-indented paragraphs (`Sinh thái:` with `0 pt` extra vertical gap).

**Verified Fix (`scripts/_pdf_layer_writer.py`, `scripts/_vn_text.py`)**:
- **Hybrid Base-14 `helv` + Vietnamese TrueType Rendering**: Split each word into contiguous ASCII (`ord(ch) < 128` -> `pymupdf.Font("helv")`) and non-ASCII (`ord(ch) >= 128` -> verified TrueType) runs advancing exact cumulative width flush.
- **Two-Stage Cached Self-Test (`_font_passes_nfc_cmap_self_test`)**: Stage A preserves pure-TTF Vietnamese glyph + semicolon (`';'` vs `U+037E`) / `\xa0` checks (prioritizing `segoeui.ttf`/`calibri.ttf`/`consola.ttf` on Windows and rejecting broken explicit `VPDF_FONT_PATH` with `Exit Code 2` `INVALID_FONT`); Stage B verifies exact 1:1 round-trip string equality across all 94 printable ASCII chars (`0x21..0x7E`) + all 134 Vietnamese NFC letters under hybrid rendering (`0` `﴾`, `﴿`, `‐`, `;`, `\xa0`).
- **Centered/Capped Single-Space Justified Placement**: Compute `sp_w = helv.text_length(" ", fontsize=fs)`, cap `gap = max(0.30 * fs, min(raw_gap, sp_w + 0.44 * fs))`, and place `" "` centered at `sp_x = cur_x + w_len + max(0.0, 0.5 * (gap - sp_w))`, keeping both pre- and post-space `Tm` jumps `<= 0.22 * fs` (`0` `"  "` duplicate spaces, `>= 98%` ink-hit rate).
- **Per-Column, Per-Paragraph `BT ... ET` Streams**: Order lines via shared `vn.assign_columns_and_order()` (`0 -> 1 -> 2`, falling back to all lines when `len(body) < 4 and len(working) >= 4`) and flush an independent `TextWriter` (`BT ... ET`) per column, per paragraph block via `vn.should_break_paragraph()` (including first-line indentation `>= max(6.0, 0.85 * median_h)`), and per rotated line (`abs(angle_deg) > 1.5` via `morph=(pivot, Matrix(angle_deg))`).
- **Optical Crop Padding & Conservative Deterministic Post-OCR Cleanup (`clean_ocr_line_text_vn`)**: `scripts/ocr_engine_worker.py` sets `dataset.image_max_width = 1024` and expands upright recognition crops (`pad_y = max(3, round(0.18 * box_h))`, `pad_x = max(3, round(0.12 * box_h))`, clamped against `0.45 * vertical_gap` to X-overlapping vertical neighbors while preserving unpadded `bbox_pt`/`quad_pt`). `vn.clean_ocr_line_text_vn()` runs 100% offline on both fresh OCR save and cache-only `export` (recovering `﴾﴿‐;`, normalizing spacing without breaking `4,5`/`1:2`/`5-7mm`, capitalizing sentence-initial letters while skipping abbreviations `tr.`/`tp.`/`v.v.`/`sp.`/`var.`/`nov.`, and repairing `nhuy -> nhụy` and `(ánh số N) -> (Ảnh số N)` without touching Latin/ethnic/traditional terms).

---

## 4. Hybrid & Legacy `TCVN3` / `VNI-Windows` Per-Page Routing

Each page is classified independently during `probe`:
- `clean_unicode`: Left 100% untouched in Searchable PDF (`0` OCR time, crisp vector fonts preserved); text lines extracted directly to cache for instant Markdown export.
- `legacy_vn`: Detected per-span via `.Vn*` (`TCVN3`, including all-caps `.VnTimeH`/`.VnArialH`) or `VNI-*` (`VNI-Windows`) font names, decoded directly in-process to Unicode NFC (`U+1EA0–U+1EF9`). When writing Searchable PDF on a born-digital `legacy_vn` page (no full-page background scan image), the legacy glyphs are stripped with `fill=False` and replaced visibly (`render_mode=0`) using the Vietnamese Unicode TrueType font so the page is both readable without legacy fonts installed and 100% searchable.
- `corrupt_prior_ocr`: Broken hidden text, per-page overflowing prior text (`> 12.0 pt` or `>= 10%` lines `> 6.0 pt`), **or** systematically misaligned hidden prior-OCR layers across an entire book (**the 95% Hidden Prior-OCR Iceberg** observed on 1,544-page `T02` and 1,676-page `T01` reference books where only `~5%` overflowed while `~95%` remained inside page margins with severe horizontal misalignment). During default `probe`, `scripts/_vn_text.py` inspects `page.get_texttrace()` (only when `full_image_coverage >= 0.85` and `non_ws_chars >= 6`) to identify invisible prior-OCR overlays (`>= 90%` chars with `type == 3` or `opacity <= 0.01`) without touching born-digital visible-text pages (`render_mode=0`) over full-bleed artwork. `scripts/_pdf_audit.py` then evaluates **Signal A** (overflow contagion: `(anomalous_count >= 5 and anomalous_ratio >= 0.02)` or `(len(invisible_pages) >= 2 and anomalous_ratio >= 0.10)`, zero rasterization) and **Signal B** (stratified `<= 12`-page `96 DPI` grayscale check for `< 0.65` ink hit on `>= 20`-word pages OR median internal `[lx0, lx1]` horizontal line white-space overhang `> max(18.0, 0.015 * page_w_pt)` on `>= 2` sampled pages, or `1` when only `1` qualifies). When either signal triggers, `ProbeReport.prior_ocr_misaligned_layer = true` promotes all invisible-OCR full-image target pages to `corrupt_prior_ocr`, invalidates stale `clean_unicode`/`legacy_vn` cache hits while keeping OCR resume hits, and guarantees worker `corrupt_prior_ocr` persistence so every promoted page is stripped across the expanded union bbox (`+ 8.0 pt`, `fill=False`) before fresh OCR. Explicit `--force-ocr` on `probe`/`run` overrides `clean_unicode`/`legacy_vn` directly (`prior_ocr_misaligned_layer = false`).
- `scanned_image`: Rendered adaptively (`200 DPI` `balanced` / `280 DPI` `accurate`, capped at `2800`/`3500 px` long edge and `1.15×` native scan DPI with `96 DPI` floor for oversize `1 px = 1 pt` scans) with exact `(scale_x, scale_y)` back-mapping and OCRed offline using built-in local `VietOCR` config dicts (`image_max_width = 1024`, `0` outbound HTTPS YAML fetches, `uv run --offline` when `worker_env_ready == true`). When uncached `scanned_image` pages have no prior text layer, `probe` samples `<= 8` stratified pages at `72 DPI` grayscale (`_estimate_scanned_page_visual_lines`, ignoring blank/illustration plates) to estimate visual line count per page and feeds the calibrated 3-term `estimate_runtime()` model (`area + lines + chunk startup`, default `--chunk-size 80`, reporting `"cuda"` or `"cpu"`).
- `VerificationReceipt.alignment_audit` & Signal B **Contrast-Adaptive Dark-Cover Ink Audit**: Checks full-document word bbox sanity + `6.0 pt` CropBox tolerance on newly written OCR/transcoded pages plus a stratified `<= 16`-page `96 DPI` grayscale ink/contrast sample covering **both** newly OCR-embedded pages **and** retained `clean_unicode` full-image invisible-OCR scan pages (`is_page_invisible_prior_ocr(page) == True`) strictly within `target_pages` (standard and `--split-2up`, excluding born-digital visible text and out-of-scope pages). Uses a unified dust-immune blank activity guard (`sum(abs(p - page_median) >= 25) / total_px < 0.002`) and a `3 px` outer perimeter ring around each word/line box to estimate `local_bg`: light paper (`local_bg >= 180`) checks `core_min < 242 and (local_bg - core_min) >= 20`, while dark/colored book covers (`local_bg < 180`, e.g., dark crimson `RGB(134, 25, 31)`) check `max(|core_min - local_bg|, |core_max - local_bg|) >= 40` (passing aligned light titles and failing misaligned boxes over empty dark cover regions with `Exit Code 6`, blocking `--in-place` swap). Computes both aggregate `word_core_ink_hit_rate` (`< 0.60` -> `FAIL Exit Code 6`) and per-page `min_page_ink_hit_rate` (`< 0.65` on `>= 20`-word pages -> `FAIL Exit Code 6`; `null` when no sampled page has `>= 20` eligible words).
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

## 7. Opt-In Vision Rescue Scope, De-Noised Complexity Flags & Semantics

- Offline OCR flags difficult pages (`low_confidence`, `dense_table`, `math_formula`) in `VerificationReceipt.flagged_pages` with **zero** network calls:
  - `math_formula` excludes bare Vietnamese homographs (*"tan"*, *"hòa tan"*, *"lim"*, *"sin"*, *"cos"*, *"log"* without explicit argument/operator syntax) and scales equation-line threshold proportionally (`>= max(3, ceil(0.05 * len(lines)))`).
  - `dense_table` filters standalone short list-marker tokens (`<= 4` chars within `18 pt` left of an adjacent text box) and requires `>= 4` multi-cell Y-bands aligning into `>= 3` recurring X-column clusters (`<= 22.0 pt` tolerance, each appearing in `>= 3` rows) so 2-column numbered prose produces zero false positives.
- Only after explicit user opt-in for specific page numbers does the workflow call:
  1. `render-flagged` — writes `180–200 DPI` PNGs strictly inside `%TEMP%\v-pdf-ocr\<sha256_8>\vision_staging` (rejecting any `--out-dir` outside temp root with Exit Code `2`).
  2. `apply-vision-patch` — validates `doc_sha256_16` (preventing cross-document patches), derives deterministic plain-text NFC when `plain_text_nfc` is `null`, saves `PageCacheEntry.vision_override`, re-exports `.md`/`.txt` (`--re-export both` = `md + txt`), re-verifies (`PASS`), and cleans staging PNGs.
