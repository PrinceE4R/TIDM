"""Inspection & Options Modal with true-aspect-ratio thumbnails and rich video/audio presets."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Optional

from PIL import Image as PILImage
from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Select, Static

from app.core.env import (
    DEFAULT_DOWNLOAD_DIR,
    format_bytes,
    format_duration,
    validate_destination_dir,
)
from app.core.router import InspectionResult, TorrentFileEntry
from app.ui.widgets import WindowsInput

# Load textual-image defensively with graceful ASCII fallback
_IMAGE_WIDGET_CLS = None
_GET_CELL_SIZE = None
try:
    from textual_image._terminal import get_cell_size as _GET_CELL_SIZE  # type: ignore
    from textual_image.widget import Image as _TextualAutoImage  # type: ignore

    _IMAGE_WIDGET_CLS = _TextualAutoImage
except Exception:
    try:
        from textual_image.widget import HalfcellImage as _TextualHalfcellImage  # type: ignore

        _IMAGE_WIDGET_CLS = _TextualHalfcellImage
    except Exception:
        _IMAGE_WIDGET_CLS = None

# Video & Audio preset catalog (label, format_id)
VIDEO_PRESETS_ROW1 = (
    ("BEST MAX", "BEST"),
    ("4K 60FPS", "4K_60"),
    ("4K", "4K"),
    ("1440P 60", "1440P_60"),
)
VIDEO_PRESETS_ROW2 = (
    ("1080P 60", "1080P_60"),
    ("1080P", "1080P"),
    ("720P", "720P"),
    ("480P", "480P"),
)
AUDIO_PRESETS = (
    ("MP3 320", "MP3_320"),
    ("MP3 192", "MP3_192"),
    ("M4A AAC", "M4A"),
    ("FLAC", "FLAC"),
    ("OPUS", "OPUS"),
    ("WAV", "WAV"),
)
ALL_PRESET_IDS = tuple(fid for _, fid in (*VIDEO_PRESETS_ROW1, *VIDEO_PRESETS_ROW2, *AUDIO_PRESETS))
CONTAINERS = ("mp4", "mkv", "webm")


def compute_aspect_fit_cells(image_path: str, max_cols: int = 38, max_rows: int = 14) -> tuple[int, int]:
    """Compute exact (cols, rows) preserving natural aspect ratio using real terminal cell geometry.

    Prevents squeezing/stretching on 16:9 videos, 4:3 videos, 1:1 album art, and 9:16 Shorts.
    """
    with PILImage.open(image_path) as im:
        px_w, px_h = im.size
    if px_w <= 0 or px_h <= 0:
        return (max_cols, min(max_rows, 10))

    cell_w, cell_h = 10, 20
    if _GET_CELL_SIZE is not None:
        try:
            cs = _GET_CELL_SIZE()
            if getattr(cs, "width", 0) and getattr(cs, "height", 0):
                cell_w = int(cs.width)
                cell_h = int(cs.height)
        except Exception:
            pass

    natural_cols = px_w / float(cell_w)
    natural_rows = px_h / float(cell_h)
    scale = min(max_cols / natural_cols, max_rows / natural_rows)
    fit_cols = max(4, min(max_cols, int(round(natural_cols * scale))))
    fit_rows = max(2, min(max_rows, int(round(natural_rows * scale))))
    return (fit_cols, fit_rows)


def _ascii_badge_for_kind(kind: str) -> str:
    if kind == "torrent":
        return (
            "┌────────────────────────┐\n"
            "│    ◢◣  TORRENT  ◥◤     │\n"
            "│    PEER-TO-PEER DHT    │\n"
            "│    PIECE HASH CHECK    │\n"
            "└────────────────────────┘"
        )
    if kind == "direct":
        return (
            "┌────────────────────────┐\n"
            "│    ██  DIRECT   ██     │\n"
            "│    16X MULTI-STREAM    │\n"
            "│    ARIA2 ACCELERATED   │\n"
            "└────────────────────────┘"
        )
    return (
        "┌────────────────────────┐\n"
        "│    ▶   MEDIA    ▶      │\n"
        "│    YT-DLP + FFMPEG     │\n"
        "│    FFPROBE VERIFIED    │\n"
        "└────────────────────────┘"
    )


class LoadingModal(ModalScreen[None]):
    """Minimal gallery modal shown while inspecting links off the UI thread."""

    def __init__(self, source: str) -> None:
        super().__init__()
        self.source = source

    def compose(self) -> ComposeResult:
        short = self.source if len(self.source) <= 60 else self.source[:57] + "..."
        with Vertical(id="loading-dialog"):
            yield Static("INSPECTING SOURCE...", id="loading-title")
            yield Static(short, id="loading-body", markup=False)


class ConfirmModal(ModalScreen[bool]):
    """Clean confirmation dialog preventing accidental destructive clicks."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, title: str, message: str, confirm_label: str = "CONFIRM") -> None:
        super().__init__()
        self._title = title
        self._message = message
        self._confirm_label = confirm_label

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-dialog"):
            yield Static(self._title, id="confirm-title", markup=False)
            yield Static(self._message, id="confirm-body", markup=False)
            with Horizontal(id="confirm-actions"):
                yield Button("CANCEL", id="confirm-no", classes="btn-outline")
                yield Button(self._confirm_label, id="confirm-yes", classes="btn-solid btn-wide")

    def action_cancel(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "confirm-yes")


