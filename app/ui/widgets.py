"""Reusable Textual widgets for TIDM."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import Button, Input, Static

from app.core.db import (
    STATUS_DOWNLOADING,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_INTERRUPTED,
    STATUS_PAUSED,
    STATUS_QUEUED,
    STATUS_SEEDING,
    STATUS_VERIFYING,
    DownloadJob,
    JobTelemetry,
)
from app.core.env import format_bytes, format_eta, format_speed
from app.core.themes import PALETTES, TIDMPalette
from app.ui.icons import category_label, fallback_glyph, get_category_icon_png

# Load textual-image defensively for razor-sharp Nerd Font PNG icons inside Download cards
_ICON_IMAGE_CLS = None
try:
    from textual_image.widget import Image as _TextualAutoImage  # type: ignore

    _ICON_IMAGE_CLS = _TextualAutoImage
except Exception:
    _ICON_IMAGE_CLS = None


class WindowsInput(Input):
    """Input widget with Windows-standard shortcuts: Ctrl+A select all, Ctrl+Backspace delete word left."""

    BINDINGS = [
        Binding("ctrl+a", "select_all", "Select all", show=False, priority=True),
        Binding("ctrl+shift+a", "select_all", "Select all", show=False),
        Binding("ctrl+backspace", "delete_left_word", "Delete word left", show=False, priority=True),
        Binding("ctrl+delete", "delete_right_word", "Delete word right", show=False, priority=True),
    ]

    async def _on_key(self, event) -> None:  # type: ignore[override]
        if event.key == "ctrl+a":
            event.prevent_default()
            event.stop()
            self.select_all()
            return
        await super()._on_key(event)


def status_color(status: str, palette: TIDMPalette | None = None) -> str:
    pal = palette or PALETTES["paper"]
    if status in (STATUS_DOWNLOADING, STATUS_DONE, STATUS_VERIFYING, STATUS_SEEDING):
        return pal.ok
    if status in (STATUS_PAUSED, STATUS_INTERRUPTED, STATUS_QUEUED):
        return pal.warn
    if status == STATUS_FAILED:
        return pal.err
    return pal.fg


def status_css_class(status: str) -> str:
    if status == STATUS_SEEDING:
        return "status-seeding"
    if status in (STATUS_DOWNLOADING, STATUS_DONE, STATUS_VERIFYING):
        return "status-active"
    if status in (STATUS_PAUSED, STATUS_INTERRUPTED, STATUS_QUEUED):
        return "status-paused"
    if status == STATUS_FAILED:
        return "status-failed"
    return ""


def card_state_class(status: str) -> str:
    if status == STATUS_SEEDING:
        return "card-seeding"
    if status in (STATUS_DOWNLOADING, STATUS_DONE, STATUS_VERIFYING):
        return "card-active"
    if status in (STATUS_PAUSED, STATUS_INTERRUPTED, STATUS_QUEUED):
        return "card-paused"
    if status == STATUS_FAILED:
        return "card-failed"
    return ""


_AUDIO_EXTS = frozenset({".mp3", ".m4a", ".flac", ".wav", ".ogg", ".opus", ".aac", ".wma"})
_VIDEO_EXTS = frozenset({".mp4", ".mkv", ".webm", ".mov", ".avi", ".flv", ".m4v", ".wmv", ".ts"})
_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".bmp", ".svg", ".ico", ".tiff", ".tif", ".jfif"})
_ZIP_EXTS = frozenset({".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".zst", ".iso", ".dmg", ".tgz"})
_DOC_EXTS = frozenset({".pdf", ".epub", ".doc", ".docx", ".txt", ".md", ".csv", ".xlsx", ".xls", ".pptx", ".ppt", ".rtf"})
_APP_EXTS = frozenset({".exe", ".msi", ".apk", ".deb", ".rpm", ".appimage", ".whl", ".pkg", ".bat", ".sh"})
_AUDIO_PRESETS = frozenset({"AUDIO_MP3", "MP3_320", "MP3_192", "M4A", "FLAC", "OPUS", "WAV"})


def detect_job_category(job: DownloadJob) -> str:
    """Classify a DownloadJob into: video | audio | image | zip | doc | app | torrent | unknown."""
    low_url = (job.url or "").lower()
    if low_url.startswith("magnet:?") or low_url.endswith(".torrent"):
        return "torrent"

    # Prefer actual published filename extension, then title, then URL path
    candidates = [
        job.final_path or "",
        job.staging_path or "",
        job.title or "",
        low_url.split("?", 1)[0].split("#", 1)[0],
    ]
    for raw in candidates:
        if not raw:
            continue
        ext = Path(raw).suffix.lower()
        if ext in _AUDIO_EXTS:
            return "audio"
        if ext in _VIDEO_EXTS:
            return "video"
        if ext in _IMAGE_EXTS:
            return "image"
        if ext in _ZIP_EXTS:
            return "zip"
        if ext in _DOC_EXTS:
            return "doc"
        if ext in _APP_EXTS:
            return "app"

    fmt = (job.format_id or "").upper()
    if fmt in _AUDIO_PRESETS:
        return "audio"
    if job.engine == "ytdlp":
        return "video"
    if "format=jpg" in low_url or "format=jpeg" in low_url or "format=png" in low_url or "format=webp" in low_url:
        return "image"
    return "unknown"


def render_category_icon_fallback(category: str) -> str:
    return f"{fallback_glyph(category)}\n{category_label(category)}"


def engine_label(engine: str, url: str = "") -> str:
    if engine == "ytdlp":
        return "MEDIA"
    low = (url or "").lower()
    if low.startswith("magnet:?") or low.endswith(".torrent"):
        return "TORRENT"
    return "DIRECT"


_SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
_SPINNING_PHASES = frozenset({"FETCHING METADATA", "FINDING PEERS", "HANDSHAKING", "CHECKING PIECES", "CONNECTING", "QUEUED"})


def is_torrent_job(job: DownloadJob) -> bool:
    low = (job.url or "").strip().lower()
    return job.engine == "aria2" and (low.startswith("magnet:?") or low.endswith(".torrent"))


def render_indeterminate_bar(tick: int, fill_color: str, track_color: str, width: int = 60) -> Text:
    """Animated bouncing pulse bar so connecting/metadata/checking never looks frozen at 0%."""
    w = max(8, width)
    seg = min(12, max(4, w // 7))
    span = max(1, w - seg)
    cycle = span * 2
    pos = tick % cycle
    start = pos if pos <= span else cycle - pos
    end = start + seg
    txt = Text()
    if start > 0:
        txt.append("░" * start, style=track_color)
    txt.append("█" * seg, style=fill_color)
    if end < w:
        txt.append("░" * (w - end), style=track_color)
    return txt


def render_progress_bar(pct: float, fill_color: str, track_color: str, width: int = 60) -> Text:
    """Render a sleek flat horizontal progress bar using theme-matched contrast colors."""
    clamped = max(0.0, min(100.0, pct))
    filled = int(round((clamped / 100.0) * width))
    empty = max(0, width - filled)
    txt = Text()
    if filled > 0:
        txt.append("█" * filled, style=fill_color)
    if empty > 0:
        txt.append("░" * empty, style=track_color)
    return txt


class JobCard(Vertical):
    """Flat editorial download card with sharp rectangular brutalist buttons."""

    class Action(Message):
        """Fired when any button inside a JobCard is clicked."""

        def __init__(self, job_id: str, action: str) -> None:
            super().__init__()
            self.job_id = job_id
            self.action = action

    def __init__(
        self,
        job: DownloadJob,
        palette: TIDMPalette | None = None,
        telemetry: JobTelemetry | None = None,
    ) -> None:
        super().__init__(id=f"job-{job.id}")
        self.job = job
        self._palette = palette or PALETTES["paper"]
        self._telemetry: JobTelemetry | None = telemetry
        self._spinner_idx = 0
        self._last_pal_id = self._palette.id
        self._last_cat = detect_job_category(job)
        self._last_bar_w = 0
        self._last_render_sig = self._compute_render_sig(job, telemetry, 0)
        self._last_actions_sig = self._actions_signature(job.status)
        self._check_note: tuple[str, bool] | None = None  # (text, exists)
        cls = card_state_class(job.status)
        if cls:
            self.add_class(cls)

    def _is_spinning_state(self, job: DownloadJob, telem: JobTelemetry | None) -> bool:
        if job.status == STATUS_SEEDING and telem and telem.phase in _SPINNING_PHASES:
            return True
        if job.status != STATUS_DOWNLOADING:
            return False
        if telem and telem.phase in _SPINNING_PHASES:
            return True
        if is_torrent_job(job) and job.speed_bps <= 0 and job.bytes_downloaded == 0:
            return True
        return False

    def is_spinning(self) -> bool:
        return self._is_spinning_state(self.job, self._telemetry)

    def _compute_render_sig(self, job: DownloadJob, telem: JobTelemetry | None, spinner_idx: int) -> tuple:
        allow_seed = bool(job.options.get("allow_seeding", False)) if is_torrent_job(job) else False
        spin_key = spinner_idx if self._is_spinning_state(job, telem) else -1
        t_sig = (
            (
                telem.phase,
                telem.seeders,
                telem.leechers,
                telem.connections,
                round(telem.upload_speed_bps, -3),
                telem.verified_bytes,
                telem.verify_pending,
                telem.is_seeding,
            )
            if telem is not None
            else None
        )
        return (
            job.status,
            job.title,
            job.bytes_downloaded,
            job.total_bytes,
            round(job.speed_bps, -3),
            job.error_msg,
            job.format_id,
            allow_seed,
            t_sig,
            spin_key,
            self._palette.id,
        )

    @staticmethod
    def _actions_signature(status: str) -> str:
        if status == STATUS_DOWNLOADING:
            return "downloading"
        if status == STATUS_SEEDING:
            return "seeding"
        if status in (STATUS_PAUSED, STATUS_INTERRUPTED):
            return "paused"
        if status == STATUS_FAILED:
            return "failed"
        if status == STATUS_DONE:
            return "done"
        return "verifying"

    def _make_icon_widget(self, cat: str):
        icon_png = get_category_icon_png(cat, self._palette)
        if icon_png and _ICON_IMAGE_CLS is not None:
            try:
                w = _ICON_IMAGE_CLS(str(icon_png), classes="job-icon-img")
                w.styles.width = 8
                w.styles.height = 3
                return w
            except Exception:
                pass
        return Static(fallback_glyph(cat), classes="job-icon-fallback")

    def compose(self) -> ComposeResult:
        job = self.job
        cat = detect_job_category(job)
        self._last_cat = cat
        with Horizontal(classes="job-layout"):
            with Vertical(classes="job-icon-col"):
                yield self._make_icon_widget(cat)
                yield Static(category_label(cat), classes="job-icon-label")

            with Vertical(classes="job-main-col"):
                with Horizontal(classes="job-top-row"):
                    yield Static(job.title, classes="job-title", markup=False)
                    yield Static(engine_label(job.engine, job.url), classes="engine-badge")
                    yield Static(
                        self._status_badge_text(job, self._telemetry, self._spinner_idx),
                        classes=f"status-badge {status_css_class(job.status)}",
                    )

                with Horizontal(classes="job-progress-row"):
                    yield Static(
                        self._build_bar(width=56),
                        classes="job-bar",
                    )
                    yield Static(self._pct_text(job, self._telemetry), classes="job-pct")

                yield Static(self._meta_line(job, self._telemetry), classes="job-meta", markup=False)
                err_widget = Static(job.error_msg or "", classes="job-error", markup=False)
                if not job.error_msg or job.status == STATUS_DONE:
                    err_widget.display = False
                yield err_widget

                check_lbl = Static("", classes="job-check-note", markup=False)
                check_lbl.display = False
                yield check_lbl

                with Horizontal(classes="job-actions"):
                    yield from self._build_action_buttons(job)

    def _build_action_buttons(self, job: DownloadJob):
        if job.status == STATUS_DOWNLOADING:
            yield Button("PAUSE", name="pause", classes="btn-solid")
        elif job.status == STATUS_SEEDING:
            yield Button("STOP SEEDING", name="stop_seeding", classes="btn-solid btn-wide")
        elif job.status in (STATUS_PAUSED, STATUS_INTERRUPTED):
            yield Button("RESUME", name="resume", classes="btn-solid")
        elif job.status == STATUS_FAILED:
            yield Button("WIPE & RETRY", name="wipe_retry", classes="btn-solid btn-wide")

        yield Button("OPEN FOLDER", name="open_folder", classes="btn-outline btn-wide")
        if job.status in (STATUS_DONE, STATUS_SEEDING) or job.final_path:
            yield Button("CHECK", name="check_file", classes="btn-outline btn-check")
        if job.status != STATUS_VERIFYING:
            yield Button("DELETE", name="delete", classes="btn-outline")

        if is_torrent_job(job) and job.status in (STATUS_DONE, STATUS_SEEDING):
            seeding_on = job.status == STATUS_SEEDING
            yield Static("", classes="actions-spacer")
            yield Button(
                "● SEED" if seeding_on else "○ SEED",
                name="toggle_seeding",
                classes="btn-outline btn-seed selected" if seeding_on else "btn-outline btn-seed",
            )

    @staticmethod
    def _format_timestamp(ts: float | None) -> str:
        if not ts:
            return ""
        try:
            dt = datetime.fromtimestamp(float(ts))
            return dt.strftime("%d %b %Y, %I:%M %p")
        except (OSError, ValueError):
            return ""

    @staticmethod
    def _status_badge_text(job: DownloadJob, telem: JobTelemetry | None, spinner_idx: int) -> str:
        frame = _SPINNER_FRAMES[spinner_idx % len(_SPINNER_FRAMES)]
        if job.status == STATUS_SEEDING:
            if telem is not None and telem.phase == "CHECKING PIECES":
                if job.total_bytes > 0 and telem.verified_bytes > 0:
                    vpct = min(99, int((telem.verified_bytes / job.total_bytes) * 100))
                    return f"{frame} CHECKING {vpct}%"
                return f"{frame} CHECKING"
            if telem is not None and telem.phase == "FETCHING METADATA":
                return f"{frame} METADATA"
            return "● SEEDING"
        if job.status == STATUS_DOWNLOADING and telem is not None:
            phase = telem.phase
            if phase == "FETCHING METADATA":
                return f"{frame} METADATA"
            if phase == "FINDING PEERS":
                return f"{frame} FINDING PEERS"
            if phase == "HANDSHAKING":
                return f"{frame} HANDSHAKING"
            if phase == "CHECKING PIECES":
                if job.total_bytes > 0 and telem.verified_bytes > 0:
                    vpct = min(99, int((telem.verified_bytes / job.total_bytes) * 100))
                    return f"{frame} CHECKING {vpct}%"
                return f"{frame} CHECKING"
            if phase == "CONNECTING":
                return f"{frame} CONNECTING"
            if phase == "QUEUED":
                return "● QUEUED"
        if job.status == STATUS_DOWNLOADING and is_torrent_job(job) and job.speed_bps <= 0 and job.bytes_downloaded == 0:
            return f"{frame} CONNECTING"
        return f"● {job.status}"

    @staticmethod
    def _pct_text(job: DownloadJob, telem: JobTelemetry | None) -> str:
        if job.status == STATUS_SEEDING:
            return "100.0%"
        if job.status == STATUS_DOWNLOADING and telem is not None:
            if telem.phase == "CHECKING PIECES" and job.total_bytes > 0 and telem.verified_bytes > 0:
                return f"{min(100.0, (telem.verified_bytes / job.total_bytes) * 100.0):5.1f}%"
            if telem.phase in ("FETCHING METADATA", "FINDING PEERS", "HANDSHAKING", "CONNECTING") and job.bytes_downloaded == 0:
                return "  ··· "
        if job.status == STATUS_DOWNLOADING and is_torrent_job(job) and job.total_bytes == 0:
            return "  ··· "
        return f"{job.progress:5.1f}%"

    @classmethod
    def _meta_line(cls, job: DownloadJob, telem: JobTelemetry | None = None) -> str:
        is_tor = is_torrent_job(job)
        dl_str = format_bytes(job.bytes_downloaded)
        tot_str = format_bytes(job.total_bytes) if job.total_bytes > 0 else "—"
        parts: list[str] = []

        if job.status == STATUS_SEEDING:
            parts.append(f"{tot_str} / {tot_str}")
            ul = telem.upload_speed_bps if telem else 0.0
            parts.append(f"↑ {format_speed(ul)}")
            if telem is not None:
                parts.append(f"S: {telem.seeders}")
                parts.append(f"L: {telem.leechers}")
            stamp = cls._format_timestamp(job.updated_at)
            if stamp:
                parts.append(stamp)
            parts.append(job.dest_dir)
            return "  ·  ".join(parts)

        if job.status == STATUS_DOWNLOADING and telem is not None and is_tor:
            phase = telem.phase
            if phase == "FETCHING METADATA":
                parts.append("Fetching torrent metadata...")
                parts.append(f"S: {telem.seeders}")
                parts.append(f"L: {telem.leechers}")
                parts.append(job.dest_dir)
                return "  ·  ".join(parts)
            if phase == "FINDING PEERS":
                parts.append("Searching DHT & trackers...")
                parts.append(f"S: {telem.seeders}")
                parts.append(f"L: {telem.leechers}")
                stamp = cls._format_timestamp(job.created_at)
                if stamp:
                    parts.append(stamp)
                return "  ·  ".join(parts)
            if phase == "HANDSHAKING":
                parts.append(f"Connecting to {telem.connections} peer(s)...")
                parts.append(f"S: {telem.seeders}")
                parts.append(f"L: {telem.leechers}")
                parts.append(f"{dl_str} / {tot_str}")
                return "  ·  ".join(parts)
            if phase == "CHECKING PIECES":
                if job.total_bytes > 0 and telem.verified_bytes > 0:
                    vpct = min(100.0, (telem.verified_bytes / job.total_bytes) * 100.0)
                    parts.append(f"Verifying local pieces ({vpct:.0f}%)...")
                else:
                    parts.append("Verifying local pieces...")
                parts.append(f"{dl_str} / {tot_str}")
                return "  ·  ".join(parts)
            if phase == "QUEUED":
                parts.append("Queued — waiting to start...")
                parts.append(f"S: {telem.seeders}")
                parts.append(f"L: {telem.leechers}")
                return "  ·  ".join(parts)

        parts.append(f"{dl_str} / {tot_str}")
        if job.status == STATUS_DOWNLOADING:
            if is_tor:
                parts.append(f"↓ {format_speed(job.speed_bps)}")
                if telem is not None:
                    parts.append(f"↑ {format_speed(telem.upload_speed_bps)}")
                parts.append(f"ETA {format_eta(job.eta_seconds)}")
                if telem is not None:
                    parts.append(f"S: {telem.seeders}")
                    parts.append(f"L: {telem.leechers}")
            else:
                if telem is not None and telem.phase == "CONNECTING" and job.speed_bps <= 0:
                    parts.append("Connecting...")
                else:
                    parts.append(format_speed(job.speed_bps))
                    parts.append(f"ETA {format_eta(job.eta_seconds)}")
        if job.format_id:
            parts.append(str(job.format_id).upper())
        stamp = cls._format_timestamp(job.updated_at if job.status == STATUS_DONE else job.created_at)
        if stamp:
            parts.append(stamp)
        parts.append(job.dest_dir)
        return "  ·  ".join(parts)

    def _build_bar(self, width: int) -> Text:
        job = self.job
        telem = self._telemetry
        fill = status_color(job.status, self._palette)
        track = self._palette.track
        if job.status == STATUS_SEEDING:
            return render_progress_bar(100.0, fill, track, width=width)
        if job.status == STATUS_DOWNLOADING and telem is not None:
            if telem.phase == "CHECKING PIECES" and job.total_bytes > 0 and telem.verified_bytes > 0:
                vpct = (telem.verified_bytes / job.total_bytes) * 100.0
                return render_progress_bar(vpct, fill, track, width=width)
            if telem.phase in ("FETCHING METADATA", "FINDING PEERS", "HANDSHAKING", "CONNECTING") and job.bytes_downloaded == 0:
                return render_indeterminate_bar(self._spinner_idx, fill, track, width=width)
        if job.status == STATUS_DOWNLOADING and is_torrent_job(job) and job.bytes_downloaded == 0 and job.speed_bps <= 0:
            return render_indeterminate_bar(self._spinner_idx, fill, track, width=width)
        return render_progress_bar(job.progress, fill, track, width=width)

    def _bar_width(self) -> int:
        # card width - border-left(1) - pad(4) - icon(10) - gap(2) - pct(8) - breathing gap(2)
        if self.size.width > 44:
            return max(16, self.size.width - 27)
        return 52

    def _redraw_bar(self, force: bool = False) -> None:
        bw = self._bar_width()
        if not force and bw == self._last_bar_w:
            return
        self._last_bar_w = bw
        self.query_one(".job-bar", Static).update(self._build_bar(width=bw))

    def tick_spinner(self, spinner_idx: int) -> None:
        """Lightweight animation step for connecting/metadata/checking torrents only."""
        if not self.is_spinning():
            return
        self._spinner_idx = spinner_idx
        self._last_render_sig = self._compute_render_sig(self.job, self._telemetry, spinner_idx)
        try:
            self.query_one(".status-badge", Static).update(
                self._status_badge_text(self.job, self._telemetry, spinner_idx)
            )
            self._redraw_bar(force=True)
        except Exception:
            pass

    def on_mount(self) -> None:
        self._redraw_bar(force=True)

    def on_resize(self) -> None:
        try:
            self._redraw_bar(force=False)
        except Exception:
            pass

    def show_check_result(self, exists: bool, detail: str) -> None:
        """Display non-alarming inline file presence status (ok or muted/amber, never red)."""
        self._check_note = (detail, exists)
        try:
            lbl = self.query_one(".job-check-note", Static)
            lbl.update(detail)
            lbl.remove_class("check-ok", "check-missing")
            lbl.add_class("check-ok" if exists else "check-missing")
            lbl.display = True
        except Exception:
            pass

    def _refresh_icon(self, cat: str) -> None:
        self._last_cat = cat
        self._last_pal_id = self._palette.id
        try:
            self.query_one(".job-icon-label", Static).update(category_label(cat))
            icon_png = get_category_icon_png(cat, self._palette)
            imgs = self.query(".job-icon-img")
            if imgs and icon_png:
                imgs.first().image = str(icon_png)  # type: ignore[attr-defined]
            elif self.query(".job-icon-fallback"):
                self.query_one(".job-icon-fallback", Static).update(fallback_glyph(cat))
        except Exception:
            pass

    def refresh_palette(self, palette: TIDMPalette) -> None:
        if palette.id == self._last_pal_id:
            return
        self._palette = palette
        try:
            self._redraw_bar(force=True)
            self._refresh_icon(detect_job_category(self.job))
        except Exception:
            pass

    def update_job(
        self,
        job: DownloadJob,
        palette: TIDMPalette | None = None,
        telemetry: JobTelemetry | None = None,
        spinner_idx: int | None = None,
    ) -> None:
        self.job = job
        self._telemetry = telemetry
        if spinner_idx is not None:
            self._spinner_idx = spinner_idx
        pal_changed = False
        if palette is not None and palette.id != self._last_pal_id:
            self._palette = palette
            pal_changed = True

        sig = self._compute_render_sig(job, telemetry, self._spinner_idx)
        # Skip expensive DOM/Sixel redraws when nothing about this job changed!
        if sig == self._last_render_sig and not pal_changed:
            return
        self._last_render_sig = sig

        self.remove_class("card-active", "card-seeding", "card-paused", "card-failed")
        ccls = card_state_class(job.status)
        if ccls:
            self.add_class(ccls)

        new_cat = detect_job_category(job)
        if new_cat != self._last_cat or pal_changed:
            self._refresh_icon(new_cat)
        self.query_one(".job-title", Static).update(job.title)
        self.query_one(".engine-badge", Static).update(engine_label(job.engine, job.url))

        badge = self.query_one(".status-badge", Static)
        badge.update(self._status_badge_text(job, telemetry, self._spinner_idx))
        badge.remove_class("status-active", "status-seeding", "status-paused", "status-failed")
        cls = status_css_class(job.status)
        if cls:
            badge.add_class(cls)

        self._redraw_bar(force=True)
        self.query_one(".job-pct", Static).update(self._pct_text(job, telemetry))
        self.query_one(".job-meta", Static).update(self._meta_line(job, telemetry))

        err_widget = self.query_one(".job-error", Static)
        if job.error_msg and job.status != STATUS_DONE:
            err_widget.update(job.error_msg)
            err_widget.display = True
        else:
            err_widget.display = False

        new_sig = self._actions_signature(job.status)
        if new_sig != self._last_actions_sig:
            self._last_actions_sig = new_sig
            actions_box = self.query_one(".job-actions", Horizontal)
            actions_box.remove_children()
            for btn in self._build_action_buttons(job):
                actions_box.mount(btn)
        elif is_torrent_job(job) and job.status in (STATUS_DONE, STATUS_SEEDING):
            seeding_on = job.status == STATUS_SEEDING
            for btn in self.query(".btn-seed"):
                btn.label = "● SEED" if seeding_on else "○ SEED"  # type: ignore[attr-defined]
                if seeding_on:
                    btn.add_class("selected")
                else:
                    btn.remove_class("selected")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.name:
            event.stop()
            self.post_message(self.Action(self.job.id, event.button.name))
