"""Dual-tier %TEMP% session workspace & %LOCALAPPDATA% persistent per-page cache store,
atomic UTF-8 no-BOM LF I/O, and canonical CLI exit code / error envelope helpers.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Canonical release version & exit codes aligned with V-PDF family contract
TOOL_VERSION = "1.2.0"

EXIT_OK = 0
EXIT_INVALID_INPUT = 2
EXIT_AUTH_OR_PERMISSION_BLOCKED = 3
EXIT_SIGNATURE_CONSENT_REQUIRED = 4
EXIT_FILE_LOCKED = 5
EXIT_VERIFICATION_FAILED = 6
EXIT_HEAVY_OR_SETUP_CONSENT_REQUIRED = 7


class TempSessionStorePolicy:
    """Retention & pruning constants for ephemeral %TEMP%/v-pdf-ocr storage."""

    MAX_RETAINED_SESSIONS: int = 20
    SESSION_TTL_SECONDS: int = 14 * 86400
    ABANDONED_JOB_GRACE_SECONDS: int = 3600


_SHA8_DIR_RE = re.compile(r"^[0-9a-f]{8}$")


def configure_utf8_stdio() -> None:
    """Enforce UTF-8 without BOM on stdout/stderr to avoid Windows cp1252 mojibake."""
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace", newline="\n")
            except Exception:
                pass


def utc_now_iso() -> str:
    """Return ISO-8601 UTC timestamp string (YYYY-MM-DDTHH:MM:SSZ)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: Path | str) -> str:
    """Compute lowercase 64-char SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def is_lock_error(exc: BaseException) -> bool:
    """Return True if an OS error represents a Windows file-sharing lock (WinError 32/33 or PermissionError)."""
    winerr = getattr(exc, "winerror", None)
    if winerr in (32, 33, 5):
        return True
    return isinstance(exc, PermissionError)


def atomic_write_bytes(target_path: Path | str, data: bytes) -> int:
    """Atomically write raw bytes via a sibling temp file + os.replace.

    Preserves target untouched if target is locked (raises PermissionError on WinError 32).
    """
    target = Path(target_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(str(tmp_path), str(target))
        return len(data)
    except OSError as exc:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        if is_lock_error(exc):
            raise PermissionError(exc.errno or 13, str(exc), str(target)) from exc
        raise


def atomic_write_text(target_path: Path | str, text: str) -> int:
    """Atomically write UTF-8 without BOM text with LF (\\n) newlines."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    raw = normalized.encode("utf-8")
    return atomic_write_bytes(target_path, raw)


def atomic_write_json(target_path: Path | str, payload: Any) -> int:
    """Atomically write JSON as UTF-8 without BOM with LF newlines."""
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    return atomic_write_text(target_path, serialized)


def read_json_utf8(path: Path | str) -> Any:
    """Read a UTF-8 JSON file cleanly."""
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def get_temp_root() -> Path:
    """Resolve ephemeral session workspace root (%TEMP%\\v-pdf-ocr or VPDF_TEMP_DIR)."""
    override = os.environ.get("VPDF_TEMP_DIR", "").strip()
    if override:
        root = Path(override)
    else:
        root = Path(tempfile.gettempdir()) / "v-pdf-ocr"
    root.mkdir(parents=True, exist_ok=True)
    return root


def get_cache_root() -> Path:
    """Resolve durable per-page cache root (%LOCALAPPDATA%\\v-pdf-ocr\\cache or VPDF_CACHE_DIR)."""
    override = os.environ.get("VPDF_CACHE_DIR", "").strip()
    if override:
        root = Path(override)
    else:
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            root = Path(local_app) / "v-pdf-ocr" / "cache"
        else:
            root = Path.home() / ".cache" / "v-pdf-ocr" / "cache"
    root.mkdir(parents=True, exist_ok=True)
    return root


def is_within_temp_root(candidate: Path | str) -> bool:
    """Return True iff candidate resolves strictly inside get_temp_root()."""
    try:
        root_resolved = get_temp_root().resolve()
        cand_resolved = Path(candidate).resolve()
        cand_norm = os.path.normcase(str(cand_resolved))
        root_norm = os.path.normcase(str(root_resolved))
        return cand_norm == root_norm or cand_norm.startswith(root_norm + os.sep)
    except Exception:
        return False


def get_session_dir(sha256_8: str, *, create: bool = True) -> Path:
    """Return %TEMP%\\v-pdf-ocr\\<sha256_8> session directory."""
    sdir = get_temp_root() / sha256_8
    if create:
        sdir.mkdir(parents=True, exist_ok=True)
    return sdir


def get_vision_staging_dir(sha256_8: str, *, create: bool = True) -> Path:
    """Return default opt-in Vision staging directory inside %TEMP%."""
    vdir = get_session_dir(sha256_8, create=create) / "vision_staging"
    if create:
        vdir.mkdir(parents=True, exist_ok=True)
    return vdir


def get_doc_cache_dir(sha256_16: str, profile: str, *, create: bool = True) -> Path:
    """Return %LOCALAPPDATA%\\v-pdf-ocr\\cache\\<sha256_16>_<profile>."""
    cdir = get_cache_root() / f"{sha256_16}_{profile}"
    if create:
        cdir.mkdir(parents=True, exist_ok=True)
    return cdir


