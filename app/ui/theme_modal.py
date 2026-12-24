"""Scrollable minimal Theme Picker modal matching TIDM's flat editorial UI (40 themes)."""

from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from app.core.themes import PALETTES, THEME_ORDER, TIDMPalette


def _hex_luminance(hx: str) -> float:
    cleaned = hx.strip().lstrip("#")
    if len(cleaned) != 6:
        return 0.0
    rgb = []
    for i in (0, 2, 4):
        c = int(cleaned[i:i + 2], 16) / 255.0
        rgb.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]


def _theme_group(pal: TIDMPalette) -> str:
    if pal.bg.upper() == "#000000":
        return "black"
    lum = _hex_luminance(pal.bg)
    if lum < 0.04:
        return "dark"
    if lum < 0.50:
        return "mid"
    return "light"


def _render_swatch(palette: TIDMPalette) -> Text:
    t = Text()
    t.append("███", style=palette.bg)
    t.append(" ", style="")
    t.append("███", style=palette.fg)
    t.append(" ", style="")
    t.append("██", style=palette.diff_bg)
    t.append(" ", style="")
    t.append("██", style=palette.ok)
    return t


class ThemeModal(ModalScreen[str | None]):
    """Select one of TIDM's 40 aesthetic color themes (saved to ./data/settings.json)."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, current_theme_id: str) -> None:
        super().__init__()
        self._current = current_theme_id
        self._filter = "all"

    def compose(self) -> ComposeResult:
        with Vertical(id="theme-dialog"):
            with Horizontal(id="theme-header"):
                yield Static(f"THEMES ({len(THEME_ORDER)})", id="theme-title")
                yield Static("scroll · saved automatically", id="theme-subtitle")

            with Horizontal(id="theme-filters"):
                for key, label in (
                    ("all", "ALL"),
                    ("black", "PURE BLACK"),
                    ("dark", "DARK"),
                    ("mid", "MID"),
                    ("light", "LIGHT"),
                ):
                    cls = "filter-chip active-nav" if key == "all" else "filter-chip"
                    yield Button(label, id=f"tflt-{key}", classes=cls)

            with VerticalScroll(id="theme-list"):
                for tid in THEME_ORDER:
                    pal = PALETTES[tid]
                    is_active = tid == self._current
                    row_cls = "theme-row active" if is_active else "theme-row"
                    with Horizontal(classes=row_cls, id=f"trow-{tid}"):
                        yield Static(_render_swatch(pal), classes="theme-swatch")
                        yield Static(pal.label, classes="theme-name")
                        yield Static(pal.desc, classes="theme-desc")
                        btn_lbl = "● ACTIVE" if is_active else "APPLY"
                        btn_cls = "theme-btn selected" if is_active else "theme-btn"
                        yield Button(btn_lbl, id=f"apply-theme-{tid}", classes=btn_cls)

            with Horizontal(id="theme-footer"):
                yield Button("CLOSE", id="theme-done")

    def _apply_filter(self, group: str) -> None:
        self._filter = group
        for key in ("all", "black", "dark", "mid", "light"):
            btn = self.query_one(f"#tflt-{key}", Button)
            if key == group:
                btn.add_class("active-nav")
            else:
                btn.remove_class("active-nav")

        shown = 0
        for tid in THEME_ORDER:
            pal = PALETTES[tid]
            visible = group == "all" or _theme_group(pal) == group
            row = self.query_one(f"#trow-{tid}", Horizontal)
            row.display = visible
            if visible:
                shown += 1
        title_lbl = f"THEMES ({shown})" if group == "all" else f"THEMES · {group.upper()} ({shown})"
        self.query_one("#theme-title", Static).update(title_lbl)

    def action_cancel(self) -> None:
        self.dismiss(self._current)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "theme-done":
            self.dismiss(self._current)
            return
        if bid.startswith("tflt-"):
            self._apply_filter(bid.split("tflt-", 1)[1])
            return
        if bid.startswith("apply-theme-"):
            tid = bid.split("apply-theme-", 1)[1]
            if tid in PALETTES:
                self._current = tid
                self.app.apply_and_save_theme(tid)  # type: ignore[attr-defined]
                for other_id in THEME_ORDER:
                    row = self.query_one(f"#trow-{other_id}", Horizontal)
                    btn = self.query_one(f"#apply-theme-{other_id}", Button)
                    if other_id == tid:
                        row.add_class("active")
                        btn.label = "● ACTIVE"
                        btn.add_class("selected")
                    else:
                        row.remove_class("active")
                        btn.label = "APPLY"
                        btn.remove_class("selected")
