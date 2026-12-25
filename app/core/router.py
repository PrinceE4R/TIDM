"""Smart link classifier & asynchronous pre-download metadata inspector."""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import mimetypes
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import httpx
from PIL import Image

from app.core.bencode import BencodeError, parse_torrent_file
from app.core.env import DATA_DIR, DENO_BIN, FFMPEG_BIN, THUMBS_DIR, ensure_portable_dirs, safe_filename

YTDLP_CACHE_DIR: Path = DATA_DIR / "ytdlp_cache"


def is_youtube_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com") or host == "youtube-nocookie.com" or host.endswith(".youtube-nocookie.com")

logger = logging.getLogger("tidm.router")

BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

DIRECT_BINARY_EXTS = frozenset(
    {
        ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".zst",
        ".iso", ".img", ".dmg", ".pkg", ".msi", ".exe", ".appimage", ".deb", ".rpm", ".apk",
        ".pdf", ".epub", ".docx", ".xlsx", ".pptx", ".csv", ".bin", ".whl",
        ".mp4", ".mkv", ".webm", ".avi", ".mov", ".m4v", ".flv",
        ".mp3", ".m4a", ".flac", ".wav", ".ogg", ".opus", ".aac",
        ".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg", ".avif",
    }
)

DIRECT_MIME_PREFIXES = (
    "application/octet-stream",
    "application/zip",
    "application/x-zip",
    "application/x-rar",
    "application/x-7z",
    "application/x-tar",
    "application/gzip",
    "application/x-gzip",
    "application/x-iso9660",
    "application/x-msdownload",
    "application/x-msi",
    "application/pdf",
    "application/vnd.",
    "application/x-bzip",
    "application/x-xz",
    "application/x-apple-diskimage",
    "video/",
    "audio/",
    "image/",
)

MAX_THUMB_BYTES = 10 * 1024 * 1024  # 10 MB safety cap


@dataclass
class FormatOption:
    format_id: str
    label: str
    ext: str
    resolution: str = ""
    filesize: int = 0
    vcodec: str = ""
    acodec: str = ""
    height: int = 0
    fps: float = 0.0
    dynamic_range: str = ""


@dataclass
class TorrentFileEntry:
    index: int
    path: str
    size: int
    selected: bool = True


@dataclass
class InspectionResult:
    source: str
    kind: str  # 'direct' | 'torrent' | 'media'
    engine: str  # 'aria2' | 'ytdlp'
    title: str
    uploader: str = ""
    duration: Optional[float] = None
    total_bytes: int = 0
    thumbnail_path: Optional[str] = None
    referer: Optional[str] = None
    user_agent: str = BROWSER_USER_AGENT
    # Direct link specifics
    accept_ranges: bool = False
    content_type: str = ""
    suggested_filename: str = ""
    # Media specifics
    formats: list[FormatOption] = field(default_factory=list)
    has_subtitles: bool = False
    max_height: int = 0
    max_fps: float = 0.0
    has_hdr: bool = False
    # Torrent specifics
    is_magnet: bool = False
    torrent_files: list[TorrentFileEntry] = field(default_factory=list)
    seeders: int = 0
    leechers: int = 0
    metadata_pending: bool = False
    # Fallback note / warnings
    warning: Optional[str] = None
    fallback_direct_available: bool = False


def normalize_input(raw: str) -> str:
    """Trim whitespace and outer quotes safely."""
    text = (raw or "").strip()
    if len(text) >= 2 and ((text[0] == '"' and text[-1] == '"') or (text[0] == "'" and text[-1] == "'")):
        text = text[1:-1].strip()
    return text


def is_valid_source(raw: str) -> bool:
    """Check whether text looks like a safe HTTP/HTTPS URL, magnet URI, or local .torrent path."""
    text = normalize_input(raw)
    if not text or text.startswith("-"):
        return False
    lower = text.lower()
    if lower.startswith("magnet:?"):
        return "xt=urn:btih:" in lower or "xt=urn:btmh:" in lower
    if lower.startswith(("http://", "https://")):
        try:
            parsed = urllib.parse.urlparse(text)
            return bool(parsed.netloc and "." in parsed.netloc or parsed.hostname == "localhost" or parsed.hostname == "127.0.0.1")
        except ValueError:
            return False
    if lower.endswith(".torrent"):
        try:
            return Path(text).is_file()
        except OSError:
            return False
    return False


