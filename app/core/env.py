"""Process-scoped portable environment, paths, logging, and filesystem safety guards."""

from __future__ import annotations

import logging
import logging.handlers
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Optional

# Single source of truth for portable layout (always relative to repo root).
ROOT_DIR: Path = Path(__file__).resolve().parents[2]
APP_DIR: Path = ROOT_DIR / "app"
BIN_DIR: Path = ROOT_DIR / "bin"
VENV_DIR: Path = ROOT_DIR / "venv" if (ROOT_DIR / "venv").exists() and not (ROOT_DIR / ".venv").exists() else ROOT_DIR / ".venv"
DATA_DIR: Path = ROOT_DIR / "data"
STAGING_DIR: Path = DATA_DIR / "staging"
THUMBS_DIR: Path = DATA_DIR / "thumbs"
LOGS_DIR: Path = DATA_DIR / "logs"
EXTENSION_DIR: Path = ROOT_DIR / "extension"
NATIVE_HOST_DIR: Path = EXTENSION_DIR / "native_host"

DB_PATH: Path = DATA_DIR / "state.db"
ARIA2_SESSION_PATH: Path = DATA_DIR / "aria2.session"
ARIA2_PID_PATH: Path = DATA_DIR / "aria2.pid"
IPC_STATE_PATH: Path = DATA_DIR / "ipc.json"
DEFAULT_IPC_HOST: str = "127.0.0.1"
DEFAULT_IPC_PORT: int = 45821
DEFAULT_ARIA2_PORT: int = 45822

IS_WINDOWS: bool = sys.platform == "win32"
IS_MACOS: bool = sys.platform == "darwin"
IS_LINUX: bool = sys.platform.startswith("linux")

EXE_SUFFIX: str = ".exe" if IS_WINDOWS else ""

ARIA2C_BIN: Path = BIN_DIR / f"aria2c{EXE_SUFFIX}"
FFMPEG_BIN: Path = BIN_DIR / f"ffmpeg{EXE_SUFFIX}"
FFPROBE_BIN: Path = BIN_DIR / f"ffprobe{EXE_SUFFIX}"
DENO_BIN: Path = BIN_DIR / f"deno{EXE_SUFFIX}"

if IS_WINDOWS:
    VENV_PYTHON: Path = VENV_DIR / "Scripts" / "python.exe"
    VENV_PYTHONW: Path = VENV_DIR / "Scripts" / "pythonw.exe"
else:
    VENV_PYTHON = VENV_DIR / "bin" / "python"
    VENV_PYTHONW = VENV_PYTHON

DEFAULT_DOWNLOAD_DIR: Path = Path.home() / "Downloads"

