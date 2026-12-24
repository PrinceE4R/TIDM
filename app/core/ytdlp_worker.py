"""Isolated subprocess worker for yt-dlp downloads.

Runs in its own Python process so:
- The Textual UI event loop never stalls during extraction or ffmpeg muxing.
- Pausing/cancelling can cleanly terminate the worker tree without leaving orphans
  while preserving `.part` / `.part-Frag*` files inside ./data/staging/<job_id>/.
- A yt-dlp or ffmpeg error cannot crash the main application.

Protocol:
- Reads one JSON payload from stdin.
- Writes newline-delimited JSON events to stdout.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any

# Ensure process-scoped ./bin PATH and UTF-8 stdio before importing yt_dlp
from app.core.env import BIN_DIR, DATA_DIR, DENO_BIN, inject_process_path
from app.core.router import is_youtube_url

inject_process_path()

# Prevent Windows cp1252 'charmap' crashes on Unicode filenames (e.g. fullwidth '｜' \uff5c)
for _stream in (sys.stdout, sys.stdin, sys.stderr):
    try:
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_CANCEL_EVENT = threading.Event()
_LAST_EMIT = 0.0
_LAST_FILENAME: str = ""
_TOTAL_EST: int = 0
_DOWNLOADED_EST: int = 0


class DownloadPausedSignal(Exception):
    """Raised inside yt-dlp hooks to halt gracefully while keeping .part files."""


def _emit(event: dict[str, Any]) -> None:
    try:
        # ensure_ascii=True guarantees JSONL never fails under any legacy Windows codepage
        sys.stdout.write(json.dumps(event, ensure_ascii=True) + "\n")
        sys.stdout.flush()
    except OSError:
        _CANCEL_EVENT.set()


def _on_signal(_signum: int, _frame: Any) -> None:
    _CANCEL_EVENT.set()


def _progress_hook(d: dict[str, Any]) -> None:
    global _LAST_EMIT, _LAST_FILENAME, _TOTAL_EST, _DOWNLOADED_EST
    if _CANCEL_EVENT.is_set():
        raise DownloadPausedSignal("Paused by user")

    status = d.get("status")
    filename = d.get("filename") or ""
    if filename:
        _LAST_FILENAME = filename

    if status == "downloading":
        downloaded = int(d.get("downloaded_bytes") or 0)
        total = int(d.get("total_bytes") or d.get("total_bytes_estimate") or 0)
        speed = float(d.get("speed") or 0.0)
        eta = d.get("eta")
        _DOWNLOADED_EST = max(_DOWNLOADED_EST, downloaded)
        _TOTAL_EST = max(_TOTAL_EST, total)
        now = time.monotonic()
        if now - _LAST_EMIT >= 0.25:
            _LAST_EMIT = now
            _emit(
                {
                    "type": "progress",
                    "downloaded": downloaded,
                    "total": total,
                    "speed": speed,
                    "eta": float(eta) if eta is not None else None,
                    "filename": filename,
                }
            )
    elif status == "finished":
        total = int(d.get("total_bytes") or d.get("downloaded_bytes") or 0)
        _emit(
            {
                "type": "stream_finished",
                "filename": filename,
                "downloaded": total,
                "total": total,
            }
        )


def _postprocessor_hook(d: dict[str, Any]) -> None:
    global _LAST_FILENAME
    if _CANCEL_EVENT.is_set():
        raise DownloadPausedSignal("Paused by user")
    status = d.get("status")
    info = d.get("info_dict") or {}
    filepath = info.get("filepath") or info.get("_filename") or ""
    if filepath:
        _LAST_FILENAME = filepath
    if status == "started":
        pp_name = d.get("postprocessor") or "ffmpeg"
        _emit({"type": "postprocess", "name": pp_name, "filename": _LAST_FILENAME})
    elif status == "finished":
        _emit({"type": "postprocess_done", "filename": _LAST_FILENAME})


def _resolve_format_spec(
    preset_or_id: str | None,
    container: str | None = None,
) -> tuple[str, bool, str | None, str | None, str]:
    """Return (yt_dlp_format_selector, is_audio_only, merge_output_format, audio_codec, audio_quality)."""
    raw = (preset_or_id or "BEST").strip()
    upper = raw.upper()
    pref_ext = (container or "mp4").strip().lower()
    if pref_ext not in ("mp4", "mkv", "webm"):
        pref_ext = "mp4"

    def _video_selector(max_h: int | None, high_fps: bool = False) -> str:
        h = f"[height<={max_h}]" if max_h else ""
        fps = "[fps>=50]" if high_fps else ""
        if pref_ext == "mp4":
            chain = [
                f"bestvideo{h}{fps}[ext=mp4]+bestaudio[ext=m4a]",
                f"bestvideo{h}{fps}+bestaudio",
                f"bestvideo{h}[ext=mp4]+bestaudio[ext=m4a]",
                f"bestvideo{h}+bestaudio",
                f"best{h}",
                "best",
            ]
        elif pref_ext == "webm":
            chain = [
                f"bestvideo{h}{fps}[ext=webm]+bestaudio[ext=webm]",
                f"bestvideo{h}{fps}+bestaudio",
                f"bestvideo{h}+bestaudio",
                f"best{h}",
                "best",
            ]
        else:  # mkv keeps VP9/AV1/HDR lossless
            chain = [
                f"bestvideo{h}{fps}+bestaudio",
                f"bestvideo{h}+bestaudio",
                f"best{h}",
                "best",
            ]
        # Deduplicate while preserving preference order
        deduped = list(dict.fromkeys(chain))
        return "/".join(deduped)

    # Video resolution & FPS presets
    if upper in ("BEST_MP4", "BEST"):
        return (_video_selector(None, False), False, pref_ext, None, "192")
    if upper == "4K_60":
        return (_video_selector(2160, True), False, pref_ext, None, "192")
    if upper == "4K":
        return (_video_selector(2160, False), False, pref_ext, None, "192")
    if upper == "1440P_60":
        return (_video_selector(1440, True), False, pref_ext, None, "192")
    if upper == "1440P":
        return (_video_selector(1440, False), False, pref_ext, None, "192")
    if upper == "1080P_60":
        return (_video_selector(1080, True), False, pref_ext, None, "192")
    if upper == "1080P":
        return (_video_selector(1080, False), False, pref_ext, None, "192")
    if upper == "720P_60":
        return (_video_selector(720, True), False, pref_ext, None, "192")
    if upper == "720P":
        return (_video_selector(720, False), False, pref_ext, None, "192")
    if upper == "480P":
        return (_video_selector(480, False), False, pref_ext, None, "192")
    if upper == "360P":
        return (_video_selector(360, False), False, pref_ext, None, "192")

    # Audio presets
    if upper in ("AUDIO_MP3", "MP3_320"):
        return ("bestaudio/best", True, None, "mp3", "320")
    if upper == "MP3_192":
        return ("bestaudio/best", True, None, "mp3", "192")
    if upper == "M4A":
        return ("bestaudio[ext=m4a]/bestaudio/best", True, None, "m4a", "0")
    if upper == "FLAC":
        return ("bestaudio/best", True, None, "flac", "0")
    if upper == "OPUS":
        return ("bestaudio[ext=webm]/bestaudio/best", True, None, "opus", "0")
    if upper == "WAV":
        return ("bestaudio/best", True, None, "wav", "0")

    # Exact format id (auto-merge bestaudio if user picks a video-only stream)
    if "+" in raw:
        return (raw, False, pref_ext if pref_ext != "mp4" else "mkv", None, "192")
    return (f"{raw}+bestaudio/{raw}/best", False, None, None, "192")


def _stdin_watcher() -> None:
    """Optional graceful cancel line 'STOP' sent over stdin by parent."""
    try:
        for line in sys.stdin:
            if line.strip().upper() == "STOP":
                _CANCEL_EVENT.set()
                break
    except OSError:
        pass


def main() -> int:
    signal.signal(signal.SIGINT, _on_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _on_signal)

    raw_cfg = sys.stdin.readline()
    if not raw_cfg:
        _emit({"type": "error", "message": "Missing worker configuration."})
        return 2

    try:
        cfg = json.loads(raw_cfg)
    except json.JSONDecodeError as exc:
        _emit({"type": "error", "message": f"Invalid worker config JSON: {exc}"})
        return 2

    watcher = threading.Thread(target=_stdin_watcher, daemon=True)
    watcher.start()

    url = str(cfg["url"])
    staging_dir = Path(cfg["staging_dir"])
    staging_dir.mkdir(parents=True, exist_ok=True)
    format_spec, is_audio_only, merge_ext, audio_codec, audio_quality = _resolve_format_spec(
        cfg.get("format_id"),
        cfg.get("container"),
    )
    embed_subs = bool(cfg.get("embed_subs", False))
    embed_thumb = bool(cfg.get("embed_thumb", False))
    embed_metadata = bool(cfg.get("embed_metadata", False))
    referer = cfg.get("referer")
    user_agent = cfg.get("user_agent")
    cookies_path = cfg.get("cookies_path")

    postprocessors: list[dict[str, Any]] = []
    if is_audio_only and audio_codec:
        postprocessors.append(
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": audio_codec,
                "preferredquality": audio_quality,
            }
        )
    if embed_metadata:
        postprocessors.append({"key": "FFmpegMetadata", "add_chapters": True, "add_metadata": True})
    if embed_thumb and audio_codec not in ("wav", "opus"):
        postprocessors.append({"key": "EmbedThumbnail"})
    if embed_subs and not is_audio_only:
        postprocessors.append({"key": "FFmpegEmbedSubtitle"})

    class _SilentLogger:
        def debug(self, _msg: str) -> None:
            pass

        def info(self, _msg: str) -> None:
            pass

        def warning(self, msg: str) -> None:
            if "416" in msg or "range" in msg.lower():
                _emit({"type": "warning", "message": msg[:200]})

        def error(self, msg: str) -> None:
            _emit({"type": "ytdlp_error", "message": msg[:240]})

    cache_dir = DATA_DIR / "ytdlp_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    ydl_opts: dict[str, Any] = {
        "format": format_spec,
        "outtmpl": str(staging_dir / "%(title).120B [%(id)s].%(ext)s"),
        "continuedl": True,
        "keepvideo": False,
        "retries": 10,
        "fragment_retries": 10,
        "file_access_retries": 5,
        "concurrent_fragment_downloads": 4,
        "noplaylist": True,
        "windowsfilenames": True,
        "trim_file_name": 160,
        "overwrites": False,
        "quiet": True,
        "no_warnings": False,
        "cachedir": str(cache_dir),
        "ffmpeg_location": str(BIN_DIR.resolve()),
        "progress_hooks": [_progress_hook],
        "postprocessor_hooks": [_postprocessor_hook],
        "postprocessors": postprocessors,
        "logger": _SilentLogger(),
        "writethumbnail": embed_thumb,
        "writesubtitles": embed_subs and not is_audio_only,
        "writeautomaticsub": embed_subs and not is_audio_only,
        "subtitleslangs": ["en.*"] if embed_subs else [],
    }
    if merge_ext and not is_audio_only:
        ydl_opts["merge_output_format"] = merge_ext
    if DENO_BIN.is_file():
        ydl_opts["js_runtimes"] = {"deno": {"path": str(DENO_BIN)}}
        ydl_opts["remote_components"] = ["ejs:github"]
    # Never override User-Agent/Referer on YouTube — mismatched headers cause HTTP 403!
    if not is_youtube_url(url):
        headers: dict[str, str] = {}
        if user_agent:
            headers["User-Agent"] = str(user_agent)
        if referer:
            headers["Referer"] = str(referer)
        if headers:
            ydl_opts["http_headers"] = headers
    if cookies_path and Path(cookies_path).is_file():
        ydl_opts["cookiefile"] = str(cookies_path)

    import yt_dlp

    _emit({"type": "started", "staging_dir": str(staging_dir)})
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            final_file = _LAST_FILENAME
            if info:
                requested = info.get("requested_downloads") or []
                if requested and requested[0].get("filepath"):
                    final_file = str(requested[0]["filepath"])
                elif info.get("_filename"):
                    final_file = str(info["_filename"])
                if not final_file:
                    final_file = ydl.prepare_filename(info)
            _emit(
                {
                    "type": "completed",
                    "filename": final_file,
                    "downloaded": _DOWNLOADED_EST,
                    "total": _TOTAL_EST,
                }
            )
            return 0
    except DownloadPausedSignal:
        _emit(
            {
                "type": "paused",
                "downloaded": _DOWNLOADED_EST,
                "total": _TOTAL_EST,
            }
        )
        return 3
    except KeyboardInterrupt:
        _emit(
            {
                "type": "paused",
                "downloaded": _DOWNLOADED_EST,
                "total": _TOTAL_EST,
            }
        )
        return 3
    except Exception as exc:
        if _CANCEL_EVENT.is_set():
            _emit({"type": "paused", "downloaded": _DOWNLOADED_EST, "total": _TOTAL_EST})
            return 3
        msg = str(exc).strip().splitlines()
        short = msg[-1][:240] if msg else exc.__class__.__name__
        _emit({"type": "error", "message": short})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
