"""Main Textual dashboard application — 1:1 Blacksmith-inspired editorial UI."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Optional

import pyperclip
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Checkbox, Input, Select, Static

from app.core.aria_engine import AriaEngine
from app.core.db import (
    STATUS_DOWNLOADING,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_INTERRUPTED,
    STATUS_PAUSED,
    STATUS_SEEDING,
    DownloadJob,
    StateDB,
    new_job_id,
    sort_jobs,
)
from app.core.env import (
    DEFAULT_DOWNLOAD_DIR,
    IS_LINUX,
    IS_MACOS,
    IS_WINDOWS,
    binary_status,
    format_speed,
    validate_destination_dir,
)
from app.core.ipc import LocalIPCServer
from app.core.router import InspectionResult, inspect_source, is_valid_source, normalize_input
from app.core.themes import PALETTES, THEME_ORDER, TIDMPalette, get_palette, load_saved_theme, save_selected_theme
from app.core.ytdlp_engine import YtDlpEngine
from app.ui.inspect_modal import ConfirmModal, InspectModal, LoadingModal
from app.ui.theme_modal import ThemeModal
from app.ui.widgets import JobCard, WindowsInput, detect_job_category

logger = logging.getLogger("tidm.ui")

# Full-width pixel-block wordmarks inspired 1:1 by guide/Image*.png (stepped square-pixel geometry)
_WORDMARK_WIDE = (
    "██████████████████    ████████    ██████████████      ███████         ███████\n"
    "██████████████████    ████████    ████████████████    ████████       ████████\n"
    "      ██████            ████      █████      ██████   █████████     █████████\n"
    "      ██████            ████      █████       █████   █████ ████   ████ █████\n"
    "      ██████            ████      █████      ██████   █████  █████████  █████\n"
    "      ██████          ████████    ████████████████    █████   ███████   █████\n"
    "      ██████          ████████    ██████████████      █████    █████    █████"
)

_WORDMARK_COMPACT = (
    "████████  ████  ███████   ███    ███\n"
    "   ██      ██   ██    ██  ████  ████\n"
    "   ██      ██   ██    ██  ██ ████ ██\n"
    "   ██      ██   ██    ██  ██  ██  ██\n"
    "   ██     ████  ███████   ██      ██"
)

# Fat downward download arrow logo (universal monochrome block chars, zero emoji fallback)
_NAV_ARROW = " ██ \n▀██▀"

# Clean bold pixel-art download arrow replacing the old ZERO/SAFE stamp
_HERO_ARROW = (
    "      ██████      \n"
    "      ██████      \n"
    "      ██████      \n"
    "  ██████████████  \n"
    "    ██████████    \n"
    "      ██████      \n"
    "        ██        "
)


def _open_folder_safely(target_path: str) -> str:
    """Open a download folder (selecting the exact file when available) without invoking a shell.

    Uses Windows SHOpenFolderAndSelectItems via ctypes so paths containing spaces,
    commas, or Unicode fullwidth pipe '｜' never confuse explorer.exe /select parsing
    and fall back to Documents.
    """
    p = Path(target_path)
    if not p.exists():
        p = p.parent
    if not p.exists():
        p = DEFAULT_DOWNLOAD_DIR
    p = p.resolve()

    if IS_WINDOWS:
        if p.is_file():
            try:
                import ctypes

                shell32 = ctypes.windll.shell32
                ole32 = ctypes.windll.ole32
                ole32.CoInitialize(None)
                shell32.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
                shell32.ILCreateFromPathW.restype = ctypes.c_void_p
                shell32.SHOpenFolderAndSelectItems.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_uint,
                    ctypes.c_void_p,
                    ctypes.c_ulong,
                ]
                shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
                shell32.ILFree.argtypes = [ctypes.c_void_p]

                pidl = shell32.ILCreateFromPathW(str(p))
                if pidl:
                    try:
                        hr = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
                        if hr == 0:
                            return str(p.parent)
                    finally:
                        shell32.ILFree(pidl)
            except Exception as exc:
                logger.debug("SHOpenFolderAndSelectItems fallback: %s", exc)
            # Clean fallback: open the parent folder directly (NEVER opens Documents!)
            os.startfile(str(p.parent))  # type: ignore[attr-defined]
            return str(p.parent)

        os.startfile(str(p))  # type: ignore[attr-defined]
        return str(p)

    if IS_MACOS:
        subprocess.Popen(["open", str(p)], shell=False)
        return str(p.parent if p.is_file() else p)
    if IS_LINUX:
        subprocess.Popen(["xdg-open", str(p.parent if p.is_file() else p)], shell=False)
        return str(p.parent if p.is_file() else p)
    return str(p)


def _read_clipboard_safe() -> str:
    try:
        return (pyperclip.paste() or "").strip()
    except Exception:
        return ""


class TIDMApp(App[None]):
    """Portable zero-footprint Terminal Internet Download Manager."""

    CSS_PATH = "styles.tcss"
    TITLE = "TIDM // TERMINAL DOWNLOAD MANAGER"

    BINDINGS = [
        Binding("ctrl+v", "paste_and_inspect", "Paste & Inspect", priority=False),
        Binding("t", "open_themes", "Themes", priority=False),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(
        self,
        initial_url: Optional[str] = None,
        initial_dir: Optional[str] = None,
        initial_referer: Optional[str] = None,
        initial_user_agent: Optional[str] = None,
        from_clipboard: bool = False,
        enable_ipc: bool = True,
        enable_aria: bool = True,
    ) -> None:
        super().__init__()
        for tid in THEME_ORDER:
            self.register_theme(PALETTES[tid].to_textual_theme())
        self._active_theme_id = load_saved_theme()
        self.theme = self._active_theme_id

        self._initial_url = initial_url
        self._initial_dir = initial_dir
        self._initial_referer = initial_referer
        self._initial_user_agent = initial_user_agent
        self._from_clipboard = from_clipboard
        self._enable_ipc = enable_ipc
        self._enable_aria = enable_aria

        self.db = StateDB()
        self.ytdlp = YtDlpEngine(self.db, on_update=self._on_job_updated)
        self.aria = AriaEngine(self.db, on_update=self._on_job_updated)
        self.ipc: Optional[LocalIPCServer] = None
        self._job_cards: dict[str, JobCard] = {}
        self._all_jobs_cache: dict[str, DownloadJob] = {}
        self._clipboard_candidate: str = ""
        self._shutting_down = False
        self._active_view = "home"  # 'home' | 'queue'
        self._filter_mode = "all"  # 'all' | 'active' | 'video' | 'audio' | 'files'
        self._search_query = ""
        self._queue_lock = asyncio.Lock()
        self._search_timer: Optional[Any] = None
        self._spinner_idx = 0
        self._spinner_timer: Optional[Any] = None
        self._aria_boot_task: Optional[asyncio.Task[None]] = None
        self._engine_health_text = "ARIA2 · FFMPEG · DENO"

    @property
    def palette(self) -> TIDMPalette:
        return get_palette(self._active_theme_id)

    def apply_and_save_theme(self, theme_id: str) -> None:
        if theme_id == self._active_theme_id:
            return
        valid = save_selected_theme(theme_id)
        self._active_theme_id = valid
        self.theme = valid
        for card in self._job_cards.values():
            card.refresh_palette(self.palette)
        self._toast(f"Theme saved: {self.palette.label}")

    def on_mouse_down(self, event: events.MouseDown) -> None:
        """Unfocus any text input ONLY when clicking genuinely outside it."""
        focused = self.focused
        # Fast path: skip hit-test overhead on every scroll/click when no input is focused
        if not isinstance(focused, Input) and self._active_view != "home":
            return
        try:
            target = self.get_widget_at(event.screen_x, event.screen_y)[0]
        except Exception:
            target = None

        if target is not None and getattr(target, "id", None) in ("paste-box", "paste-prompt"):
            self.query_one("#url-input", WindowsInput).focus()
            return

        if isinstance(focused, Input) and target is not focused:
            if target is None or not isinstance(target, (Input, Button, Checkbox, Select)):
                self.set_focus(None)

    def _switch_view(self, view: str) -> None:
        self._active_view = "queue" if view == "queue" else "home"
        home = self.query_one("#home-view", Vertical)
        queue = self.query_one("#queue-view", Vertical)
        nav_home = self.query_one("#nav-home", Button)
        nav_queue = self.query_one("#nav-queue", Button)

        if self._active_view == "queue":
            home.add_class("hidden")
            queue.add_class("visible")
            nav_home.remove_class("active-nav")
            nav_queue.add_class("active-nav")
            self.set_focus(None)
        else:
            queue.remove_class("visible")
            home.remove_class("hidden")
            nav_queue.remove_class("active-nav")
            nav_home.add_class("active-nav")
            self.query_one("#url-input", WindowsInput).focus()

    def compose(self) -> ComposeResult:
        # Minimal top nav bar with fat downward arrow mark
        with Horizontal(id="top-nav"):
            with Horizontal(id="nav-left"):
                yield Static(_NAV_ARROW, id="nav-mark")
                yield Button("HOME", id="nav-home", classes="nav-link active-nav")
                yield Button("DOWNLOADS", id="nav-queue", classes="nav-link")
                yield Button("THEMES", id="nav-theme-btn", classes="nav-link")
                yield Button("CYCLE", id="nav-cycle-btn", classes="nav-link")
            with Horizontal(id="nav-right"):
                yield Static("↓ 0 B/s", id="nav-speed")

        # ── HOME View: Calm, Aligned, Generous Negative Space ────────────
        with Vertical(id="home-view"):
            with Vertical(id="wordmark-band"):
                yield Static(_WORDMARK_WIDE, id="hero-wordmark")

            with Horizontal(id="hero-stage"):
                with Horizontal(id="hero-grid"):
                    with Vertical(id="seal-col"):
                        yield Static(_HERO_ARROW, id="seal-badge")

                    with Vertical(id="action-col"):
                        yield Static("Download video, torrents & direct files.", id="hero-headline")

                        with Horizontal(id="paste-box"):
                            yield Static("›", id="paste-prompt")
                            yield WindowsInput(
                                placeholder="paste URL, magnet:?, or .torrent path...",
                                id="url-input",
                            )

                        with Horizontal(id="cta-row"):
                            yield Button("↓  PASTE & INSPECT", id="btn-paste-inspect", classes="cta-btn")
                            yield Button("⊞  INSPECT LINK", id="btn-inspect", classes="cta-btn cta-right")

                        with Horizontal(id="clipboard-banner"):
                            yield Static("", id="clipboard-text", markup=False)
                            yield Button("USE LINK", id="btn-clip-inspect")
                            yield Button("DISMISS", id="btn-clip-dismiss")

        # ── DOWNLOADS View: Clean Scannable List (no redundant paste bar) ─
        with Vertical(id="queue-view"):
            with Horizontal(id="queue-top-bar"):
                yield Static("DOWNLOADS", id="queue-heading")
                yield Static("0 TOTAL", id="queue-summary")

            with Horizontal(id="queue-filter-bar"):
                with Horizontal(id="filter-chips"):
                    yield Button("ALL", id="flt-all", classes="filter-chip active-nav")
                    yield Button("ACTIVE", id="flt-active", classes="filter-chip")
                    yield Button("VIDEO", id="flt-video", classes="filter-chip")
                    yield Button("AUDIO", id="flt-audio", classes="filter-chip")
                    yield Button("FILES", id="flt-files", classes="filter-chip")
                yield WindowsInput(placeholder="Search downloads...", id="queue-search-input")

            with VerticalScroll(id="queue-scroll"):
                with Vertical(id="empty-state"):
                    yield Static("NO DOWNLOADS YET", id="empty-title")
                    yield Static(
                        "Go to HOME or press Ctrl+V anywhere to add a download.",
                        id="empty-sub",
                    )

        with Horizontal(id="footer-bar"):
            yield Static("checking engines...", id="seal-engines")
            yield Static("READY", id="status-toast", markup=False)
            yield Static("CTRL+A · CTRL+V · T · Q", id="key-hints")

    async def on_mount(self) -> None:
        await self.db.open()
        recovered = await self.db.recover_interrupted_jobs()

        bins = binary_status()
        ffmpeg_ok = bins["ffmpeg"] and bins["ffprobe"]
        deno_ok = bins["deno"]

        def _mark(label: str, ok: bool) -> str:
            return f"● {label}" if ok else f"○ {label}"

        def _render_health(aria_ok: bool) -> None:
            self._engine_health_text = f"{_mark('ARIA2', aria_ok)}  {_mark('FFMPEG', ffmpeg_ok)}  {_mark('DENO', deno_ok)}"
            try:
                self.query_one("#seal-engines", Static).update(self._engine_health_text)
            except Exception:
                pass

        # Show UI instantly without blocking startup on aria2c RPC boot
        _render_health(False)

        if self._enable_aria:
            async def _boot_aria() -> None:
                ok = await self.aria.start()
                _render_health(ok)

            self._aria_boot_task = asyncio.create_task(_boot_aria(), name="aria-boot")

        if self._enable_ipc:
            try:
                self.ipc = LocalIPCServer(on_enqueue=self._on_ipc_enqueue)
                await self.ipc.start()
            except Exception as exc:
                logger.warning("Could not bind local IPC server: %s", exc)
                self._toast(f"IPC disabled: {exc}")

        await self._refresh_queue()
        self._spinner_timer = self.set_interval(0.22, self._tick_spinners)

        if recovered:
            self._switch_view("queue")
            self._toast(f"Recovered {recovered} interrupted job(s) safely — click RESUME to continue.")

        launch_url = self._initial_url
        if self._from_clipboard and not launch_url:
            clip = normalize_input(await asyncio.to_thread(_read_clipboard_safe))
            if is_valid_source(clip):
                launch_url = clip

        if launch_url and is_valid_source(launch_url):
            self.query_one("#url-input", WindowsInput).value = launch_url
            asyncio.create_task(
                self._inspect_and_prompt(
                    launch_url,
                    dest_dir=self._initial_dir,
                    referer=self._initial_referer,
                    user_agent=self._initial_user_agent,
                )
            )
        else:
            clip = normalize_input(await asyncio.to_thread(_read_clipboard_safe))
            if is_valid_source(clip):
                self._clipboard_candidate = clip
                preview = clip if len(clip) <= 28 else clip[:25] + "..."
                self.query_one("#clipboard-text", Static).update(f"CLIP: {preview}")
                self.query_one("#clipboard-banner", Horizontal).add_class("visible")

    def on_resize(self) -> None:
        self._update_wordmark_for_width()

    def _update_wordmark_for_width(self) -> None:
        try:
            wm = self.query_one("#hero-wordmark", Static)
            band = self.query_one("#wordmark-band", Vertical)
            if self.size.width >= 90 and self.size.height >= 26:
                wm.update(_WORDMARK_WIDE)
                wm.styles.height = 7
                band.styles.height = 7
            else:
                wm.update(_WORDMARK_COMPACT)
                wm.styles.height = 5
                band.styles.height = 5
        except Exception:
            pass

    def _toast(self, message: str) -> None:
        try:
            self.query_one("#status-toast", Static).update(message)
        except Exception:
            pass

    def action_open_themes(self) -> None:
        self.push_screen(ThemeModal(self._active_theme_id))

    def _cycle_theme(self) -> None:
        idx = THEME_ORDER.index(self._active_theme_id) if self._active_theme_id in THEME_ORDER else 0
        next_id = THEME_ORDER[(idx + 1) % len(THEME_ORDER)]
        self.apply_and_save_theme(next_id)

    async def _on_ipc_enqueue(self, payload: dict[str, Any]) -> None:
        url = payload.get("url") or ""
        if payload.get("from_clipboard") and not url:
            clip = normalize_input(_read_clipboard_safe())
            if is_valid_source(clip):
                url = clip
        if not url:
            return
        self.call_later(
            lambda: asyncio.create_task(
                self._inspect_and_prompt(
                    url,
                    dest_dir=payload.get("dir"),
                    referer=payload.get("referer"),
                    user_agent=payload.get("user_agent"),
                )
            )
        )

    def _tick_spinners(self) -> None:
        if self._active_view != "queue":
            return
        spinning = [c for c in self._job_cards.values() if c.is_mounted and c.is_spinning()]
        if not spinning:
            return
        self._spinner_idx = (self._spinner_idx + 1) % 10
        for card in spinning:
            card.tick_spinner(self._spinner_idx)

    def _sync_queue_order(self, scroll: VerticalScroll, visible_jobs: list[DownloadJob]) -> None:
        """Ensure mounted JobCards match sorted order strictly, moving only when out of order."""
        expected_ids = [f"job-{j.id}" for j in visible_jobs]
        current_cards = [w for w in scroll.children if isinstance(w, JobCard)]
        current_ids = [w.id for w in current_cards]
        if current_ids == expected_ids:
            return
        for idx, job in enumerate(visible_jobs):
            card = self._job_cards.get(job.id)
            if card is None or not card.is_mounted:
                continue
            mounted = [w for w in scroll.children if isinstance(w, JobCard)]
            if idx < len(mounted) and mounted[idx] is card:
                continue
            if idx < len(mounted):
                scroll.move_child(card, before=mounted[idx])

    async def _on_job_updated(self, job_id: str) -> None:
        job = await self.db.get_job(job_id)
        if not job:
            return
        prev = self._all_jobs_cache.get(job_id)
        status_changed = prev is None or prev.status != job.status
        self._all_jobs_cache[job.id] = job
        card = self._job_cards.get(job_id)
        telem = self.aria.telemetry.get(job_id)
        if card is not None and card.is_mounted:
            card.update_job(job, palette=self.palette, telemetry=telem, spinner_idx=self._spinner_idx)
            if status_changed:
                sorted_all = sort_jobs(list(self._all_jobs_cache.values()))
                visible_jobs = [j for j in sorted_all if self._matches_filter(j)]
                scroll = self.query_one("#queue-scroll", VerticalScroll)
                self._sync_queue_order(scroll, visible_jobs)
        else:
            await self._refresh_queue()
        await self._update_summary_and_speed(sort_jobs(list(self._all_jobs_cache.values())))

    def _matches_filter(self, job: DownloadJob) -> bool:
        mode = self._filter_mode
        if mode == "active" and job.status not in (
            STATUS_DOWNLOADING,
            STATUS_SEEDING,
            STATUS_PAUSED,
            STATUS_INTERRUPTED,
            STATUS_FAILED,
        ):
            return False
        if mode == "video" and detect_job_category(job) != "video":
            return False
        if mode == "audio" and detect_job_category(job) != "audio":
            return False
        if mode == "files" and detect_job_category(job) not in ("zip", "doc", "app", "image", "torrent", "unknown"):
            return False
        q = self._search_query.strip().lower()
        if q:
            hay = f"{job.title} {job.url} {job.final_path or ''} {job.format_id or ''}".lower()
            if q not in hay:
                return False
        return True

    def _set_filter_mode(self, mode: str) -> None:
        self._filter_mode = mode
        for key in ("all", "active", "video", "audio", "files"):
            btn = self.query_one(f"#flt-{key}", Button)
            if key == mode:
                btn.add_class("active-nav")
            else:
                btn.remove_class("active-nav")
        asyncio.create_task(self._refresh_queue())

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "queue-search-input":
            self._search_query = event.value or ""
            # Debounce live search (120ms) so typing feels instant with zero lag
            if self._search_timer is not None:
                self._search_timer.stop()
            self._search_timer = self.set_timer(0.12, lambda: asyncio.create_task(self._refresh_queue()))

    async def _refresh_queue(self) -> None:
        async with self._queue_lock:
            all_jobs = sort_jobs(await self.db.list_jobs())
            self._all_jobs_cache = {j.id: j for j in all_jobs}
            visible_jobs = [j for j in all_jobs if self._matches_filter(j)]
            scroll = self.query_one("#queue-scroll", VerticalScroll)
            empty = self.query_one("#empty-state", Vertical)
            if not visible_jobs:
                empty.display = True
                if all_jobs:
                    self.query_one("#empty-title", Static).update("NO MATCHING DOWNLOADS")
                    self.query_one("#empty-sub", Static).update("Try another filter tab or clear the search box.")
                else:
                    self.query_one("#empty-title", Static).update("NO DOWNLOADS YET")
                    self.query_one("#empty-sub", Static).update(
                        "Go to HOME or press Ctrl+V anywhere to add a download."
                    )
            else:
                empty.display = False

            existing_ids = set(self._job_cards.keys())
            current_ids = {j.id for j in visible_jobs}

            for stale_id in existing_ids - current_ids:
                card = self._job_cards.pop(stale_id, None)
                if card:
                    await card.remove()

            for job in visible_jobs:
                telem = self.aria.telemetry.get(job.id)
                card = self._job_cards.get(job.id)
                if card is None:
                    card = JobCard(job, palette=self.palette, telemetry=telem)
                    self._job_cards[job.id] = card
                    await scroll.mount(card)
                else:
                    card.update_job(job, palette=self.palette, telemetry=telem, spinner_idx=self._spinner_idx)

            self._sync_queue_order(scroll, visible_jobs)
            await self._update_summary_and_speed(all_jobs)

    async def _update_summary_and_speed(self, jobs: Optional[list[DownloadJob]] = None) -> None:
        if jobs is None:
            jobs = await self.db.list_jobs()
        total_speed = sum(j.speed_bps for j in jobs if j.status == STATUS_DOWNLOADING)
        total_ul = sum(
            self.aria.telemetry[j.id].upload_speed_bps
            for j in jobs
            if j.status in (STATUS_DOWNLOADING, STATUS_SEEDING) and j.id in self.aria.telemetry
        )
        active = sum(1 for j in jobs if j.status == STATUS_DOWNLOADING)
        seeding = sum(1 for j in jobs if j.status == STATUS_SEEDING)
        paused = sum(1 for j in jobs if j.status in (STATUS_PAUSED, STATUS_INTERRUPTED))
        done = sum(1 for j in jobs if j.status == STATUS_DONE)
        failed = sum(1 for j in jobs if j.status == STATUS_FAILED)

        speed_txt = f"↓ {format_speed(total_speed)}"
        if total_ul > 0 or seeding > 0:
            speed_txt = f"{speed_txt}  ↑ {format_speed(total_ul)}"
        self.query_one("#nav-speed", Static).update(speed_txt)
        nav_q = self.query_one("#nav-queue", Button)
        if active > 0 or seeding > 0:
            nav_q.label = f"DOWNLOADS ({len(jobs)}) ●"
        elif jobs:
            nav_q.label = f"DOWNLOADS ({len(jobs)})"
        else:
            nav_q.label = "DOWNLOADS"

        parts = [f"{len(jobs)} TOTAL", f"{active} ACTIVE"]
        if seeding:
            parts.append(f"{seeding} SEEDING")
        parts.extend([f"{paused} PAUSED", f"{done} DONE"])
        if failed:
            parts.append(f"{failed} FAILED")
        self.query_one("#queue-summary", Static).update("  ·  ".join(parts))

    def _active_input(self) -> WindowsInput:
        return self.query_one("#url-input", WindowsInput)

    def action_paste_and_inspect(self) -> None:
        clip = normalize_input(_read_clipboard_safe())
        if not clip:
            self._toast("Clipboard is empty.")
            return
        self._active_input().value = clip
        asyncio.create_task(self._inspect_and_prompt(clip))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "url-input":
            raw = normalize_input(event.value)
            if raw:
                asyncio.create_task(self._inspect_and_prompt(raw))

    def _handle_action_id(self, bid: str) -> None:
        if bid == "nav-home":
            self._switch_view("home")
        elif bid == "nav-queue":
            self._switch_view("queue")
        elif bid.startswith("flt-"):
            self._set_filter_mode(bid.split("flt-", 1)[1])
        elif bid == "nav-theme-btn":
            self.action_open_themes()
        elif bid == "nav-cycle-btn":
            self._cycle_theme()
        elif bid == "btn-inspect":
            inp = self.query_one("#url-input", WindowsInput)
            raw = normalize_input(inp.value)
            if not raw:
                self._toast("Enter a URL, magnet link, or .torrent path first.")
                inp.focus()
                return
            asyncio.create_task(self._inspect_and_prompt(raw))
        elif bid == "btn-paste-inspect":
            self.action_paste_and_inspect()
        elif bid == "btn-clip-inspect":
            self.query_one("#clipboard-banner", Horizontal).remove_class("visible")
            if self._clipboard_candidate:
                self.query_one("#url-input", WindowsInput).value = self._clipboard_candidate
                asyncio.create_task(self._inspect_and_prompt(self._clipboard_candidate))
        elif bid == "btn-clip-dismiss":
            self.query_one("#clipboard-banner", Horizontal).remove_class("visible")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id:
            self._handle_action_id(event.button.id)

    async def _inspect_and_prompt(
        self,
        raw_source: str,
        dest_dir: Optional[str] = None,
        referer: Optional[str] = None,
        user_agent: Optional[str] = None,
        force_direct: bool = False,
    ) -> None:
        source = normalize_input(raw_source)
        if not is_valid_source(source):
            self._toast("Invalid source. Use http(s)://, magnet:?, or an existing .torrent file path.")
            return

        self.query_one("#clipboard-banner", Horizontal).remove_class("visible")
        loading = LoadingModal(source)
        self.push_screen(loading)
        try:
            kwargs: dict[str, Any] = {"referer": referer, "force_direct": force_direct}
            if user_agent:
                kwargs["user_agent"] = user_agent
            info = await inspect_source(source, **kwargs)
        except Exception as exc:
            await loading.dismiss()
            self._toast(f"Inspect failed: {exc}")
            return
        await loading.dismiss()

        resolved_dir = str(DEFAULT_DOWNLOAD_DIR)
        if dest_dir:
            try:
                resolved_dir = str(validate_destination_dir(dest_dir))
            except ValueError as exc:
                self._toast(str(exc))

        def _on_modal_closed(result: Optional[dict[str, Any]]) -> None:
            if not result:
                return
            if result.get("action") == "retry_direct":
                asyncio.create_task(
                    self._inspect_and_prompt(
                        source,
                        dest_dir=dest_dir,
                        referer=referer,
                        user_agent=user_agent,
                        force_direct=True,
                    )
                )
                return
            if result.get("action") == "start":
                asyncio.create_task(self._start_download_from_modal(result))

        self.push_screen(
            InspectModal(info=info, default_dir=resolved_dir, aria_engine=self.aria if self.aria.is_healthy else None),
            _on_modal_closed,
        )

    async def _start_download_from_modal(self, payload: dict[str, Any]) -> None:
        info: InspectionResult = payload["info"]
        opts = dict(payload.get("options") or {})
        opts["last_active_at"] = time.time()
        job = DownloadJob(
            id=new_job_id(),
            url=info.source,
            engine=info.engine,
            title=info.title,
            dest_dir=payload["dest_dir"],
            format_id=payload.get("format_id"),
            status=STATUS_PAUSED,
            total_bytes=int(info.total_bytes or 0),
            referer=info.referer,
            user_agent=info.user_agent,
            thumbnail_path=info.thumbnail_path,
            options=opts,
        )
        await self.db.add_job(job)
        await self._refresh_queue()
        self.query_one("#url-input", WindowsInput).value = ""
        self._switch_view("queue")

        try:
            if job.engine == "ytdlp":
                await self.ytdlp.start_or_resume(job.id)
                self._toast(f"Started MEDIA download: {job.title}")
            else:
                if not self.aria.is_healthy:
                    ok = await self.aria.start()
                    if not ok:
                        raise RuntimeError("aria2c daemon is unavailable. Run setup.ps1 to install ./bin/aria2c.exe.")
                if info.kind == "torrent":
                    await self.aria.add_torrent(job, job.options.get("selected_files"))
                else:
                    await self.aria.add_direct(job, int(job.options.get("connections", 16)))
                self._toast(f"Started {info.kind.upper()} download: {job.title}")
        except Exception as exc:
            await self.db.update_job(job.id, status=STATUS_FAILED, error_msg=str(exc)[:200])
            await self._on_job_updated(job.id)
            self._toast(f"Failed to start download: {exc}")

    async def on_job_card_action(self, event: JobCard.Action) -> None:
        job = await self.db.get_job(event.job_id)
        if not job:
            return
        act = event.action

        if act == "pause":
            if job.engine == "ytdlp":
                await self.ytdlp.pause(job.id)
            else:
                await self.aria.pause(job.id)
            self._toast(f"Paused: {job.title}")
        elif act == "stop_seeding":
            await self.aria.stop_seeding(job.id)
            self._toast(f"Stopped seeding: {job.title}")
        elif act == "toggle_seeding":
            new_allow = not bool(job.options.get("allow_seeding", False))
            msg = await self.aria.set_allow_seeding(job.id, new_allow)
            self._toast(msg)
        elif act == "resume":
            try:
                if job.engine == "ytdlp":
                    await self.ytdlp.start_or_resume(job.id)
                else:
                    if not self.aria.is_healthy:
                        await self.aria.start()
                    await self.aria.resume(job.id)
                self._toast(f"Resumed: {job.title}")
            except Exception as exc:
                self._toast(f"Resume failed: {exc}")
        elif act == "wipe_retry":
            try:
                if job.engine == "ytdlp":
                    await self.ytdlp.wipe_and_retry(job.id)
                else:
                    await self.aria.wipe_and_retry(job.id)
                self._toast(f"Wiped partial data & restarted: {job.title}")
            except Exception as exc:
                self._toast(f"Retry failed: {exc}")
        elif act == "open_folder":
            target = job.final_path or job.dest_dir
            try:
                opened = _open_folder_safely(target)
                self._toast(f"Opened folder: {opened}")
            except Exception as exc:
                self._toast(f"Could not open folder: {exc}")
        elif act == "check_file":
            from app.core.env import format_bytes

            target_str = job.final_path or ""
            p = Path(target_str) if target_str else None
            card = self._job_cards.get(job.id)
            if p and p.exists():
                sz = format_bytes(p.stat().st_size) if p.is_file() else "folder"
                msg = f"● File present on disk ({sz})"
                if card:
                    card.show_check_result(True, msg)
                self._toast(f"Present: {p.name} ({sz})")
            else:
                msg = "○ File moved or no longer at saved path"
                if card:
                    card.show_check_result(False, msg)
                self._toast(f"Not found at saved path: {job.title}")
        elif act == "delete":
            msg = (
                f"Remove '{job.title}' from Downloads?\n\n"
                "Incomplete staging data inside ./data/staging/ will be cleaned up.\n"
                "Completed files inside your Downloads folder are NEVER deleted."
            )

            def _on_confirm(confirmed: bool) -> None:
                if confirmed:
                    asyncio.create_task(self._delete_job_confirmed(job))

            self.push_screen(ConfirmModal("REMOVE FROM DOWNLOADS", msg, confirm_label="REMOVE"), _on_confirm)

    async def _delete_job_confirmed(self, job: DownloadJob) -> None:
        if job.engine == "ytdlp":
            await self.ytdlp.remove_staging(job.id)
        else:
            await self.aria.remove_from_aria2(job)
        await self.db.delete_job(job.id)
        await self._refresh_queue()
        self._toast(f"Removed (finished files kept safe): {job.title}")

    async def graceful_shutdown(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        if self._spinner_timer is not None:
            self._spinner_timer.stop()
            self._spinner_timer = None
        if self._aria_boot_task and not self._aria_boot_task.done():
            self._aria_boot_task.cancel()
            try:
                await self._aria_boot_task
            except asyncio.CancelledError:
                pass
        self._aria_boot_task = None
        try:
            await self.ytdlp.shutdown_all()
        except Exception as exc:
            logger.debug("ytdlp shutdown error: %s", exc)
        try:
            await self.aria.shutdown()
        except Exception as exc:
            logger.debug("aria2 shutdown error: %s", exc)
        try:
            if self.ipc is not None:
                await self.ipc.stop()
        except Exception as exc:
            logger.debug("ipc shutdown error: %s", exc)
        try:
            await self.db.close()
        except Exception as exc:
            logger.debug("db close error: %s", exc)

    async def on_unmount(self) -> None:
        await self.graceful_shutdown()
