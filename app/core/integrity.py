"""Integrity verification, atomic publishing, and safe wipe/cleanup utilities."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from app.core.env import (
    FFPROBE_BIN,
    IS_WINDOWS,
    STAGING_DIR,
    ensure_within,
    job_staging_dir,
    safe_rmtree,
    safe_unlink,
    unique_dest_path,
    validate_destination_dir,
)

logger = logging.getLogger("tidm.integrity")

_TEMP_SUFFIXES = (".part", ".ytdl", ".temp", ".tmp", ".aria2", ".aria2__temp")
_MEDIA_CONTAINER_EXTS = {
    ".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".flv", ".ts",
    ".mp3", ".m4a", ".aac", ".opus", ".ogg", ".flac", ".wav",
}


@dataclass
class IntegrityResult:
    ok: bool
    reason: str
    duration: Optional[float] = None
    size_bytes: int = 0
    format_name: Optional[str] = None
    streams: int = 0


def _subprocess_creationflags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0


def is_temp_artifact(path: Path) -> bool:
    lower = path.name.lower()
    if lower.endswith(_TEMP_SUFFIXES):
        return True
    if ".part-frag" in lower or lower.endswith(".part"):
        return True
    if ".aria2" in lower and lower.endswith(".aria2"):
        return True
    return False


def verify_media_file(file_path: Path) -> IntegrityResult:
    """Validate a downloaded media container using portable ./bin/ffprobe."""
    if not file_path.exists() or not file_path.is_file():
        return IntegrityResult(ok=False, reason="Output file is missing.")
    size = file_path.stat().st_size
    if size <= 0:
        return IntegrityResult(ok=False, reason="Output file is empty (0 bytes).")
    if not FFPROBE_BIN.is_file():
        return IntegrityResult(ok=False, reason="Portable ffprobe binary missing in ./bin/.")

    cmd = [
        str(FFPROBE_BIN),
        "-v", "error",
        "-show_entries", "format=duration,size,format_name",
        "-show_entries", "stream=codec_type,codec_name",
        "-of", "json",
        str(file_path),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            creationflags=_subprocess_creationflags(),
        )
    except subprocess.TimeoutExpired:
        return IntegrityResult(ok=False, reason="ffprobe timed out while validating media container.")
    except OSError as exc:
        return IntegrityResult(ok=False, reason=f"ffprobe failed to execute: {exc}")

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "invalid container").strip().splitlines()
        short_err = err[-1][:140] if err else f"exit code {proc.returncode}"
        return IntegrityResult(ok=False, reason=f"ffprobe validation failed: {short_err}", size_bytes=size)

    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        return IntegrityResult(ok=False, reason="ffprobe returned malformed JSON metadata.", size_bytes=size)

    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    if not streams:
        return IntegrityResult(ok=False, reason="Media file contains no readable audio/video streams.", size_bytes=size)

    duration_raw = fmt.get("duration")
    duration: Optional[float] = None
    if duration_raw is not None:
        try:
            duration = float(duration_raw)
        except (TypeError, ValueError):
            duration = None

    has_av_stream = any(s.get("codec_type") in ("audio", "video") for s in streams)
    if has_av_stream and duration is not None and duration <= 0:
        return IntegrityResult(ok=False, reason="Media file reports zero or negative duration.", size_bytes=size)

    return IntegrityResult(
        ok=True,
        reason="Verified by ffprobe.",
        duration=duration,
        size_bytes=size,
        format_name=fmt.get("format_name"),
        streams=len(streams),
    )


def verify_direct_file(file_path: Path, expected_size: Optional[int] = None) -> IntegrityResult:
    """Validate a completed direct/aria2 file against existence, control files, and expected size."""
    if not file_path.exists() or not file_path.is_file():
        return IntegrityResult(ok=False, reason="Downloaded file is missing from disk.")
    aria_ctrl = Path(f"{file_path}.aria2")
    if aria_ctrl.exists():
        return IntegrityResult(ok=False, reason="Incomplete download: .aria2 control file still present.")
    size = file_path.stat().st_size
    if size <= 0 and (expected_size is None or expected_size > 0):
        return IntegrityResult(ok=False, reason="Downloaded file is empty (0 bytes).")
    if expected_size and expected_size > 0 and size != expected_size:
        return IntegrityResult(
            ok=False,
            reason=f"Size mismatch: got {size:,} bytes, expected {expected_size:,} bytes.",
            size_bytes=size,
        )
    return IntegrityResult(ok=True, reason="Size and control-file check passed.", size_bytes=size)


def verify_sha256(file_path: Path, expected_hex: str) -> bool:
    """Compute streaming SHA-256 digest and verify match (constant-time compare)."""
    import hmac

    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return hmac.compare_digest(digest.hexdigest().lower(), expected_hex.strip().lower())


def pick_staged_media_output(staging_path: Path, preferred_path: Optional[Path] = None) -> Optional[Path]:
    """Identify the final completed media file inside ./data/staging/<job_id>/."""
    if preferred_path and preferred_path.is_file() and not is_temp_artifact(preferred_path):
        try:
            ensure_within(preferred_path, STAGING_DIR)
            return preferred_path
        except ValueError:
            pass

    if not staging_path.exists():
        return None

    candidates: list[Path] = []
    for item in staging_path.iterdir():
        if not item.is_file() or is_temp_artifact(item):
            continue
        # Skip raw sidecar thumbnails/subtitles/metadata when media exists
        if item.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".json", ".description", ".srt", ".vtt", ".ass"}:
            continue
        candidates.append(item)

    if not candidates:
        return None

    # Prefer known media containers, then largest file
    media = [c for c in candidates if c.suffix.lower() in _MEDIA_CONTAINER_EXTS]
    pool = media if media else candidates
    pool.sort(key=lambda p: p.stat().st_size, reverse=True)
    return pool[0]


def atomic_publish(source_file: Path, dest_dir: str | Path, target_filename: Optional[str] = None) -> Path:
    """Safely publish a verified staging file into `dest_dir` WITHOUT ever overwriting existing files.

    Uses a sibling temp file + fsync + os.replace for crash-safe cross-drive moves.
    """
    validated_dir = validate_destination_dir(dest_dir)
    if not source_file.is_file():
        raise FileNotFoundError(f"Source file does not exist: {source_file}")

    final_name = target_filename or source_file.name
    final_path = unique_dest_path(validated_dir, final_name)
    source_size = source_file.stat().st_size

    # Fast path: same filesystem/drive atomic rename (final_path verified non-existent)
    try:
        if os.path.splitdrive(str(source_file.resolve()))[0].lower() == os.path.splitdrive(str(validated_dir))[0].lower():
            os.replace(source_file, final_path)
            return final_path
    except OSError:
        # Fall back to copy-fsync-replace across volumes
        pass

    tmp_path = validated_dir / f".tidm-tmp-{uuid.uuid4().hex[:12]}.part"
    try:
        with source_file.open("rb") as src, tmp_path.open("wb") as dst:
            shutil.copyfileobj(src, dst, length=1024 * 1024)
            dst.flush()
            os.fsync(dst.fileno())
        if tmp_path.stat().st_size != source_size:
            raise IOError("Copied file size did not match source staging file.")
        # Re-check uniqueness right before replace
        if final_path.exists():
            final_path = unique_dest_path(validated_dir, final_name)
        os.replace(tmp_path, final_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    # Only delete staging source after successful atomic publish
    try:
        ensure_within(source_file, STAGING_DIR)
        source_file.unlink(missing_ok=True)
    except (ValueError, OSError):
        pass
    return final_path


def cleanup_job_staging(job_id: str) -> bool:
    """Safely remove ./data/staging/<job_id>/ after publishing or wiping a job."""
    sdir = job_staging_dir(job_id)
    return safe_rmtree(sdir, STAGING_DIR)


def wipe_aria2_remnants(file_paths: Iterable[Path], allowed_dir: Path) -> int:
    """Delete ONLY `.aria2` control files and incomplete files belonging to a failed aria2 job.

    NEVER deletes files outside `allowed_dir` or completed files lacking a paired `.aria2` file
    unless explicitly inside ./data/staging/.
    """
    removed = 0
    resolved_allowed = allowed_dir.resolve()
    is_staging = resolved_allowed == STAGING_DIR.resolve() or STAGING_DIR.resolve() in resolved_allowed.parents

    for fp in file_paths:
        try:
            target = fp.resolve()
        except OSError:
            continue
        if target == resolved_allowed or resolved_allowed not in target.parents:
            logger.warning("Refused to wipe aria2 path outside allowed dir: %s", target)
            continue
        ctrl = Path(f"{target}.aria2")
        has_ctrl = ctrl.exists()
        if has_ctrl:
            if safe_unlink(ctrl, resolved_allowed):
                removed += 1
            if target.exists() and target.is_file():
                if safe_unlink(target, resolved_allowed):
                    removed += 1
        elif is_staging and target.exists() and target.is_file():
            if safe_unlink(target, resolved_allowed):
                removed += 1
        elif target.name.lower().endswith((".part", ".aria2", ".aria2__temp")):
            if safe_unlink(target, resolved_allowed):
                removed += 1
    return removed