def _extract_filename_from_disposition(header_val: str) -> Optional[str]:
    if not header_val:
        return None
    # RFC 5987 filename*=UTF-8''...
    m = re.search(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')?([^;\r\n]+)", header_val)
    if m:
        raw = m.group(1).strip().strip('"')
        decoded = urllib.parse.unquote(raw)
        return safe_filename(decoded)
    m2 = re.search(r'filename\s*=\s*"?([^";\r\n]+)"?', header_val, re.IGNORECASE)
    if m2:
        return safe_filename(m2.group(1).strip())
    return None


def _filename_from_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    leaf = urllib.parse.unquote(parsed.path.rstrip("/").split("/")[-1])
    if leaf:
        return safe_filename(leaf)
    host = parsed.hostname or "download"
    return safe_filename(host)


def _domain_of(url: str) -> str:
    try:
        return urllib.parse.urlparse(url).hostname or url
    except ValueError:
        return url


def _is_direct_mime(content_type: str) -> bool:
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if not ctype or ctype in (
        "text/html",
        "application/xhtml+xml",
        "text/plain",
        "application/json",
        "application/vnd.apple.mpegurl",
        "application/x-mpegurl",
        "application/dash+xml",
    ):
        return False
    return any(ctype.startswith(prefix) for prefix in DIRECT_MIME_PREFIXES)


async def _probe_http(url: str, referer: Optional[str] = None, user_agent: str = BROWSER_USER_AGENT) -> dict[str, Any]:
    headers = {"User-Agent": user_agent}
    if referer:
        headers["Referer"] = referer
    timeout = httpx.Timeout(12.0, connect=8.0)
    async with httpx.AsyncClient(follow_redirects=True, timeout=timeout, headers=headers) as client:
        try:
            resp = await client.head(url)
            if resp.status_code in (403, 405, 501) or (resp.status_code >= 400 and resp.status_code != 404):
                raise httpx.HTTPStatusError("HEAD unsupported", request=resp.request, response=resp)
            return {
                "status": resp.status_code,
                "url": str(resp.url),
                "headers": dict(resp.headers),
            }
        except (httpx.HTTPStatusError, httpx.RequestError):
            # Lightweight 1-byte ranged GET fallback (never downloads the whole file)
            r_headers = dict(headers)
            r_headers["Range"] = "bytes=0-0"
            async with client.stream("GET", url, headers=r_headers) as resp:
                return {
                    "status": resp.status_code,
                    "url": str(resp.url),
                    "headers": dict(resp.headers),
                }


async def download_and_sanitize_thumbnail(thumb_url: Optional[str]) -> Optional[str]:
    """Download a thumbnail into ./data/thumbs/, verify with Pillow, and save safely as PNG."""
    if not thumb_url or not thumb_url.lower().startswith(("http://", "https://")):
        return None
    ensure_portable_dirs()
    digest = hashlib.sha256(thumb_url.encode("utf-8")).hexdigest()[:20]
    out_path = THUMBS_DIR / f"{digest}.png"
    if out_path.is_file() and out_path.stat().st_size > 0:
        return str(out_path)

    try:
        timeout = httpx.Timeout(10.0, connect=6.0)
        async with httpx.AsyncClient(follow_redirects=True, timeout=timeout, headers={"User-Agent": BROWSER_USER_AGENT}) as client:
            async with client.stream("GET", thumb_url) as resp:
                if resp.status_code >= 400:
                    return None
                buf = bytearray()
                async for chunk in resp.aiter_bytes():
                    buf.extend(chunk)
                    if len(buf) > MAX_THUMB_BYTES:
                        logger.warning("Thumbnail exceeded %d bytes; skipped.", MAX_THUMB_BYTES)
                        return None
        if not buf:
            return None

        def _convert(raw_bytes: bytes) -> None:
            with Image.open(io.BytesIO(raw_bytes)) as img:
                img.verify()
            with Image.open(io.BytesIO(raw_bytes)) as img:
                rgb = img.convert("RGB")
                rgb.thumbnail((640, 360))
                tmp = out_path.with_suffix(".png.tmp")
                rgb.save(tmp, format="PNG")
                tmp.replace(out_path)

        await asyncio.to_thread(_convert, bytes(buf))
        return str(out_path)
    except Exception as exc:
        logger.debug("Thumbnail fetch failed (%s): %s", thumb_url, exc)
        return None


def _build_ytdlp_inspect_opts(url: str = "", referer: Optional[str] = None, user_agent: str = BROWSER_USER_AGENT) -> dict[str, Any]:
    YTDLP_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 20,
        "retries": 3,
        "ignoreerrors": False,
        "extract_flat": False,
        "cachedir": str(YTDLP_CACHE_DIR),
    }
    if FFMPEG_BIN.parent.is_dir():
        opts["ffmpeg_location"] = str(FFMPEG_BIN.parent)
    if DENO_BIN.is_file():
        opts["js_runtimes"] = {"deno": {"path": str(DENO_BIN)}}
        opts["remote_components"] = ["ejs:github"]
    # Do NOT override User-Agent/Referer on YouTube — mismatched client headers trigger HTTP 403!
    if url and not is_youtube_url(url):
        opts["user_agent"] = user_agent
        if referer:
            opts["http_headers"] = {"Referer": referer, "User-Agent": user_agent}
    return opts


