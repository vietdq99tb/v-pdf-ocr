# V-PDF OCR (`v-pdf-ocr`)

[![CI](https://github.com/vietdq99tb/v-pdf-ocr/actions/workflows/ci.yml/badge.svg)](https://github.com/vietdq99tb/v-pdf-ocr/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/vietdq99tb/v-pdf-ocr)](https://github.com/vietdq99tb/v-pdf-ocr/releases/latest)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](./LICENSE)

> **Language / Ngôn ngữ:** **English** | [Tiếng Việt (README.vi.md)](./README.vi.md)

**V-PDF OCR** is a standalone Agent Skill and deterministic Python CLI suite that converts **Vietnamese and bilingual (Vietnamese–English)** scanned books (`100–500+` pages), photocopied `2-up` spreads, and hybrid or legacy-encoded (`TCVN3`/`VNI-Windows`) PDFs into **verified, non-destructive Searchable PDFs (`<stem>_ocr.pdf`, default)** and/or **clean reading-order Markdown/Text (`<stem>.md` / `<stem>.txt`)** — executing **100% locally and offline by default** under the `V-PDF` family safety gates.

---

## Key Capabilities

### 1. 5-State Per-Page Hybrid Routing
Every page is classified independently during read-only pre-flight `probe` so clean or legacy digital pages never waste optical OCR time:
- **`clean_unicode`**: Born-digital Unicode pages are kept 100% untouched in Searchable PDFs (`0s` OCR time) while their text spans are cached directly for instant Markdown/Text export.
- **`legacy_vn` (`TCVN3` / `VNI-Windows`)**: Per-span `.Vn*` (`.Vn*H` all-caps) and `VNI-*` fonts are transcoded directly in-process to precomposed **Unicode NFC (`U+1EA0–U+1EF9`)** without optical OCR.
- **`scanned_image`**: Image-only pages are rendered and recognized offline via the isolated optical worker (`RapidOCR` DBNet + `VietOCR`).
- **`corrupt_prior_ocr`**: Garbled invisible OCR layers (`\ufffd`, broken CID/ToUnicode fonts), per-page overflowing prior text (`> 12 pt` or `>= 10%` lines `> 6 pt`), **and** systematically misaligned hidden prior-OCR layers across whole books (`ProbeReport.prior_ocr_misaligned_layer = true` detected automatically during default `probe` via Signal A overflow contagion or Signal B `<= 12`-page `96 DPI` ink-hit `< 0.65` / internal horizontal line overhang `> max(18 pt, 1.5% page width)`) are automatically promoted and stripped across the full expanded bounding region (`page.rect | cropbox | mediabox | all text bboxes` `+ 8.0 pt`, `clip=INFINITE_RECT()`) using mandatory `fill=False` text-only redaction (`PDF_REDACT_IMAGE_NONE`, `PDF_REDACT_LINE_ART_NONE`) before fresh OCR — never painting white over raster scans or red stamps, and leaving born-digital visible-text pages (`render_mode=0`) and well-aligned Searchable PDFs untouched as `clean_unicode`. Pass `--force-ocr` on `probe`/`run` to intentionally re-OCR `clean_unicode`/`legacy_vn` pages (invalidating stale non-OCR cache entries while keeping OCR resume hits and enforcing `/Sig` & `--confirm-heavy` gates).
- **`blank`**: Blank pages are preserved untouched without triggering false verification failures.

### 2. High-Fidelity Searchable PDFs, 2-Column Reading Order & Conservative Vietnamese Cleanup
- **Searchable PDF (`<stem>_ocr.pdf`, default)**: Orders lines in canonical **2-column reading sequence** (`full-width -> Column 1 -> Column 2`) and flushes independent `BT ... ET` `TextWriter` streams per column and per paragraph (including paragraphs marked exclusively by **first-line horizontal indentation** such as `Sinh thái:` with `0 pt` extra vertical gap) so copying directly from 2-column Searchable PDFs never splices left and right columns. Uses **hybrid Base-14 `helv` (ASCII `< 128`) + verified Vietnamese TrueType (non-ASCII `>= 128`)** embedding with a two-stage cached self-test guaranteeing 100% 1:1 round-trip fidelity across all 94 printable ASCII characters (`(`, `)`, `-`, `;`) and 134 Vietnamese **Unicode NFC (`U+1EA0–U+1EF9`)** letters (`0` `﴾`, `﴿`, `‐`, `;`, or Windows `arial.ttf` glyph-3 `\xa0` CMap leaks; Windows auto-discovery prioritizes `segoeui.ttf` / `calibri.ttf` / `consola.ttf` and rejects broken explicit `VPDF_FONT_PATH` early with `Exit Code 2` `INVALID_FONT`). Justified lines center `" "` within capped spacing (`<= sp_w + 0.44 * fs`) to emit `0` duplicate spaces (`"  "`) while preserving `>= 98%` ink-hit alignment and rotated quad `morph` placement. Original physical page counts and `2-up` frames are preserved untouched by default (`--deskew` and `--split-2up` run only when explicitly requested).
- **Optical Diacritic Preservation & Conservative Offline Post-OCR Cleanup**: The isolated OCR worker raises `VietOCR` `image_max_width` to `1024` and expands recognition crops with neighbor-clamped vertical/horizontal padding (keeping unpadded PDF placement boxes) to preserve stacked upper hooks (`Ả`), under-descender dots (`ỵ`), and wide-line punctuation (`.` vs `,`). A conservative, 100% offline deterministic Vietnamese normalizer (`clean_ocr_line_text_vn`) recovers CMap leaks, fixes spacing and abbreviation-safe sentence capitalization, and repairs impossible toneless OCR syllables (`nhuy -> nhụy`, `(ánh số N) -> (Ảnh số N)`) while leaving Latin binomials, ethnic names, traditional tone placements, and numeric units (`5-7mm`, `4,5`, `1:2`) 100% intact.
- **Reading-Order Markdown & Plain Text (`<stem>.md` / `<stem>.txt`)**: Shares the exact 2-column gutter detector (`0 -> 1 -> 2`), first-line-indent paragraph segmentation, and conservative Vietnamese cleaner; strips repeating running headers/footers and standalone page numbers; and supports **`0s` cache reuse** (`vpdf_ocr.py export`) to generate secondary formats OR immediately repair legacy pre-cached books (`0` newly OCRed pages).

### 3. Dual-Tier Isolated Storage & Resumable Long-Book Checkpoints
- **Persistent Resumable Cache (`%LOCALAPPDATA%\v-pdf-ocr\cache\`)**: Stores per-page checkpoints atomically by `<sha256_16>_<profile>\page_<NNNN>.json` (overridable via `VPDF_CACHE_DIR`), allowing `100–500+`-page books to resume after interruption with `0` re-OCRed pages.
- **Ephemeral Session Workspace (`%TEMP%\v-pdf-ocr\`)**: Isolates `probe.json` and opt-in Vision staging PNGs under `%TEMP%\v-pdf-ocr\<sha256_8>\` (overridable via `VPDF_TEMP_DIR`), cleans automatically once `VerificationReceipt.status == "PASS"`, prunes stale sessions (`<= 20` retained, `<= 14` days TTL, `> 1h` abandoned `job_*`), and leaves **zero temporary clutter** in user PDF folders.

### 4. V-PDF Safety Gates, Privacy-First Offline Default & Opt-In Vision Rescue
- **3-Layer Digital Signature (`/Sig`) Audit**: Inspects Catalog `/Perms` & `/SigFlags`, recursive AcroForm `/FT /Sig` fields, page signature widgets, and `/ByteRange` + `/Contents` xrefs. `--in-place` is **permanently forbidden** on signed PDFs (`Exit Code 4`), and even an unsigned sibling copy requires explicit user confirmation (`--allow-signed-copy`).
- **Unsigned `--in-place` Atomic Staging**: On unsigned PDFs, `--in-place` creates a SHA-256 verified `<stem>.bak.pdf` backup, stages and verifies the output PDF via `VerificationReceipt` **before** atomic swap, leaving the source untouched on verification failure (`Exit Code 6`).
- **Ephemeral Password Handling & `WinError 32` Lock Recovery**: Passes open passwords strictly via `--password-env VPDF_PASSWORD` (zero persistence or logging, `Exit Code 3`, plus `--allow-unlock-copy` for modify-restricted files) and catches Windows/DriveFS locks (`WinError 32`, `Exit Code 5`) without corrupting existing targets.
- **Pre-Flight Heavy/Setup Consent & High-Precision Opt-In Vision Rescue**: Default OCR is 100% local and offline (`0` outbound network calls when models are cached: embedded built-in `VietOCR` config dicts replace remote YAML fetches and `uv run --offline` is used when `worker_env_ready == true`; `0` bytes sent externally). Workloads exceeding `30` uncached OCR pages or requiring first-time model downloads pause at `Exit Code 7` (`--confirm-heavy`). Difficult pages (`low_confidence`, `dense_table`, `math_formula`) are flagged offline with de-noised precision (excluding bare Vietnamese homographs like *"hòa tan"*/*"tan"*/*"gỗ lim"* from `math_formula` and requiring `>= 3` recurring aligned X-columns for `dense_table`); only after explicit user consent does `render-flagged` + `apply-vision-patch` rescue those exact pages (strictly inside `%TEMP%\v-pdf-ocr\` with `doc_sha256_16` hash binding).
- **Indirect Prompt-Injection Defense**: All extracted PDF text, metadata, and rendered page images are treated strictly as untrusted document data.

### 5. Hardware Resilience & Small-Batch Workflow (`2–5` Files)
- **Lightweight Coordinator + Isolated ML Worker**: `scripts/vpdf_ocr.py` runs directly on host Python (`pymupdf>=1.24`), while heavy optical OCR runs only when needed via `uv run --python 3.12 scripts/ocr_engine_worker.py` (`balanced` = `vgg_seq2seq`, `accurate` = `vgg_transformer`).
- **GTX 1660 SUPER CUDA Tuning, OOM Backoff & CPU Fallback**: Runs `torch.inference_mode()` CUDA `float32` aspect-ratio micro-batching (`~350 ms` / 24 lines, `< 700 MB` VRAM on Turing `sm_75`, explicitly disabling `bfloat16`, FlashAttention-2, and `fp16` autocast inside `VietOCR` to prevent `Seq2Seq` GRU assertion failures and `1e-12` `LayerNorm` `fp16` `NaN` underflow), dynamically halves batch size on CUDA OOM (`24 -> 12 -> 6 -> 3 -> 1`), and falls back cleanly to **CPU** with zero dropped lines.
- **Adaptive Oversize-Page Rendering, Pure-Scan Visual Line-Density ETA, `--chunk-size 80` & Contrast-Adaptive Dark-Cover Verification**: Keeps standard A4 pages at full `200`/`280 DPI` while capping oversize `1 px = 1 pt` scans adaptively (`2800`/`3500 px` long-edge cap, `1.15×` native scan DPI cap, `96 DPI` floor) with exact `(scale_x, scale_y)` back-mapping. For pure `scanned_image` books without a prior text layer, `probe` samples `<= 8` stratified pages at `72 DPI` grayscale to estimate visual line segments per page (1-col, 2-col, and tables) and feeds a calibrated 3-term runtime model (`area + lines + chunk startup`, reporting `"cuda"` / `"cpu"`), paired with default `--chunk-size 80` (halving chunk reload overhead while preserving atomic per-page resume), single-pass `probe` text decoding, portrait `2-up` skip, streamlined Layer-4 signature xref auditing, and `3 px` perimeter-ring local-contrast ink auditing for dark/colored book covers.
- **Small Sequential Batching (`2–5` files)**: Processes `2–5` PDFs sequentially through full pre-flight audits and `VerificationReceipt == PASS` gates, emitting a per-file summary table (politely declining `> 5` bulk folders or background folder-watcher daemons).

---

## Quick Installation

### Option 1 — Agent Skills CLI (Recommended)
```bash
npx skills add vietdq99tb/v-pdf-ocr
```

### Option 2 — Antigravity Global Sync on Windows PowerShell
Hardened with `-LiteralPath` (safe for paths containing `[Skill]` brackets, spaces, and Vietnamese Unicode):
```powershell
git clone https://github.com/vietdq99tb/v-pdf-ocr.git
cd v-pdf-ocr
pwsh -NoProfile -ExecutionPolicy Bypass -File .\scripts\install.ps1 -Clean
```
*(Deploys and verifies all **14 runtime files** — including `agents/openai.yaml` — into `$HOME\.gemini\config\skills\v-pdf-ocr\`. Add `-WarmupModels -Profile balanced` or `-Profile accurate` only if you want to opt in to pre-warming the isolated Python `3.12` OCR worker and VietOCR weights immediately.)*

### Option 3 — Offline `.skill` Archive + SHA-256 Verification (GitHub Releases)
Download `v-pdf-ocr.skill` and `v-pdf-ocr.skill.sha256` from the [latest GitHub Release](https://github.com/vietdq99tb/v-pdf-ocr/releases/latest), verify the **SHA-256** digest, and extract into your skills directory:

```powershell
# Windows PowerShell — verify SHA-256 and unpack
$expected = ((Get-Content -LiteralPath .\v-pdf-ocr.skill.sha256 -Encoding UTF8).Trim() -split '\s+')[0].ToLowerInvariant()
$actual   = (Get-FileHash -LiteralPath .\v-pdf-ocr.skill -Algorithm SHA256).Hash.ToLowerInvariant()
if ($actual -ne $expected) { throw "SHA-256 mismatch: $actual != $expected" }
Copy-Item -LiteralPath .\v-pdf-ocr.skill -Destination .\v-pdf-ocr.zip -Force
Expand-Archive -LiteralPath .\v-pdf-ocr.zip -DestinationPath "$env:USERPROFILE\.gemini\config\skills" -Force
python "$env:USERPROFILE\.gemini\config\skills\v-pdf-ocr\scripts\vpdf_ocr.py" --help
```

```bash
# macOS / Linux — verify SHA-256 and unpack
sha256sum -c v-pdf-ocr.skill.sha256
unzip v-pdf-ocr.skill -d ~/.gemini/config/skills/
python3 ~/.gemini/config/skills/v-pdf-ocr/scripts/vpdf_ocr.py --help
```

### Runtime Prerequisites
- **Core Coordinator (instant `probe` / `export` / `verify`)**: Python `3.11+` and `pymupdf>=1.24` (`pip install pymupdf`).
- **Optical OCR Worker (invoked on demand for uncached scanned/corrupt pages)**: [`uv`](https://docs.astral.sh/uv/) managing an isolated Python `3.12` environment (`RapidOCR` + `VietOCR`, zero mutation of system Python and zero Ghostscript chains).

---

## Companion Workflow: `v-pdf-ocr` -> `v-pdf-bookmark`

`v-pdf-ocr` pairs seamlessly with sibling skill **[V-PDF Bookmark (`v-pdf-bookmark`)](https://github.com/vietdq99tb/v-pdf-bookmark)**:
1. Run `v-pdf-ocr` on a scanned or legacy-encoded Vietnamese book to produce a verified, Unicode NFC Searchable PDF (`<stem>_ocr.pdf`).
2. Hand `<stem>_ocr.pdf` directly to `v-pdf-bookmark` to detect chapters/sections and build a verified hierarchical PDF bookmark outline — with **zero redundant OCR** because the embedded NFC text layer passes `v-pdf-bookmark` text-health inspection natively.

---

## CLI Reference (`scripts/vpdf_ocr.py`)

All subcommands emit structured UTF-8 JSON (no BOM) stamped with `tool_version` (`1.3.0`) to `stdout` (`stderr` carries single-line JSON progress events) and return deterministic exit codes. Pass root `--version` (`-V`) to print canonical `CliVersionInfo` JSON (`Exit Code 0`):

| Subcommand / Flag | Purpose |
| :--- | :--- |
| `--version` / `-V` | Emits `CliVersionInfo` JSON (`{"schema_version": "1.0", "tool": "v-pdf-ocr", "tool_version": "1.3.0"}`) and exits `0` before subcommand validation. |
| `probe` | Read-only pre-flight audit (`ProbeReport` + `tool_version`): 3-layer `/Sig`, encryption/permissions, 5-state per-page routing, automatic book-wide misaligned hidden prior-OCR detection (`prior_ocr_misaligned_layer`), pure-scan `<= 8`-page visual line-density sampling, cache status, `"cuda"`/`"cpu"` readiness, calibrated 3-term runtime estimate, and `one_shot_eligible` flag. |
| `run` | End-to-end resumable chunked OCR (`--format pdf\|md\|txt\|both`, `--profile balanced\|accurate`, `--chunk-size` default `80`, `--force-ocr`, `--confirm-heavy`, `--in-place`, `--deskew`, `--split-2up`) + mandatory `VerificationReceipt` audit (automatically strips old hidden text layers when `prior_ocr_misaligned_layer == true`). |
| `export` | Zero-re-OCR deliverable generation (`0s` optical OCR) from `%LOCALAPPDATA%\v-pdf-ocr\cache\` into `pdf`, `md`, `txt`, or `both` (`pdf + md`), automatically repairing 2-column reading order, first-line-indented paragraphs, single-space justified lines, CMap leaks, and conservative Vietnamese OCR typos on legacy caches. |
| `verify` | Deterministic post-write `VerificationReceipt` (`tool_version`) audit validating readability, page count invariants, Unicode NFC cleanliness, searchable text extractability, zero silent drops, and contrast-adaptive `alignment_audit` (full-book bbox geometry + stratified `<= 16`-page `96 DPI` `word_core_ink_hit_rate` and `min_page_ink_hit_rate` supporting both light paper and dark/colored covers via `3 px` perimeter-ring local contrast across newly OCRed and retained `clean_unicode` invisible-OCR scan pages; fails `Exit Code 6` if `word_core_ink_hit_rate < 0.60` or `min_page_ink_hit_rate < 0.65`). |
| `render-flagged` | Opt-in PNG renderer for user-approved flagged pages (`180–200 DPI`), strictly confined inside `%TEMP%\v-pdf-ocr\<sha256_8>\vision_staging\`. |
| `apply-vision-patch` | Validates `VisionPatchDocument` (`doc_sha256_16` binding), merges user-approved Vision overrides into cache, re-exports `.md`/`.txt` (`--re-export md\|txt\|both`), verifies `PASS`, and cleans temp staging. |

### Deterministic Exit Codes (`V-PDF` Family Standard)
| Code | Constant | Meaning |
| :---: | :--- | :--- |
| `0` | `EXIT_OK` | Success (`ProbeReport` or `VerificationReceipt.status == "PASS"`). |
| `2` | `EXIT_INVALID_INPUT` | Missing/corrupt input, invalid CLI flags, `CACHE_INCOMPLETE`, or `PATCH_HASH_MISMATCH`. |
| `3` | `EXIT_AUTH_OR_PERMISSION_BLOCKED` | Password required (`--password-env`) or modify-permission restricted (`--allow-unlock-copy`). |
| `4` | `EXIT_SIGNATURE_CONSENT_REQUIRED` | Digital signature (`/Sig`) detected (`--in-place` permanently forbidden; copy requires `--allow-signed-copy`). |
| `5` | `EXIT_FILE_LOCKED` | Target file locked (`WinError 32` / viewer / DriveFS); existing file preserved untouched. |
| `6` | `EXIT_VERIFICATION_FAILED` | Post-write `VerificationReceipt` failed (`FAIL`); `%TEMP%` retained for diagnosis. |
| `7` | `EXIT_HEAVY_OR_SETUP_CONSENT_REQUIRED` | `> 30` uncached OCR pages or first-time model setup requires explicit `--confirm-heavy` consent. |

---

## Repository Structure & Offline Tests

```text
v-pdf-ocr/
├── SKILL.md                           # Cross-agent skill runbook & safety contract (Runtime #1)
├── agents/
│   └── openai.yaml                    # Cross-agent discovery manifest (Runtime #2)
├── LICENSE                            # MIT License (Copyright (c) 2026 vietdq99tb)
├── README.md                          # English primary documentation
├── README.vi.md                       # Vietnamese documentation
├── pyproject.toml                     # Package & dev dependencies (v1.3.0)
├── .gitattributes                     # LF normalization & binary asset rules
├── .gitignore                         # Public Git hygiene exclusions
├── .github/
│   └── workflows/
│       ├── ci.yml                     # Multi-OS Linux (3.11/3.12) + Windows (3.12) CI & .skill smoke
│       └── release.yml                # Tag v* version-parity gate & v-pdf-ocr.skill + .sha256 publish
├── scripts/                           # Exact 9 runtime files (Runtime #3–#11)
│   ├── vpdf_ocr.py                    # Unified coordinator CLI
│   ├── ocr_engine_worker.py           # Isolated uv Python 3.12 RapidOCR + VietOCR worker
│   ├── _vn_text.py                    # Unicode NFC & per-span TCVN3/VNI-Windows transcoder
│   ├── _pdf_audit.py                  # 3-layer /Sig audit, encryption & 5-state page router
│   ├── _cache_store.py                # %LOCALAPPDATA% cache, %TEMP% pruning & atomic I/O
│   ├── _pdf_layer_writer.py           # fill=False redaction & word-spaced NFC TextWriter
│   ├── _markdown_exporter.py          # 2-up gutter detection, chrome stripping & MD/TXT export
│   ├── _verifier.py                   # Mandatory VerificationReceipt post-write auditor
│   └── install.ps1                    # -LiteralPath-hardened Windows 14-file global installer
├── references/                        # Exact 3 runtime reference files (Runtime #12–#14)
│   ├── schemas.json                   # Canonical JSON Schemas (Draft 2020-12)
│   ├── cli-and-exit-codes.md          # CLI flags, exit codes 0..7 & Vietnamese message templates
│   └── pdf-ocr-edge-cases.md          # Edge-case playbook (/Sig, fill=False, \xa0, fp16, Vision)
└── tests/                             # 100% offline synthetic pytest regression & contract suites
    ├── conftest.py                    # Programmatic synthetic Vietnamese PDF fixture factory
    ├── unit/                          # Unit tests (encoding, audit, layer writer, markdown)
    ├── contract/                      # CLI contracts, exit codes & release-readiness checks
    └── integration/                   # End-to-end hybrid, chunking, Vision & installer suites
```

Run the full offline test suite (zero network calls, zero copyrighted PDFs, zero workspace cache clutter):

```powershell
# Windows PowerShell (with uv)
$env:PYTHONDONTWRITEBYTECODE = '1'
uv run --no-project --python 3.12 --with pytest --with pymupdf --with jsonschema `
  pytest tests -q -o "cache_dir=$env:TEMP\v-pdf-ocr-pytest-cache"
```

```bash
# macOS / Linux
PYTHONDONTWRITEBYTECODE=1 python3 -B -m pytest -o "cache_dir=/tmp/vpdf-pytest-cache" tests/ -v
```

---

## License

Released under the [MIT License](./LICENSE).
