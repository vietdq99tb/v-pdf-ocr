"""Release-readiness contract tests for V-PDF OCR (Feature 002-github-release-readiness).

100% offline, stdlib-only parsing (zero extra third-party deps beyond pytest/pymupdf/jsonschema),
and zero artifacts written inside the repository root.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import _cache_store as cs
from conftest import REPO_ROOT

CANONICAL_RUNTIME_FILES: tuple[str, ...] = (
    "SKILL.md",
    "agents/openai.yaml",
    "scripts/vpdf_ocr.py",
    "scripts/ocr_engine_worker.py",
    "scripts/_vn_text.py",
    "scripts/_pdf_audit.py",
    "scripts/_cache_store.py",
    "scripts/_pdf_layer_writer.py",
    "scripts/_markdown_exporter.py",
    "scripts/_verifier.py",
    "scripts/install.ps1",
    "references/schemas.json",
    "references/cli-and-exit-codes.md",
    "references/pdf-ocr-edge-cases.md",
)


def _parse_openai_yaml(text: str) -> dict[str, dict[str, object]]:
    """Minimal deterministic parser for agents/openai.yaml without PyYAML dependency."""
    parsed: dict[str, dict[str, object]] = {}
    section: str | None = None
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not raw_line.startswith(" ") and stripped.endswith(":"):
            section = stripped[:-1].strip()
            parsed[section] = {}
            continue
        if section is not None and ":" in stripped:
            key, val_raw = stripped.split(":", 1)
            key = key.strip()
            val_s = val_raw.strip()
            if val_s.startswith('"') and val_s.endswith('"') and len(val_s) >= 2:
                val: object = val_s[1:-1]
            elif val_s == "true":
                val = True
            elif val_s == "false":
                val = False
            else:
                val = val_s
            parsed[section][key] = val
    return parsed


def test_license_and_pyproject_metadata_contract() -> None:
    """US1 / FR-002: Verify MIT LICENSE (Copyright (c) 2026 vietdq99tb) and pyproject.toml metadata."""
    license_path = REPO_ROOT / "LICENSE"
    assert license_path.is_file(), "Root LICENSE file missing"
    license_raw = license_path.read_bytes()
    assert not license_raw.startswith(b"\xef\xbb\xbf"), "LICENSE must not contain UTF-8 BOM"
    assert b"\r" not in license_raw, "LICENSE must use LF line endings"
    license_text = license_raw.decode("utf-8")
    assert "MIT License" in license_text
    assert "Copyright (c) 2026 vietdq99tb" in license_text
    assert "Permission is hereby granted, free of charge" in license_text

    pyproject_path = REPO_ROOT / "pyproject.toml"
    assert pyproject_path.is_file()
    pyproject_raw = pyproject_path.read_bytes()
    assert not pyproject_raw.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in pyproject_raw
    pyproject_data = tomllib.loads(pyproject_raw.decode("utf-8"))
    project = pyproject_data["project"]
    assert project["name"] == "v-pdf-ocr"
    assert project["version"] == "1.3.0"
    assert cs.TOOL_VERSION == "1.3.0"
    assert cs.TOOL_VERSION == project["version"]
    assert project["readme"] == "README.md"
    assert project["requires-python"] == ">=3.11"


def test_agents_openai_yaml_discovery_manifest_contract() -> None:
    """US1 / FR-003: Verify agents/openai.yaml cross-agent discovery fields & encoding."""
    manifest_path = REPO_ROOT / "agents" / "openai.yaml"
    assert manifest_path.is_file(), "agents/openai.yaml missing"
    raw = manifest_path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), "agents/openai.yaml must not contain UTF-8 BOM"
    assert b"\r" not in raw, "agents/openai.yaml must use LF line endings"

    data = _parse_openai_yaml(raw.decode("utf-8"))
    assert "interface" in data and "policy" in data
    iface = data["interface"]
    policy = data["policy"]

    assert iface.get("display_name") == "V-PDF OCR"
    short_desc = iface.get("short_description")
    assert isinstance(short_desc, str)
    assert "\n" not in short_desc
    assert 20 <= len(short_desc) <= 200
    assert "Vietnamese" in short_desc and "Searchable PDF" in short_desc

    default_prompt = iface.get("default_prompt")
    assert isinstance(default_prompt, str)
    assert "$v-pdf-ocr" in default_prompt
    assert "original file" in default_prompt.lower() or "non-destructive" in default_prompt.lower()

    assert policy.get("allow_implicit_invocation") is True


def test_bilingual_readme_parity_and_contract_4() -> None:
    """US1 / FR-001 / SC-001: Verify README.md & README.vi.md parity, cross-links, badges, channels, CLI & exit codes."""
    en_path = REPO_ROOT / "README.md"
    vi_path = REPO_ROOT / "README.vi.md"
    assert en_path.is_file(), "README.md missing"
    assert vi_path.is_file(), "README.vi.md missing"

    en_raw = en_path.read_bytes()
    vi_raw = vi_path.read_bytes()
    for label, raw in (("README.md", en_raw), ("README.vi.md", vi_raw)):
        assert not raw.startswith(b"\xef\xbb\xbf"), f"{label} must not contain UTF-8 BOM"
        assert b"\r" not in raw, f"{label} must use LF line endings"

    en_text = en_raw.decode("utf-8")
    vi_text = vi_raw.decode("utf-8")

    # Bidirectional language switch links
    assert "./README.vi.md" in en_text or "(README.vi.md)" in en_text
    assert "./README.md" in vi_text or "(README.md)" in vi_text

    # Shared normative tokens required in BOTH English and Vietnamese docs (Contract 4)
    shared_required_tokens = (
        # Badges & GitHub repo slug
        "vietdq99tb/v-pdf-ocr/actions/workflows/ci.yml",
        "vietdq99tb/v-pdf-ocr/releases/latest",
        "./LICENSE",
        # 5-state hybrid routing & legacy VN
        "clean_unicode",
        "legacy_vn",
        "TCVN3",
        "VNI-Windows",
        "scanned_image",
        "corrupt_prior_ocr",
        "blank",
        # Searchable PDF NFC & PyMuPDF safety invariants
        "_ocr.pdf",
        "U+1EA0",
        "\\xa0",
        "fill=False",
        # Reading-order Markdown/Text, 2-up & dual storage
        "2-up",
        "%LOCALAPPDATA%\\v-pdf-ocr\\cache\\",
        "%TEMP%\\v-pdf-ocr\\",
        # Security, safety, hardware, Vision rescue & batching
        "/Sig",
        "--password-env",
        "WinError 32",
        "Vision",
        "fp16",
        "OOM",
        "CPU",
        # All 3 installation channels + SHA-256 verification
        "npx skills add vietdq99tb/v-pdf-ocr",
        "scripts\\install.ps1",
        "-WarmupModels",
        "v-pdf-ocr.skill",
        "v-pdf-ocr.skill.sha256",
        "SHA-256",
        # Sibling v-pdf-bookmark handoff
        "https://github.com/vietdq99tb/v-pdf-bookmark",
        "v-pdf-bookmark",
        # All 6 CLI subcommands + v1.1.0/v1.2.0 QA alignment & version traceability tokens
        "probe",
        "run",
        "export",
        "verify",
        "render-flagged",
        "apply-vision-patch",
        "--force-ocr",
        "alignment_audit",
        "--version",
        "tool_version",
        "prior_ocr_misaligned_layer",
        "min_page_ink_hit_rate",
        # v1.3.0 reading order, chunk size & version parity tokens
        "--chunk-size",
        "1.3.0",
        # Repo layout & test command
        "agents/openai.yaml",
        "pytest",
    )

    for label, text in (("README.md", en_text), ("README.vi.md", vi_text)):
        for token in shared_required_tokens:
            assert token in text, f"{label} missing required Contract 4 token: {token!r}"
        # Sequential 2-5 file batching (accept ASCII hyphen or en-dash)
        assert re.search(r"2[-–]5", text), f"{label} missing 2-5 file batching documentation"
        # All 7 deterministic exit codes: 0, 2, 3, 4, 5, 6, 7
        for code in ("0", "2", "3", "4", "5", "6", "7"):
            assert re.search(rf"\|\s*`{code}`\s*\|", text), (
                f"{label} missing exit code `{code}` row in exit code table"
            )

    # Verify runtime operational docs also document v1.3.0 tokens
    skill_text = (REPO_ROOT / "SKILL.md").read_text(encoding="utf-8")
    cli_ref_text = (REPO_ROOT / "references" / "cli-and-exit-codes.md").read_text(encoding="utf-8")
    edge_ref_text = (REPO_ROOT / "references" / "pdf-ocr-edge-cases.md").read_text(encoding="utf-8")
    for tok in ("--version", "tool_version", "prior_ocr_misaligned_layer", "min_page_ink_hit_rate", "--chunk-size 80"):
        assert tok in skill_text, f"SKILL.md missing v1.3.0 token: {tok!r}"
        assert tok in cli_ref_text, f"references/cli-and-exit-codes.md missing v1.3.0 token: {tok!r}"
    for tok in ("prior_ocr_misaligned_layer", "min_page_ink_hit_rate", "local_bg", "clean_ocr_line_text_vn"):
        assert tok in edge_ref_text, f"references/pdf-ocr-edge-cases.md missing v1.3.0 token: {tok!r}"


def _build_deterministic_skill_archive(repo_root: Path, dist_dir: Path) -> tuple[Path, Path]:
    """Build deterministic 14-file v-pdf-ocr.skill + v-pdf-ocr.skill.sha256 in dist_dir."""
    dist_dir.mkdir(parents=True, exist_ok=True)
    archive_path = dist_dir / "v-pdf-ocr.skill"
    checksum_path = dist_dir / "v-pdf-ocr.skill.sha256"

    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in CANONICAL_RUNTIME_FILES:
            src = repo_root / rel
            assert src.is_file(), f"Missing canonical runtime file: {rel}"
            raw = src.read_bytes()
            assert not raw.startswith(b"\xef\xbb\xbf"), f"UTF-8 BOM in runtime file: {rel}"
            normalized = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
            zi = zipfile.ZipInfo(filename=f"v-pdf-ocr/{rel}", date_time=(2026, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            zf.writestr(zi, normalized)

    digest = cs.sha256_file(archive_path)
    checksum_line = f"{digest}  v-pdf-ocr.skill\n"
    checksum_path.write_bytes(checksum_line.encode("utf-8"))
    return archive_path, checksum_path


def test_public_repo_hygiene_gitignore_gitattributes_encoding_and_zero_fitz() -> None:
    """US2 / FR-004 / FR-005 / FR-006 / SC-003: Verify hygiene rules, exact 9 scripts, UTF-8 no-BOM/LF, zero fitz."""
    gitignore_path = REPO_ROOT / ".gitignore"
    gitattributes_path = REPO_ROOT / ".gitattributes"
    assert gitignore_path.is_file(), ".gitignore missing"
    assert gitattributes_path.is_file(), ".gitattributes missing"

    gi_text = gitignore_path.read_text(encoding="utf-8")
    for required_pattern in (
        ".agents/",
        ".specify/",
        "specs/",
        "graphify-out/",
        "qa_sessions/",
        "*.skill",
        "__pycache__/",
        "*.py[cod]",
        ".pytest_cache/",
        ".venv/",
        "venv/",
        "*.tmp",
        "*.tmp.*",
        "*.bak.pdf",
        ".DS_Store",
        "Thumbs.db",
        "*.log",
        "*.swp",
        ".vscode/",
        ".idea/",
    ):
        assert required_pattern in gi_text, f".gitignore missing required exclusion: {required_pattern}"

    ga_text = gitattributes_path.read_text(encoding="utf-8")
    for required_rule in (
        "* text=auto eol=lf",
        "*.pdf binary",
        "*.png binary",
        "*.skill binary",
        "*.zip binary",
    ):
        assert required_rule in ga_text, f".gitattributes missing required rule: {required_rule}"

    # Verify scripts/ contains the exact 9 canonical runtime files and references/ contains exact 3 files
    actual_scripts = sorted(
        f"scripts/{p.name}"
        for p in (REPO_ROOT / "scripts").iterdir()
        if p.is_file()
    )
    expected_scripts = sorted(p for p in CANONICAL_RUNTIME_FILES if p.startswith("scripts/"))
    assert len(expected_scripts) == 9
    assert actual_scripts == expected_scripts, f"Unexpected scripts/ layout: {actual_scripts}"

    actual_refs = sorted(
        f"references/{p.name}"
        for p in (REPO_ROOT / "references").iterdir()
        if p.is_file()
    )
    expected_refs = sorted(p for p in CANONICAL_RUNTIME_FILES if p.startswith("references/"))
    assert len(expected_refs) == 3
    assert actual_refs == expected_refs, f"Unexpected references/ layout: {actual_refs}"

    # Verify PEP 723 lines 1-24 of scripts/ocr_engine_worker.py remain strictly frozen
    expected_pep723_header = [
        "# /// script",
        '# requires-python = ">=3.11,<3.13"',
        "# dependencies = [",
        '#   "pymupdf>=1.24",',
        '#   "rapidocr-onnxruntime>=1.3",',
        '#   "vietocr>=0.3.11",',
        '#   "torch>=2.2",',
        '#   "torchvision>=0.17",',
        '#   "setuptools<81",',
        '#   "pillow>=10.0",',
        '#   "numpy>=1.26",',
        "# ]",
        "#",
        "# [tool.uv.sources]",
        "# torch = [",
        '#   { index = "pytorch-cu126", marker = "sys_platform == \'win32\'" },',
        "# ]",
        "# torchvision = [",
        '#   { index = "pytorch-cu126", marker = "sys_platform == \'win32\'" },',
        "# ]",
        "#",
        "# [[tool.uv.index]]",
        '# name = "pytorch-cu126"',
        '# url = "https://download.pytorch.org/whl/cu126"',
    ]
    worker_lines = (REPO_ROOT / "scripts" / "ocr_engine_worker.py").read_text(encoding="utf-8").splitlines()
    assert worker_lines[:24] == expected_pep723_header, "Frozen PEP 723 header (lines 1-24) was modified!"

    # Verify UTF-8 no-BOM, LF-only, and zero deprecated fitz imports across all public tracked text files
    excluded_top_dirs = {
        ".git",
        ".agents",
        ".specify",
        "specs",
        "graphify-out",
        "qa_sessions",
        "__pycache__",
        ".pytest_cache",
        ".venv",
        "venv",
    }
    text_suffixes = {".py", ".md", ".json", ".ps1", ".yml", ".yaml", ".toml"}
    text_exact_names = {".gitignore", ".gitattributes", "LICENSE"}

    for path in sorted(REPO_ROOT.rglob("*")):
        rel = path.relative_to(REPO_ROOT)
        if any(part in excluded_top_dirs for part in rel.parts):
            continue
        if not path.is_file():
            continue
        if path.suffix in text_suffixes or path.name in text_exact_names:
            raw = path.read_bytes()
            assert not raw.startswith(b"\xef\xbb\xbf"), f"UTF-8 BOM found in {rel.as_posix()}"
            assert b"\r" not in raw, f"CR/CRLF found in {rel.as_posix()}"
            txt = raw.decode("utf-8")
            if path.suffix == ".py":
                assert not re.search(r"^\s*(?:import\s+fitz\b|from\s+fitz\b)", txt, re.M), (
                    f"Deprecated fitz import found in {rel.as_posix()}"
                )


def test_deterministic_14_file_skill_archive_build_unpack_and_cli_help(tmp_path: Path) -> None:
    """US2 / FR-004 / SC-005: Deterministic 14-file v-pdf-ocr.skill build, reproducibility, unpack & --help."""
    arch1, sha1 = _build_deterministic_skill_archive(REPO_ROOT, tmp_path / "dist1")
    arch2, sha2 = _build_deterministic_skill_archive(REPO_ROOT, tmp_path / "dist2")

    # Bit-for-bit deterministic zip bytes and SHA-256 checksum
    assert arch1.read_bytes() == arch2.read_bytes()
    assert sha1.read_text(encoding="utf-8") == sha2.read_text(encoding="utf-8")

    with zipfile.ZipFile(arch1, "r") as zf:
        assert zf.testzip() is None
        expected_names = [f"v-pdf-ocr/{rel}" for rel in CANONICAL_RUNTIME_FILES]
        assert len(expected_names) == 14
        assert zf.namelist() == expected_names
        for info in zf.infolist():
            assert info.date_time == (2026, 1, 1, 0, 0, 0)
            assert info.compress_type == zipfile.ZIP_DEFLATED
            assert (info.external_attr >> 16) == 0o644

        unpack_dir = tmp_path / "unpacked"
        zf.extractall(unpack_dir)

    cli = unpack_dir / "v-pdf-ocr" / "scripts" / "vpdf_ocr.py"
    assert cli.is_file()
    res = subprocess.run(
        [sys.executable, "-B", str(cli), "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert res.returncode == 0, res.stderr
    for subcmd in ("probe", "run", "export", "verify", "render-flagged", "apply-vision-patch"):
        assert subcmd in res.stdout

    res_ver = subprocess.run(
        [sys.executable, "-B", str(cli), "--version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert res_ver.returncode == 0, res_ver.stderr
    assert '"tool_version": "1.3.0"' in res_ver.stdout


def test_ci_workflow_contract() -> None:
    """US2 / FR-008: Verify .github/workflows/ci.yml triggers, Linux/Windows jobs, hygiene & 14-file smoke."""
    ci_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    assert ci_path.is_file(), ".github/workflows/ci.yml missing"
    raw = ci_path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in raw
    text = raw.decode("utf-8")

    for required in (
        "push:",
        "pull_request:",
        "main",
        "linux-core-tests:",
        "ubuntu-latest",
        '"3.11"',
        '"3.12"',
        "fonts-dejavu-core",
        "DejaVuSans.ttf",
        "pymupdf>=1.24",
        "pytest>=8.0",
        "jsonschema>=4.20",
        "import\\s+fitz",
        "windows-full-suite-and-skill-package:",
        "windows-latest",
        "pwsh",
        "v-pdf-ocr.skill",
        "v-pdf-ocr.skill.sha256",
        "Expand-Archive",
        "vpdf_ocr.py",
        "--help",
        "14",
    ):
        assert required in text, f"ci.yml missing required contract item: {required!r}"

    # Verify all 14 canonical runtime files appear in ci.yml packaging list
    for rel in CANONICAL_RUNTIME_FILES:
        assert f'"{rel}"' in text, f"ci.yml missing runtime file in .skill package list: {rel}"


def _validate_release_tag_parity(tag_name: str, pyproject_path: Path) -> str:
    """Validate semantic release tag (vX.Y.Z) matches [project].version in pyproject.toml."""
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag_name):
        raise ValueError(f"Invalid release tag format (expected vX.Y.Z): {tag_name!r}")
    project_version = str(tomllib.loads(pyproject_path.read_text(encoding="utf-8"))["project"]["version"])
    tag_version = tag_name[1:]
    if tag_version != project_version:
        raise ValueError(
            f"Release tag version mismatch: tag={tag_name!r} (version={tag_version!r}) "
            f"!= pyproject.toml version={project_version!r}"
        )
    return project_version


def test_release_tag_version_parity_and_sha256_verification(tmp_path: Path) -> None:
    """US3 / FR-009 / SC-005: Positive/negative tag parity against pyproject.toml & .sha256 integrity verification."""
    pyproject_path = REPO_ROOT / "pyproject.toml"

    # Positive: v1.3.0 matches pyproject.toml version 1.3.0
    assert _validate_release_tag_parity("v1.3.0", pyproject_path) == "1.3.0"

    # Negative: mismatched tag versions or invalid tag formats MUST fail fast
    for bad_tag in ("v1.0.0", "v1.1.0", "v1.2.0", "v1.3.1", "v2.0.0", "1.3.0", "v1.3.0-rc1"):
        try:
            _validate_release_tag_parity(bad_tag, pyproject_path)
            raise AssertionError(f"Expected tag parity failure for {bad_tag!r}")
        except ValueError as exc:
            assert bad_tag in str(exc)

    # Checksum file format & digest verification (positive + tamper detection)
    archive_path, checksum_path = _build_deterministic_skill_archive(REPO_ROOT, tmp_path / "release_dist")
    sha_raw = checksum_path.read_bytes()
    assert not sha_raw.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in sha_raw
    sha_line = sha_raw.decode("utf-8")
    m = re.fullmatch(r"([0-9a-f]{64})  v-pdf-ocr\.skill\n", sha_line)
    assert m is not None, f"Unexpected checksum format: {sha_line!r}"
    recorded_hex = m.group(1)
    assert recorded_hex == cs.sha256_file(archive_path)

    # Tampering a single byte MUST break digest equality
    tampered = tmp_path / "release_dist" / "tampered.skill"
    orig_bytes = archive_path.read_bytes()
    tampered.write_bytes(orig_bytes[:-1] + bytes([orig_bytes[-1] ^ 0xFF]))
    assert cs.sha256_file(tampered) != recorded_hex


def test_release_workflow_contract() -> None:
    """US3 / FR-009: Verify .github/workflows/release.yml tag trigger, version parity, 14-file build & gh publish."""
    rel_path = REPO_ROOT / ".github" / "workflows" / "release.yml"
    assert rel_path.is_file(), ".github/workflows/release.yml missing"
    raw = rel_path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in raw
    text = raw.decode("utf-8")

    for required in (
        "tags:",
        '"v*"',
        "permissions:",
        "contents: write",
        "build-and-publish-release:",
        "ubuntu-latest",
        '"3.12"',
        "tomllib",
        "pyproject.toml",
        "fonts-dejavu-core",
        "DejaVuSans.ttf",
        "pymupdf>=1.24",
        "pytest>=8.0",
        "jsonschema>=4.20",
        "import\\s+fitz",
        "$RUNNER_TEMP/dist",
        "v-pdf-ocr.skill",
        "v-pdf-ocr.skill.sha256",
        "sha256sum -c v-pdf-ocr.skill.sha256",
        "vpdf_ocr.py",
        "--help",
        "gh release view",
        "gh release upload",
        "--clobber",
        "gh release create",
        "V-PDF OCR $GITHUB_REF_NAME",
        "--generate-notes",
        "--verify-tag",
        "GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}",
    ):
        assert required in text, f"release.yml missing required contract item: {required!r}"

    # Ensure zero third-party Marketplace release action supply-chain dependency
    assert "softprops/action-gh-release" not in text

    # Ensure all 14 canonical runtime files appear in release.yml packaging list
    for rel in CANONICAL_RUNTIME_FILES:
        assert f'"{rel}"' in text, f"release.yml missing runtime file in .skill package list: {rel}"