def _extract_media_sync(url: str, referer: Optional[str], user_agent: str) -> dict[str, Any]:
    import yt_dlp

    opts = _build_ytdlp_inspect_opts(url=url, referer=referer, user_agent=user_agent)
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
        if not info:
            raise RuntimeError("No media metadata returned.")
        # If playlist wrapper, inspect first item for modal preview
        if "entries" in info and info["entries"]:
            first = next((e for e in info["entries"] if e), None)
            if first:
                info = first
        return info


def _short_codec(codec: str) -> str:
    c = (codec or "").lower()
    if c.startswith("av01"):
        return "AV1"
    if c.startswith(("vp9", "vp09")):
        return "VP9"
    if c.startswith(("avc1", "h264")):
        return "H264"
    if c.startswith(("hev1", "hvc1", "hevc")):
        return "HEVC"
    if c.startswith("opus"):
        return "OPUS"
    if c.startswith("mp4a"):
        return "AAC"
    if c == "none" or not c:
        return ""
    return c.split(".")[0][:6].upper()


def _parse_formats(info: dict[str, Any]) -> list[FormatOption]:
    raw_formats = info.get("formats") or []
    options: list[FormatOption] = []
    seen: set[str] = set()
    for f in raw_formats:
        fid = str(f.get("format_id") or "").strip()
        if not fid or fid in seen:
            continue
        ext = str(f.get("ext") or "")
        if ext in ("mhtml", ""):
            continue
        vcodec = str(f.get("vcodec") or "none")
        acodec = str(f.get("acodec") or "none")
        if vcodec == "none" and acodec == "none":
            continue
        height = int(f.get("height") or 0)
        width = int(f.get("width") or 0)
        fps = float(f.get("fps") or 0.0)
        abr = f.get("abr")
        dr = str(f.get("dynamic_range") or "").upper()
        hdr_tag = " HDR" if dr and dr != "SDR" else ""

        if vcodec != "none" and height:
            fps_txt = f" {int(round(fps))}fps" if fps >= 24 else ""
            res = f"{height}p{fps_txt}{hdr_tag}"
            codec_lbl = _short_codec(vcodec)
        elif vcodec == "none":
            res = f"{int(round(abr))}kbps" if abr else "audio"
            codec_lbl = _short_codec(acodec)
        else:
            res = str(f.get("resolution") or "unknown")
            codec_lbl = _short_codec(vcodec)

        size = int(f.get("filesize") or f.get("filesize_approx") or 0)
        kind = "V+A" if (vcodec != "none" and acodec != "none") else ("VID" if vcodec != "none" else "AUD")
        label = f"{fid:<6} {ext.upper():<5} {res:<15} {codec_lbl:<5} {kind}"
        seen.add(fid)
        options.append(
            FormatOption(
                format_id=fid,
                label=label,
                ext=ext,
                resolution=res,
                filesize=size,
                vcodec=vcodec,
                acodec=acodec,
                height=height,
                fps=fps,
                dynamic_range=dr if dr != "SDR" else "",
            )
        )

    def _sort_key(opt: FormatOption) -> tuple[int, int, float, int]:
        is_video = 1 if opt.vcodec != "none" else 0
        return (is_video, opt.height, opt.fps, opt.filesize)

    options.sort(key=_sort_key, reverse=True)
    return options[:120]