_RESERVED_WIN_NAMES = frozenset(
    {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_MULTISPACE_RE = re.compile(r"\s+")

_ENV_INITIALIZED = False
_LOGGING_INITIALIZED = False


def ensure_portable_dirs() -> None:
    """Create portable runtime directories under ./data (never modifies OS dirs)."""
    for d in (BIN_DIR, DATA_DIR, STAGING_DIR, THUMBS_DIR, LOGS_DIR):
        d.mkdir(parents=True, exist_ok=True)
    if not ARIA2_SESSION_PATH.exists():
        ARIA2_SESSION_PATH.touch()


def inject_process_path() -> None:
    """Prepend ./bin to os.environ['PATH'] IN-PROCESS ONLY.

    Never writes to the Windows registry, shell profiles, or global PATH.
    """
    global _ENV_INITIALIZED
    ensure_portable_dirs()
    bin_str = str(BIN_DIR.resolve())
    current_path = os.environ.get("PATH", "")
    parts = [p for p in current_path.split(os.pathsep) if p]
    norm_bin = os.path.normcase(os.path.normpath(bin_str))
    filtered = [p for p in parts if os.path.normcase(os.path.normpath(p)) != norm_bin]
    os.environ["PATH"] = os.pathsep.join([bin_str, *filtered])
    # Keep yt-dlp/python temp caches portable and force UTF-8 in-process on Windows
    os.environ.setdefault("TIDM_ROOT", str(ROOT_DIR))
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    _ENV_INITIALIZED = True


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    """Configure rotating file logs in ./data/logs/tidm.log without polluting stdout."""
    global _LOGGING_INITIALIZED
    ensure_portable_dirs()
    logger = logging.getLogger("tidm")
    if _LOGGING_INITIALIZED:
        return logger
    logger.setLevel(level)
    logger.propagate = False
    log_file = LOGS_DIR / "tidm.log"
    handler = logging.handlers.RotatingFileHandler(
        log_file,
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    _LOGGING_INITIALIZED = True
    return logger


def ensure_within(target: Path, base_dir: Path) -> Path:
    """Resolve `target` and verify it strictly lives inside `base_dir`.

    Prevents path traversal, symlink escape, and accidental deletion outside
    portable TIDM workspaces.
    """
    resolved_base = base_dir.resolve()
    resolved_target = target.resolve()
    try:
        resolved_target.relative_to(resolved_base)
    except ValueError as exc:
        raise ValueError(
            f"Safety block: path '{resolved_target}' escapes allowed directory '{resolved_base}'."
        ) from exc
    if resolved_target == resolved_base:
        raise ValueError(
            f"Safety block: refusing destructive operation on base directory '{resolved_base}'."
        )
    return resolved_target


def safe_job_id(job_id: str) -> str:
    """Validate job_id contains only safe path characters."""
    if not job_id or not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", job_id):
        raise ValueError(f"Invalid job_id: {job_id!r}")
    return job_id


def job_staging_dir(job_id: str) -> Path:
    """Return validated staging directory path for a specific job."""
    sid = safe_job_id(job_id)
    path = STAGING_DIR / sid
    ensure_within(path, STAGING_DIR)
    return path


def safe_rmtree(target: Path, allowed_parent: Path) -> bool:
    """Safely remove a directory strictly contained within `allowed_parent`."""
    try:
        resolved = ensure_within(target, allowed_parent)
    except ValueError:
        logging.getLogger("tidm.safety").warning(
            "Blocked unsafe rmtree target=%s parent=%s", target, allowed_parent
        )
        return False
    if not resolved.exists():
        return False
    if resolved.is_symlink():
        resolved.unlink(missing_ok=True)
        return True
    shutil.rmtree(resolved, ignore_errors=False)
    return True


def safe_unlink(target: Path, allowed_parent: Path) -> bool:
    """Safely delete a single file strictly contained within `allowed_parent`."""
    try:
        resolved = ensure_within(target, allowed_parent)
    except ValueError:
        logging.getLogger("tidm.safety").warning(
            "Blocked unsafe unlink target=%s parent=%s", target, allowed_parent
        )
        return False
    if resolved.exists() and (resolved.is_file() or resolved.is_symlink()):
        resolved.unlink()
        return True
    return False


def safe_filename(name: str, fallback: str = "download", max_len: int = 180) -> str:
    """Sanitize an untrusted filename for Windows/macOS/Linux safety."""
    if not name:
        return fallback
    # Strip any directory components from either slash style.
    base = name.replace("\\", "/").split("/")[-1]
    base = _INVALID_FILENAME_CHARS_RE.sub("_", base)
    base = _MULTISPACE_RE.sub(" ", base).strip()
    # Prevent hidden dotfiles or repeated traversal dots
    base = re.sub(r"\.{2,}", ".", base)
    while base.startswith("."):
        base = base[1:]
    base = base.rstrip(" .")
    if not base:
        return fallback

    p = Path(base)
    stem = p.stem.rstrip(" .")
    suffix = p.suffix[:24] if len(p.suffix) <= 24 else ""
    if not stem:
        stem = fallback
    if stem.upper() in _RESERVED_WIN_NAMES:
        stem = f"_{stem}"

    allowed_stem_len = max(16, max_len - len(suffix))
    if len(stem) > allowed_stem_len:
        stem = stem[:allowed_stem_len].rstrip(" .")
    result = f"{stem}{suffix}"
    return result or fallback


def _protected_system_roots() -> list[Path]:
    """Return critical OS directories that TIDM must never download into directly."""
    roots: list[Path] = []
    if IS_WINDOWS:
        for env_key in ("WINDIR", "SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            val = os.environ.get(env_key)
            if val:
                roots.append(Path(val).resolve())
    else:
        for p in ("/System", "/Library", "/bin", "/sbin", "/usr", "/etc", "/var", "/boot", "/dev", "/proc", "/sys"):
            pp = Path(p)
            if pp.exists():
                roots.append(pp.resolve())
    return roots


def validate_destination_dir(raw_path: str | Path) -> Path:
    """Validate and normalize a user-selected destination directory.

    Blocks system directories and the TIDM internal ./bin or ./app folders.
    Creates the folder only if it is inside a safe user-accessible location.
    """
    text = str(raw_path).strip().strip('"')
    if not text:
        path = DEFAULT_DOWNLOAD_DIR
    else:
        path = Path(text).expanduser()
    if not path.is_absolute():
        raise ValueError("Destination folder must be an absolute path.")
    resolved = path.resolve()

    # Block filesystem roots directly (e.g. C:\ or /)
    if resolved == resolved.parent:
        raise ValueError(f"Safety block: refusing to save directly into drive root '{resolved}'.")

    for protected in _protected_system_roots():
        if resolved == protected or protected in resolved.parents:
            raise ValueError(f"Safety block: refusing to write into OS system directory '{resolved}'.")

    for internal in (BIN_DIR.resolve(), APP_DIR.resolve(), VENV_DIR.resolve(), EXTENSION_DIR.resolve()):
        if resolved == internal or internal in resolved.parents:
            raise ValueError(f"Safety block: refusing to write downloads into TIDM internal directory '{resolved}'.")

    if resolved.exists() and not resolved.is_dir():
        raise ValueError(f"Destination path exists and is not a folder: '{resolved}'.")

    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def check_free_space(dest_dir: Path, required_bytes: Optional[int], safety_margin_mb: int = 128) -> tuple[bool, int]:
    """Return (has_enough_space, free_bytes) without failing on unknown sizes."""
    target = dest_dir if dest_dir.exists() else dest_dir.parent
    usage = shutil.disk_usage(target)
    free = int(usage.free)
    if not required_bytes or required_bytes <= 0:
        return True, free
    needed = int(required_bytes) + (safety_margin_mb * 1024 * 1024)
    return free >= needed, free


def unique_dest_path(dest_dir: Path, filename: str) -> Path:
    """Return a collision-free file path inside `dest_dir` so existing files are NEVER overwritten."""
    clean = safe_filename(filename)
    candidate = dest_dir / clean
    if not candidate.exists():
        return candidate
    p = Path(clean)
    stem = p.stem
    suffix = p.suffix
    for idx in range(1, 10000):
        candidate = dest_dir / f"{stem} ({idx}){suffix}"
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"Too many colliding files named '{clean}' in '{dest_dir}'.")


def binary_status() -> dict[str, bool]:
    """Report availability of all portable binaries strictly inside ./bin."""
    return {
        "aria2c": ARIA2C_BIN.is_file(),
        "ffmpeg": FFMPEG_BIN.is_file(),
        "ffprobe": FFPROBE_BIN.is_file(),
        "deno": DENO_BIN.is_file(),
    }


def format_bytes(num_bytes: float | int | None) -> str:
    """Format byte counts concisely for the UI."""
    if num_bytes is None or num_bytes < 0:
        return "—"
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{value:.1f} TB"


def format_speed(bytes_per_sec: float | int | None) -> str:
    if not bytes_per_sec or bytes_per_sec <= 0:
        return "0 B/s"
    return f"{format_bytes(bytes_per_sec)}/s"


def format_eta(seconds: float | int | None) -> str:
    if seconds is None or seconds < 0 or seconds > 86400 * 99:
        return "—"
    sec = int(seconds)
    if sec < 60:
        return f"{sec}s"
    mins, s = divmod(sec, 60)
    if mins < 60:
        return f"{mins}m {s:02d}s"
    hours, m = divmod(mins, 60)
    return f"{hours}h {m:02d}m"


def format_duration(seconds: float | int | None) -> str:
    if not seconds or seconds <= 0:
        return "—"
    sec = int(seconds)
    mins, s = divmod(sec, 60)
    hours, m = divmod(mins, 60)
    if hours > 0:
        return f"{hours}:{m:02d}:{s:02d}"
    return f"{mins}:{s:02d}"