def page_cache_path(cache_dir: Path | str, page_num: int) -> Path:
    """Return canonical zero-padded per-page cache file path (page_0001.json)."""
    return Path(cache_dir) / f"page_{int(page_num):04d}.json"


def save_page_cache_entry(cache_dir: Path | str, entry: dict[str, Any]) -> Path:
    """Atomically persist a single PageCacheEntry to %LOCALAPPDATA% cache."""
    page_num = int(entry["page_num"])
    dst = page_cache_path(cache_dir, page_num)
    atomic_write_json(dst, entry)
    return dst


def load_page_cache_entry(cache_dir: Path | str, page_num: int) -> dict[str, Any] | None:
    """Load a PageCacheEntry from cache, returning None if absent or unreadable."""
    src = page_cache_path(cache_dir, page_num)
    if not src.is_file():
        return None
    try:
        data = read_json_utf8(src)
        if not isinstance(data, dict):
            return None
        if data.get("schema_version") != "1.0":
            return None
        if int(data.get("page_num", -1)) != int(page_num):
            return None
        return data
    except Exception:
        return None


def list_cached_pages(
    cache_dir: Path | str,
    expected_sha256_16: str | None = None,
    expected_profile: str | None = None,
) -> set[int]:
    """Return set of 1-based page numbers with valid cached PageCacheEntry files."""
    cdir = Path(cache_dir)
    if not cdir.is_dir():
        return set()
    found: set[int] = set()
    for p in cdir.glob("page_*.json"):
        m = re.fullmatch(r"page_(\d+)\.json", p.name)
        if not m:
            continue
        pnum = int(m.group(1))
        entry = load_page_cache_entry(cdir, pnum)
        if entry is None:
            continue
        if expected_sha256_16 and entry.get("doc_sha256_16") != expected_sha256_16:
            continue
        if expected_profile and entry.get("profile") != expected_profile:
            continue
        found.add(pnum)
    return found


def prune_temp_sessions(
    *,
    now_ts: float | None = None,
    keep_sha256_8: str | None = None,
) -> dict[str, int]:
    """Prune stale %TEMP%\\v-pdf-ocr directories per TempSessionStorePolicy."""
    now = time.time() if now_ts is None else float(now_ts)
    root = get_temp_root()
    pruned_sessions = 0
    pruned_jobs = 0

    sha_sessions: list[tuple[float, Path]] = []
    for child in list(root.iterdir()):
        try:
            mtime = child.stat().st_mtime
        except OSError:
            continue

        if child.name.startswith("job_"):
            if (now - mtime) > TempSessionStorePolicy.ABANDONED_JOB_GRACE_SECONDS:
                try:
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
                    pruned_jobs += 1
                except OSError:
                    pass
            continue

        if not child.is_dir():
            continue

        if _SHA8_DIR_RE.fullmatch(child.name):
            if keep_sha256_8 and child.name == keep_sha256_8:
                sha_sessions.append((mtime, child))
                continue
            if (now - mtime) > TempSessionStorePolicy.SESSION_TTL_SECONDS:
                shutil.rmtree(child, ignore_errors=True)
                pruned_sessions += 1
            else:
                sha_sessions.append((mtime, child))

    # Keep at most MAX_RETAINED_SESSIONS newest sessions
    sha_sessions.sort(key=lambda item: item[0], reverse=True)
    for _mtime, old_dir in sha_sessions[TempSessionStorePolicy.MAX_RETAINED_SESSIONS :]:
        if keep_sha256_8 and old_dir.name == keep_sha256_8:
            continue
        shutil.rmtree(old_dir, ignore_errors=True)
        pruned_sessions += 1

    return {"pruned_sessions": pruned_sessions, "pruned_jobs": pruned_jobs}


def cleanup_session_temp(sha256_8: str, *, now_ts: float | None = None) -> bool:
    """Delete transient session artifacts under %TEMP%\\v-pdf-ocr\\<sha256_8> and prune stale sessions."""
    sdir = get_session_dir(sha256_8, create=False)
    try:
        if sdir.exists():
            shutil.rmtree(sdir)
        prune_temp_sessions(now_ts=now_ts)
        return not sdir.exists()
    except OSError:
        return False


def make_error_envelope(
    error_code: str,
    exit_code: int,
    message: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build canonical CliErrorEnvelope payload."""
    return {
        "tool_version": TOOL_VERSION,
        "status": "ERROR",
        "error_code": str(error_code),
        "exit_code": int(exit_code),
        "message": str(message),
        "details": dict(details) if details is not None else {},
    }


def emit_json_stdout(payload: dict[str, Any]) -> None:
    """Write machine-parseable UTF-8 JSON to stdout."""
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    sys.stdout.flush()


def emit_stderr_event(event: dict[str, Any]) -> None:
    """Write compact single-line JSON progress event to stderr."""
    sys.stderr.write(json.dumps(event, ensure_ascii=False) + "\n")
    sys.stderr.flush()