def _pick_thumbnail_url(info: dict[str, Any]) -> Optional[str]:
    if info.get("thumbnail"):
        return str(info["thumbnail"])
    thumbs = info.get("thumbnails") or []
    for t in reversed(thumbs):
        u = t.get("url")
        if u:
            return str(u)
    return None


_MIME_EXT_MAP: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/pjpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
    "image/bmp": ".bmp",
    "image/tiff": ".tiff",
    "image/svg+xml": ".svg",
    "image/x-icon": ".ico",
    "image/vnd.microsoft.icon": ".ico",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/x-matroska": ".mkv",
    "video/quicktime": ".mov",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/flac": ".flac",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/wav": ".wav",
    "application/pdf": ".pdf",
    "application/zip": ".zip",
    "application/x-zip-compressed": ".zip",
    "application/x-7z-compressed": ".7z",
    "application/x-rar-compressed": ".rar",
    "application/gzip": ".gz",
}

_KNOWN_MEDIA_QUERY_EXTS = {
    "jpg": ".jpg",
    "jpeg": ".jpg",
    "png": ".png",
    "webp": ".webp",
    "gif": ".gif",
    "avif": ".avif",
    "bmp": ".bmp",
    "mp4": ".mp4",
    "webm": ".webm",
    "mp3": ".mp3",
    "m4a": ".m4a",
}


def _ext_from_url_query(url: str) -> str:
    try:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        for key in ("format", "ext", "fm", "type"):
            vals = qs.get(key)
            if vals:
                cand = vals[0].strip().lower().lstrip(".")
                if cand in _KNOWN_MEDIA_QUERY_EXTS:
                    return _KNOWN_MEDIA_QUERY_EXTS[cand]
    except ValueError:
        pass
    return ""


def _ensure_extension_from_mime(filename: str, content_type: str, url: str) -> str:
    """Append the real file extension when CDN/image URLs omit one (e.g. pbs.twimg.com, unsplash)."""
    clean = safe_filename(filename)
    existing_suffix = Path(clean).suffix.lower()
    if existing_suffix and existing_suffix in DIRECT_BINARY_EXTS:
        return clean

    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    ext = _MIME_EXT_MAP.get(ctype, "")
    if not ext:
        ext = _ext_from_url_query(url)
    if not ext and ctype and ctype not in ("text/html", "application/octet-stream", "binary/octet-stream"):
        guessed = mimetypes.guess_extension(ctype) or ""
        if guessed == ".jpe":
            guessed = ".jpg"
        if guessed and guessed != ".bin":
            ext = guessed

    if not ext:
        return clean
    if existing_suffix and existing_suffix == ext:
        return clean
    # Preserve dot-segments inside non-extension titles (e.g. "photo.v2") when appending real ext
    return safe_filename(f"{clean}{ext}")