class InspectModal(ModalScreen[Optional[dict[str, Any]]]):
    """Pre-download modal with un-squeezed thumbnail, 4K/60fps/HDR/Audio presets & safety checks."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(
        self,
        info: InspectionResult,
        default_dir: Optional[str] = None,
        aria_engine: Any = None,
    ) -> None:
        super().__init__()
        self.info = info
        self.default_dir = default_dir or str(DEFAULT_DOWNLOAD_DIR)
        self.aria_engine = aria_engine
        self._selected_preset = "BEST"
        self._selected_container = "mp4"
        self._selected_connections = 16
        self._exact_format_id: Optional[str] = None
        self._show_exact_formats = False
        self._meta_task: Optional[asyncio.Task[None]] = None
        self._torrent_entries: list[TorrentFileEntry] = list(info.torrent_files)

    def _capabilities_summary(self) -> str:
        info = self.info
        if info.kind != "media":
            return ""
        tags: list[str] = []
        if info.max_height:
            label = f"{info.max_height}p"
            if info.max_height >= 2160:
                label = f"4K ({info.max_height}p)"
            elif info.max_height >= 1440:
                label = f"2K ({info.max_height}p)"
            tags.append(f"MAX {label}")
        if info.max_fps >= 50:
            tags.append(f"{int(round(info.max_fps))}FPS")
        if info.has_hdr:
            tags.append("HDR")
        if info.has_subtitles:
            tags.append("SUBS")
        return " · ".join(tags) if tags else "MEDIA STREAM READY"

    def compose(self) -> ComposeResult:
        info = self.info
        engine_badge = "MEDIA" if info.kind == "media" else ("TORRENT" if info.kind == "torrent" else "DIRECT")
        with Vertical(id="inspect-dialog"):
            with Horizontal(id="inspect-header"):
                yield Static(f"INSPECT  //  {engine_badge}", id="inspect-heading")
                yield Static(info.engine.upper(), classes="engine-badge")

            with Horizontal(id="inspect-body"):
                # Left column: scrollable so metadata/caps are NEVER cut off in short windows
                with VerticalScroll(id="inspect-left"):
                    with Vertical(id="thumb-frame"):
                        thumb_mounted = False
                        if info.thumbnail_path and Path(info.thumbnail_path).is_file() and _IMAGE_WIDGET_CLS is not None:
                            try:
                                fit_w, fit_h = compute_aspect_fit_cells(info.thumbnail_path, max_cols=34, max_rows=10)
                                img_widget = _IMAGE_WIDGET_CLS(info.thumbnail_path, id="thumb-image")
                                img_widget.styles.width = fit_w
                                img_widget.styles.height = fit_h
                                yield img_widget
                                thumb_mounted = True
                            except Exception:
                                thumb_mounted = False
                        if not thumb_mounted:
                            yield Static(_ascii_badge_for_kind(info.kind), id="thumb-ascii")

                    yield Static("", id="inspect-left-meta")

                    if info.kind == "media":
                        yield Static(self._capabilities_summary(), id="inspect-caps")

                # Right column: rich controls + always-visible selected output readout
                with VerticalScroll(id="inspect-right"):
                    yield Static(info.title, id="inspect-title", markup=False)
                    meta_parts = [p for p in (info.uploader, info.content_type or None) if p]
                    if info.kind == "torrent":
                        meta_parts.append(f"SEEDS {info.seeders} · PEERS {info.leechers}")
                    yield Static("   ·   ".join(meta_parts) or info.source[:80], id="inspect-meta", markup=False)
                    yield Static("", id="selected-summary", markup=False)

                    warn = Static(info.warning or "", id="inspect-warning", markup=False)
                    if info.warning:
                        warn.add_class("visible")
                    yield warn

                    if info.kind == "media":
                        yield Static("VIDEO QUALITY & FPS", classes="section-label tight")
                        with Horizontal(classes="preset-row"):
                            for label, fid in VIDEO_PRESETS_ROW1:
                                cls = "preset-pill selected" if fid == self._selected_preset else "preset-pill btn-outline"
                                yield Button(label, id=f"preset-{fid}", classes=cls)
                        with Horizontal(classes="preset-row"):
                            for label, fid in VIDEO_PRESETS_ROW2:
                                yield Button(label, id=f"preset-{fid}", classes="preset-pill btn-outline")

                        yield Static("AUDIO ONLY", classes="section-label tight")
                        with Horizontal(classes="preset-row"):
                            for label, fid in AUDIO_PRESETS[:4]:
                                yield Button(label, id=f"preset-{fid}", classes="preset-pill btn-outline")
                        with Horizontal(classes="preset-row"):
                            for label, fid in AUDIO_PRESETS[4:]:
                                yield Button(label, id=f"preset-{fid}", classes="preset-pill btn-outline")

                        yield Static("CONTAINER & STREAMS", classes="section-label tight")
                        with Horizontal(classes="preset-row"):
                            for ext in CONTAINERS:
                                cls = "preset-pill selected" if ext == self._selected_container else "preset-pill btn-outline"
                                yield Button(ext.upper(), id=f"ctr-{ext}", classes=cls)
                            if info.formats:
                                yield Button("ALL FORMATS", id="btn-toggle-formats", classes="preset-pill btn-outline")

                        with Horizontal(classes="toggle-row"):
                            yield Checkbox("SUBS", value=False, id="chk-subs")
                            yield Checkbox("THUMBNAIL", value=False, id="chk-thumb")
                            yield Checkbox("CHAPTERS & META", value=True, id="chk-meta")

                        if info.formats:
                            options = [("Use preset button above", "__PRESET__")] + [
                                (
                                    f"{f.label}  ({format_bytes(f.filesize) if f.filesize else '—'})",
                                    f.format_id,
                                )
                                for f in info.formats
                            ]
                            sel = Select(options, value="__PRESET__", id="format-select", allow_blank=False)
                            sel.display = False
                            yield sel

                    elif info.kind == "torrent":
                        yield Static("TORRENT FILES", classes="section-label")
                        yield Static(
                            "Fetching peer metadata..." if info.metadata_pending else f"{len(self._torrent_entries)} file(s) ready:",
                            id="torrent-meta-status",
                        )
                        with Horizontal(classes="preset-row"):
                            yield Button("SELECT ALL", id="btn-tor-all", classes="btn-outline")
                            yield Button("SELECT NONE", id="btn-tor-none", classes="btn-outline")
                        with VerticalScroll(id="torrent-files-box"):
                            for entry in self._torrent_entries:
                                label = f"{entry.path}  ({format_bytes(entry.size)})"
                                yield Checkbox(label, value=entry.selected, id=f"tor-file-{entry.index}")

                    else:
                        yield Static("MULTI-CONNECTION ACCELERATION", classes="section-label")
                        resume_badge = (
                            "● SERVER SUPPORTS RESUME (Accept-Ranges: bytes)"
                            if info.accept_ranges
                            else "● RANGE HEADER NOT REPORTED (aria2c will verify)"
                        )
                        yield Static(resume_badge, classes="status-active" if info.accept_ranges else "status-paused")
                        with Horizontal(classes="preset-row"):
                            for c in (1, 4, 8, 16):
                                cls = "preset-pill selected" if c == 16 else "preset-pill btn-outline"
                                yield Button(f"{c}X", id=f"conn-{c}", classes=cls)

                    yield Static("DESTINATION FOLDER", classes="section-label tight")
                    with Horizontal(id="dest-row"):
                        yield WindowsInput(value=self.default_dir, placeholder=str(DEFAULT_DOWNLOAD_DIR), id="dest-input")
                        yield Button("DEFAULT", id="btn-dest-default", classes="btn-outline")
                    yield Static("", id="dest-error", markup=False)

            with Horizontal(id="inspect-footer"):
                if info.kind == "media":
                    yield Button("TRY DIRECT", id="btn-try-direct", classes="btn-outline")
                yield Button("CANCEL", id="btn-cancel", classes="btn-outline")
                yield Button("START DOWNLOAD", id="btn-start", classes="btn-solid btn-wide")

    def _fit_thumbnail_for_window(self) -> None:
        """Keep thumbnail aspect-ratio locked AND shrink smoothly in shorter windowed terminals."""
        try:
            term_h = self.app.size.height or 36
            frame_h = max(5, min(12, term_h - 21))
            frame = self.query_one("#thumb-frame", Vertical)
            frame.styles.height = frame_h
            if self.info.thumbnail_path and Path(self.info.thumbnail_path).is_file():
                imgs = self.query("#thumb-image")
                if imgs:
                    fit_w, fit_h = compute_aspect_fit_cells(
                        self.info.thumbnail_path,
                        max_cols=34,
                        max_rows=frame_h,
                    )
                    img_w = imgs.first()
                    img_w.styles.width = fit_w
                    img_w.styles.height = fit_h
        except Exception:
            pass

    def _estimate_selection(self) -> tuple[int, bool, str]:
        """Return (est_bytes, is_approx, output_desc) matching the currently selected option."""
        info = self.info
        if info.kind == "direct":
            return (int(info.total_bytes or 0), False, f"Direct {self._selected_connections}x · {info.content_type or 'file'}")

        if info.kind == "torrent":
            if not self._torrent_entries:
                return (int(info.total_bytes or 0), bool(info.metadata_pending), "All torrent files")
            sel_count = 0
            sel_bytes = 0
            for entry in self._torrent_entries:
                try:
                    cb = self.query_one(f"#tor-file-{entry.index}", Checkbox)
                    checked = bool(cb.value)
                except Exception:
                    checked = entry.selected
                if checked:
                    sel_count += 1
                    sel_bytes += int(entry.size or 0)
            return (sel_bytes, False, f"{sel_count}/{len(self._torrent_entries)} file(s) selected")

        # Media: exact format picked from ALL FORMATS dropdown
        if self._exact_format_id:
            fmt = next((f for f in info.formats if f.format_id == self._exact_format_id), None)
            if fmt is not None:
                is_vid_only = fmt.vcodec != "none" and fmt.acodec == "none"
                if is_vid_only:
                    best_a = max(
                        (f for f in info.formats if f.vcodec == "none" and f.acodec != "none"),
                        key=lambda f: f.filesize,
                        default=None,
                    )
                    est = fmt.filesize + (best_a.filesize if best_a else 0)
                    return (est, est > 0, f"{fmt.resolution} · {fmt.ext.upper()} + Audio → {self._selected_container.upper()}")
                return (fmt.filesize, False, f"{fmt.resolution} · {fmt.ext.upper()}")

        preset = self._selected_preset
        dur = float(info.duration or 0.0)
        audio_bps = {
            "MP3_320": (320_000, "MP3 320kbps"),
            "MP3_192": (192_000, "MP3 192kbps"),
            "M4A": (160_000, "M4A AAC"),
            "FLAC": (900_000, "FLAC Lossless"),
            "OPUS": (128_000, "OPUS Audio"),
            "WAV": (1_411_200, "WAV PCM"),
        }
        if preset in audio_bps:
            bps, label = audio_bps[preset]
            est = 0
            if preset in ("M4A", "OPUS"):
                want_ext = "m4a" if preset == "M4A" else "webm"
                cand = [f for f in info.formats if f.vcodec == "none" and f.acodec != "none" and f.filesize > 0]
                matched = [f for f in cand if f.ext.lower() == want_ext] or cand
                if matched:
                    est = max(matched, key=lambda f: f.filesize).filesize
            if not est and dur > 0:
                est = int((dur * bps) / 8.0)
            return (est, est > 0, f"{label} · Audio Only")

        # Video presets (match ytdlp_worker height caps + fps preference)
        caps: dict[str, tuple[int, bool]] = {
            "BEST": (99999, False),
            "4K_60": (2160, True),
            "4K": (2160, False),
            "1440P_60": (1440, True),
            "1080P_60": (1080, True),
            "1080P": (1080, False),
            "720P": (720, False),
            "480P": (480, False),
        }
        max_h, want_60 = caps.get(preset, (99999, False))
        v_streams = [f for f in info.formats if f.vcodec != "none" and (f.height == 0 or f.height <= max_h)]
        a_streams = [f for f in info.formats if f.vcodec == "none" and f.acodec != "none"]
        if v_streams:
            def _v_rank(f) -> tuple[int, int, float, int]:
                fps_ok = 1 if (not want_60 or f.fps >= 50) else 0
                return (f.height, fps_ok, f.fps, f.filesize)

            best_v = max(v_streams, key=_v_rank)
            best_a = max(a_streams, key=lambda f: f.filesize, default=None) if best_v.acodec == "none" else None
            v_sz = best_v.filesize
            a_sz = best_a.filesize if best_a else 0
            est = v_sz + a_sz
            res_part = best_v.resolution or f"{best_v.height}p"
            return (est, bool(est > 0 and best_a is not None), f"{res_part} → {self._selected_container.upper()}")
        return (int(info.total_bytes or 0), True, f"{preset} → {self._selected_container.upper()}")

    def _refresh_selection_summary(self) -> None:
        info = self.info
        est_bytes, approx, out_desc = self._estimate_selection()
        size_str = f"~{format_bytes(est_bytes)}" if (est_bytes > 0 and approx) else (format_bytes(est_bytes) if est_bytes > 0 else "Unknown")

        left_lines: list[str] = []
        if info.duration:
            left_lines.append(f"DURATION   {format_duration(info.duration)}")
        left_lines.append(f"EST SIZE   {size_str}")
        left_lines.append(f"OUTPUT     {out_desc}")
        if info.kind == "direct":
            left_lines.append(f"RESUME     {'YES' if info.accept_ranges else 'CHECK ON START'}")
        if info.kind == "media" and info.formats:
            left_lines.append(f"STREAMS    {len(info.formats)} detected")

        try:
            self.query_one("#inspect-left-meta", Static).update("\n".join(left_lines))
        except Exception:
            pass
        try:
            self.query_one("#selected-summary", Static).update(f"SELECTED   {out_desc}   ·   EST SIZE {size_str}")
        except Exception:
            pass

    def on_mount(self) -> None:
        self._fit_thumbnail_for_window()
        self._refresh_selection_summary()
        if self.info.kind == "torrent" and self.info.is_magnet and self.info.metadata_pending and self.aria_engine:
            self._meta_task = asyncio.create_task(self._load_magnet_metadata())
        self.query_one("#btn-start", Button).focus()

    def on_resize(self) -> None:
        self._fit_thumbnail_for_window()

    def on_unmount(self) -> None:
        if self._meta_task and not self._meta_task.done():
            self._meta_task.cancel()

    async def _load_magnet_metadata(self) -> None:
        status_lbl = self.query_one("#torrent-meta-status", Static)
        try:
            parsed = await self.aria_engine.fetch_magnet_metadata(self.info.source, timeout_sec=35.0)
            self.info.title = parsed.get("name") or self.info.title
            self.info.total_bytes = int(parsed.get("total_bytes") or 0)
            self.info.seeders = int(parsed.get("seeders") or 0)
            self.info.leechers = int(parsed.get("leechers") or 0)
            self._torrent_entries = [
                TorrentFileEntry(index=f["index"], path=f["path"], size=f["size"], selected=True)
                for f in parsed.get("files", [])
            ]
            self.info.metadata_pending = False

            self.query_one("#inspect-title", Static).update(self.info.title)
            self.query_one("#inspect-meta", Static).update(
                f"BitTorrent / DHT   ·   SEEDS {self.info.seeders} · PEERS {self.info.leechers}"
            )
            self.query_one("#inspect-left-meta", Static).update(f"EST SIZE   {format_bytes(self.info.total_bytes)}")
            status_lbl.update(f"{len(self._torrent_entries)} file(s) ready — uncheck any you want to skip:")

            box = self.query_one("#torrent-files-box", VerticalScroll)
            await box.remove_children()
            for entry in self._torrent_entries:
                label = f"{entry.path}  ({format_bytes(entry.size)})"
                await box.mount(Checkbox(label, value=True, id=f"tor-file-{entry.index}"))
            self._refresh_selection_summary()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            status_lbl.update(f"Metadata unavailable ({exc}). You can still start downloading directly.")

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_mouse_down(self, event: events.MouseDown) -> None:
        """Unfocus the destination text box ONLY when clicking genuinely outside it."""
        try:
            target = self.get_widget_at(event.screen_x, event.screen_y)[0]
        except Exception:
            target = None
        focused = self.focused
        if isinstance(focused, Input) and target is not focused:
            if target is None or not isinstance(target, (Input, Button, Checkbox, Select)):
                self.set_focus(None)

    def _select_preset(self, preset: str) -> None:
        self._selected_preset = preset
        self._exact_format_id = None
        for fid in ALL_PRESET_IDS:
            try:
                btn = self.query_one(f"#preset-{fid}", Button)
                if fid == preset:
                    btn.add_class("selected")
                    btn.remove_class("btn-outline")
                else:
                    btn.remove_class("selected")
                    btn.add_class("btn-outline")
            except Exception:
                pass
        try:
            sel = self.query_one("#format-select", Select)
            sel.value = "__PRESET__"
        except Exception:
            pass
        self._refresh_selection_summary()

    def _select_container(self, ext: str) -> None:
        self._selected_container = ext
        for c in CONTAINERS:
            try:
                btn = self.query_one(f"#ctr-{c}", Button)
                if c == ext:
                    btn.add_class("selected")
                    btn.remove_class("btn-outline")
                else:
                    btn.remove_class("selected")
                    btn.add_class("btn-outline")
            except Exception:
                pass
        self._refresh_selection_summary()

    def _select_conns(self, count: int) -> None:
        self._selected_connections = count
        for c in (1, 4, 8, 16):
            btn = self.query_one(f"#conn-{c}", Button)
            if c == count:
                btn.add_class("selected")
                btn.remove_class("btn-outline")
            else:
                btn.remove_class("selected")
                btn.add_class("btn-outline")
        self._refresh_selection_summary()

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "format-select":
            val = str(event.value)
            self._exact_format_id = None if val == "__PRESET__" else val
            self._refresh_selection_summary()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if (event.checkbox.id or "").startswith("tor-file-"):
            self._refresh_selection_summary()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "btn-cancel":
            self.dismiss(None)
            return
        if bid == "btn-dest-default":
            self.query_one("#dest-input", WindowsInput).value = str(DEFAULT_DOWNLOAD_DIR)
            self.query_one("#dest-error", Static).update("")
            return
        if bid == "btn-try-direct":
            self.dismiss({"action": "retry_direct"})
            return
        if bid.startswith("preset-"):
            self._select_preset(bid.split("preset-", 1)[1])
            return
        if bid.startswith("ctr-"):
            self._select_container(bid.split("ctr-", 1)[1])
            return
        if bid.startswith("conn-"):
            self._select_conns(int(bid.split("conn-", 1)[1]))
            return
        if bid == "btn-toggle-formats":
            self._show_exact_formats = not self._show_exact_formats
            try:
                self.query_one("#format-select", Select).display = self._show_exact_formats
            except Exception:
                pass
            return
        if bid == "btn-tor-all":
            for cb in self.query("#torrent-files-box Checkbox"):
                if isinstance(cb, Checkbox):
                    cb.value = True
            self._refresh_selection_summary()
            return
        if bid == "btn-tor-none":
            for cb in self.query("#torrent-files-box Checkbox"):
                if isinstance(cb, Checkbox):
                    cb.value = False
            self._refresh_selection_summary()
            return
        if bid == "btn-start":
            self._submit()

    def _submit(self) -> None:
        raw_dest = self.query_one("#dest-input", WindowsInput).value.strip()
        err_box = self.query_one("#dest-error", Static)
        try:
            dest_dir = validate_destination_dir(raw_dest)
        except ValueError as exc:
            err_box.update(str(exc))
            return

        options: dict[str, Any] = {}
        format_id: Optional[str] = None
        if self.info.kind == "media":
            format_id = self._exact_format_id or self._selected_preset
            options["container"] = self._selected_container
            options["embed_subs"] = bool(self.query_one("#chk-subs", Checkbox).value)
            options["embed_thumb"] = bool(self.query_one("#chk-thumb", Checkbox).value)
            options["embed_metadata"] = bool(self.query_one("#chk-meta", Checkbox).value)
        elif self.info.kind == "torrent":
            selected: list[int] = []
            for entry in self._torrent_entries:
                try:
                    cb = self.query_one(f"#tor-file-{entry.index}", Checkbox)
                    if cb.value:
                        selected.append(entry.index)
                except Exception:
                    selected.append(entry.index)
            if self._torrent_entries and not selected:
                err_box.update("Select at least one file from the torrent to download.")
                return
            if selected:
                options["selected_files"] = selected
        else:
            options["connections"] = self._selected_connections
            if self.info.suggested_filename:
                options["suggested_filename"] = self.info.suggested_filename

        self.dismiss(
            {
                "action": "start",
                "dest_dir": str(dest_dir),
                "format_id": format_id,
                "options": options,
                "info": self.info,
            }
        )