def _build_direct_result(url: str, probe: dict[str, Any], referer: Optional[str], user_agent: str) -> InspectionResult:
    headers = {k.lower(): v for k, v in probe.get("headers", {}).items()}
    final_url = probe.get("url", url)
    disp = headers.get("content-disposition", "")
    ctype = headers.get("content-type", "")
    raw_filename = _extract_filename_from_disposition(disp) or _filename_from_url(final_url)
    filename = _ensure_extension_from_mime(raw_filename, ctype, final_url)

    # Parse total bytes from Content-Range (on 206 ranged GET) or Content-Length
    total_bytes = 0
    content_range = headers.get("content-range", "")
    if "/" in content_range:
        tail = content_range.rsplit("/", 1)[-1].strip()
        if tail.isdigit():
            total_bytes = int(tail)
    elif headers.get("content-length", "").isdigit():
        total_bytes = int(headers["content-length"])

    accept_ranges = (
        headers.get("accept-ranges", "").lower() == "bytes"
        or probe.get("status") == 206
    )

    if not ctype:
        guessed, _ = mimetypes.guess_type(filename)
        ctype = guessed or "application/octet-stream"

    return InspectionResult(
        source=url,
        kind="direct",
        engine="aria2",
        title=filename,
        uploader=_domain_of(final_url),
        total_bytes=total_bytes,
        referer=referer,
        user_agent=user_agent,
        accept_ranges=accept_ranges,
        content_type=ctype.split(";", 1)[0].strip(),
        suggested_filename=filename,
    )


def _unwrap_google_imgres(source: str, referer: Optional[str]) -> tuple[str, Optional[str]]:
    """Unwrap Google Images /imgres?...&imgurl=<real_image> URLs into the real image URL."""
    try:
        parsed = urllib.parse.urlparse(source)
        host = (parsed.hostname or "").lower()
        if re.match(r"^(?:www\.)?google\.[a-z.]+$", host) and parsed.path == "/imgres":
            qs = urllib.parse.parse_qs(parsed.query)
            img_vals = qs.get("imgurl") or []
            if img_vals and img_vals[0].lower().startswith(("http://", "https://")):
                ref_vals = qs.get("imgrefurl") or []
                new_ref = ref_vals[0] if (ref_vals and ref_vals[0].lower().startswith(("http://", "https://"))) else referer
                return img_vals[0], new_ref
    except ValueError:
        pass
    return source, referer


async def inspect_source(
    raw_source: str,
    referer: Optional[str] = None,
    user_agent: str = BROWSER_USER_AGENT,
    force_direct: bool = False,
) -> InspectionResult:
    """Classify and inspect a URL, magnet link, or local .torrent file safely off the UI thread."""
    source = normalize_input(raw_source)
    if not is_valid_source(source):
        raise ValueError("Enter a valid http(s):// URL, magnet:? link, or existing .torrent file path.")

    source, referer = _unwrap_google_imgres(source, referer)
    lower = source.lower()

    # 1. Magnet link -> aria2
    if lower.startswith("magnet:?"):
        dn_match = urllib.parse.parse_qs(urllib.parse.urlparse(source).query).get("dn")
        display_name = safe_filename(dn_match[0]) if dn_match else "Magnet Torrent"
        return InspectionResult(
            source=source,
            kind="torrent",
            engine="aria2",
            title=display_name,
            uploader="BitTorrent / DHT",
            referer=referer,
            user_agent=user_agent,
            is_magnet=True,
            metadata_pending=True,
        )

    # 2. Local .torrent file -> parse immediately with safe pure-Python bencode parser
    if lower.endswith(".torrent"):
        tpath = Path(source)
        parsed = await asyncio.to_thread(parse_torrent_file, tpath)
        files = [
            TorrentFileEntry(index=f["index"], path=f["path"], size=f["size"], selected=True)
            for f in parsed["files"]
        ]
        return InspectionResult(
            source=str(tpath.resolve()),
            kind="torrent",
            engine="aria2",
            title=parsed["name"],
            uploader=f"Torrent ({len(files)} file{'s' if len(files) != 1 else ''})",
            total_bytes=parsed["total_bytes"],
            referer=referer,
            user_agent=user_agent,
            is_magnet=False,
            torrent_files=files,
            metadata_pending=False,
        )

    # 3. Forced direct download bypasses yt-dlp
    if force_direct:
        try:
            probe = await _probe_http(source, referer=referer, user_agent=user_agent)
            return _build_direct_result(source, probe, referer, user_agent)
        except Exception as exc:
            fallback_name = _ensure_extension_from_mime(_filename_from_url(source), "", source)
            return InspectionResult(
                source=source,
                kind="direct",
                engine="aria2",
                title=fallback_name,
                uploader=_domain_of(source),
                referer=referer,
                user_agent=user_agent,
                suggested_filename=fallback_name,
                warning=f"Header probe failed ({exc}); aria2c will still attempt download.",
            )

    # 4. Lightweight HEAD/ranged-GET check to spot direct binary/archive/attachment links
    probe: Optional[dict[str, Any]] = None
    try:
        probe = await _probe_http(source, referer=referer, user_agent=user_agent)
    except Exception as exc:
        logger.debug("HTTP probe failed for %s: %s", source, exc)

    if probe:
        headers = {k.lower(): v for k, v in probe.get("headers", {}).items()}
        disp = headers.get("content-disposition", "").lower()
        ctype = headers.get("content-type", "")
        final_url = probe.get("url", source)
        parsed_path = urllib.parse.urlparse(final_url).path.lower()
        ext = Path(parsed_path).suffix.lower()

        if "attachment" in disp or _is_direct_mime(ctype) or (ext in DIRECT_BINARY_EXTS and "text/html" not in ctype.lower()):
            return _build_direct_result(source, probe, referer, user_agent)

    # 5. Web media page -> inspect with yt-dlp asynchronously
    try:
        info = await asyncio.wait_for(
            asyncio.to_thread(_extract_media_sync, source, referer, user_agent),
            timeout=45.0,
        )
        thumb_url = _pick_thumbnail_url(info)
        thumb_path = await download_and_sanitize_thumbnail(thumb_url)
        formats = _parse_formats(info)
        total_est = int(info.get("filesize") or info.get("filesize_approx") or 0)
        if not total_est and formats:
            # Estimate best combined size loosely from top video + top audio
            v = next((f.filesize for f in formats if f.vcodec != "none" and f.filesize > 0), 0)
            a = next((f.filesize for f in formats if f.vcodec == "none" and f.filesize > 0), 0)
            total_est = v + a
        has_subs = bool(info.get("subtitles") or info.get("automatic_captions"))
        max_height = max((f.height for f in formats if f.vcodec != "none"), default=0)
        max_fps = max((f.fps for f in formats if f.vcodec != "none"), default=0.0)
        has_hdr = any(bool(f.dynamic_range) for f in formats if f.vcodec != "none")
        return InspectionResult(
            source=source,
            kind="media",
            engine="ytdlp",
            title=str(info.get("title") or _filename_from_url(source)),
            uploader=str(info.get("uploader") or info.get("channel") or _domain_of(source)),
            duration=float(info["duration"]) if info.get("duration") else None,
            total_bytes=total_est,
            thumbnail_path=thumb_path,
            referer=referer,
            user_agent=user_agent,
            formats=formats,
            has_subtitles=has_subs,
            max_height=max_height,
            max_fps=max_fps,
            has_hdr=has_hdr,
        )
    except Exception as exc:
        logger.info("yt-dlp inspection did not match %s: %s", source, exc)
        # Fallback: offer direct aria2c download instead of dead-ending
        short_err = str(exc).splitlines()[0][:140]
        if probe:
            res = _build_direct_result(source, probe, referer, user_agent)
            res.warning = f"No media extractor matched ({short_err}). Falling back to DIRECT aria2c."
            res.fallback_direct_available = True
            return res
        fallback_name = _ensure_extension_from_mime(_filename_from_url(source), "", source)
        return InspectionResult(
            source=source,
            kind="direct",
            engine="aria2",
            title=fallback_name,
            uploader=_domain_of(source),
            referer=referer,
            user_agent=user_agent,
            suggested_filename=fallback_name,
            warning=f"No media extractor matched ({short_err}). You can try DIRECT aria2c download.",
            fallback_direct_available=True,
        )
