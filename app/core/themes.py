"""40 curated aesthetic themes — pure black OLED, unique dark, mid-tone & light palettes."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

from textual.theme import Theme

from app.core.env import DATA_DIR, ensure_portable_dirs

SETTINGS_PATH = DATA_DIR / "settings.json"
DEFAULT_THEME_ID = "paper"


@dataclass(frozen=True)
class TIDMPalette:
    id: str
    label: str
    desc: str
    dark: bool
    bg: str
    fg: str
    surface: str
    surface_alt: str
    muted: str
    border: str
    diff_bg: str
    diff_fg: str
    input_bg: str
    input_fg: str
    ok: str
    warn: str
    err: str
    track: str

    def to_textual_theme(self) -> Theme:
        return Theme(
            name=self.id,
            primary=self.fg,
            secondary=self.muted,
            accent=self.fg,
            foreground=self.fg,
            background=self.bg,
            surface=self.surface,
            panel=self.surface_alt,
            success=self.ok,
            warning=self.warn,
            error=self.err,
            dark=self.dark,
            variables={
                "muted-ink": self.muted,
                "hairline": self.border,
                "diff-bg": self.diff_bg,
                "diff-fg": self.diff_fg,
                "input-bg": self.bg,
                "input-fg": self.fg,
                "btn-solid-bg": self.fg,
                "btn-solid-fg": self.bg,
                "status-ok": self.ok,
                "status-warn": self.warn,
                "status-err": self.err,
                "bar-track": self.track,
                "block-cursor-foreground": self.bg,
                "block-cursor-background": self.fg,
                "footer-background": self.bg,
                "footer-foreground": self.fg,
                "input-cursor-background": self.fg,
                "input-cursor-foreground": self.bg,
                "input-selection-background": self.fg,
                "input-selection-foreground": self.bg,
            },
        )


def _pal(
    tid: str,
    label: str,
    desc: str,
    dark: bool,
    bg: str,
    fg: str,
    surface: str,
    surface_alt: str,
    muted: str,
    border: str,
    diff_bg: str,
    diff_fg: str,
    ok: str,
    warn: str,
    err: str,
    track: str,
) -> TIDMPalette:
    return TIDMPalette(
        id=tid, label=label, desc=desc, dark=dark,
        bg=bg, fg=fg, surface=surface, surface_alt=surface_alt,
        muted=muted, border=border, diff_bg=diff_bg, diff_fg=diff_fg,
        input_bg=bg, input_fg=fg, ok=ok, warn=warn, err=err, track=track,
    )


PALETTES: dict[str, TIDMPalette] = {
    # ── B/W & Reference Originals ─────────────────────────────────────────
    "paper": _pal(
        "paper", "PAPER", "Gallery B/W (default)", False,
        "#E1E1E1", "#1D1D1D", "#D6D6D6", "#C9C9C9", "#555555", "#9E9E9E",
        "#CFCFCF", "#1D1D1D", "#0B7A37", "#9C5700", "#B81D1D", "#BFBFBF",
    ),
    "obsidian": _pal(
        "obsidian", "OBSIDIAN", "Matte dark monochrome", True,
        "#101010", "#EAEAEA", "#1B1B1B", "#262626", "#8C8C8C", "#3E3E3E",
        "#232323", "#EAEAEA", "#00E066", "#FFB020", "#FF4D4D", "#2E2E2E",
    ),
    "volt": _pal(
        "volt", "VOLT", "Electric yellow + ink", False,
        "#F0FB29", "#1D1D1D", "#E2ED22", "#CED91B", "#4E5312", "#9DA612",
        "#ABE2FF", "#1D1D1D", "#0A6B2F", "#8A4500", "#AD1212", "#C5D018",
    ),
    "acid": _pal(
        "acid", "ACID", "Lime acid + deep indigo", False,
        "#DFFB6B", "#2E2069", "#D1EE5E", "#C0DD4E", "#534685", "#8CA13B",
        "#A5E2A0", "#2E2069", "#145E3B", "#7A3E00", "#A11432", "#B6D24A",
    ),
    "cobalt": _pal(
        "cobalt", "COBALT", "Electric blue + white", True,
        "#0F04D6", "#E3E3E3", "#0B03B2", "#1910EB", "#A39EF5", "#463EE8",
        "#541D00", "#F5F5F5", "#5CFF9D", "#FFD166", "#FF6B6B", "#2920DC",
    ),
    # ── Editorial & Film Palettes ─────────────────────────────────────────
    "swiss": _pal(
        "swiss", "SWISS", "Crisp white + jet black", False,
        "#F7F7F5", "#111111", "#ECECE8", "#DFDFDA", "#5C5C58", "#B8B8B2",
        "#FFD6D1", "#111111", "#0F7A3D", "#9B5900", "#C81E1E", "#D5D5CE",
    ),
    "espresso": _pal(
        "espresso", "ESPRESSO", "Warm cream + dark roast", False,
        "#F3ECE1", "#2A1F18", "#E9DFD0", "#DDD0BC", "#6E5A4C", "#B8A593",
        "#DFD1BF", "#2A1F18", "#2B6B3F", "#9E5B08", "#A82424", "#D4C4B0",
    ),
    "matcha": _pal(
        "matcha", "MATCHA", "Soft sage + forest ink", False,
        "#DCE5D5", "#1F3022", "#CFDBC7", "#C1CFB8", "#506453", "#8FA18C",
        "#C4D4B8", "#1F3022", "#146B3A", "#8C5400", "#A82929", "#B7C7AE",
    ),
    "sakura": _pal(
        "sakura", "SAKURA", "Dusty blush + plum ink", False,
        "#F5E6EA", "#2B1C24", "#ECD7DD", "#E2C7CF", "#6E5361", "#BEA0AE",
        "#E8CDD5", "#2B1C24", "#1B6E47", "#945200", "#B31F3F", "#D9BAC5",
    ),
    "terracotta": _pal(
        "terracotta", "CLAY", "Terracotta + bone white", True,
        "#B9432B", "#FAF4E8", "#A63922", "#91301C", "#EED2C6", "#D97C67",
        "#7A2515", "#FAF4E8", "#7CFFAE", "#FFE082", "#FFD1D1", "#8F311D",
    ),
    "lavender": _pal(
        "lavender", "LAVENDER", "Soft lilac + charcoal", False,
        "#E6E1F2", "#231E33", "#DAD3EC", "#CDC3E3", "#5F5678", "#A89EC2",
        "#D0C7E8", "#231E33", "#1A6B46", "#8F5100", "#B02040", "#C4B9DC",
    ),
    "sand": _pal(
        "sand", "SAND", "Desert dune + slate ink", False,
        "#E8DEC8", "#26231D", "#DDD1B7", "#D1C2A3", "#68604F", "#A99B80",
        "#D5C7AA", "#26231D", "#1E6B3C", "#8F4F00", "#A82626", "#C7B89A",
    ),
    # ── Dark Coding & CRT Palettes ────────────────────────────────────────
    "nord": _pal(
        "nord", "NORD", "Arctic slate + frost", True,
        "#1E242E", "#E2E8F0", "#262D3A", "#303949", "#8E9BAE", "#434E63",
        "#2D3646", "#E2E8F0", "#8FBC8F", "#EBCB8B", "#E06C75", "#354052",
    ),
    "tokyo": _pal(
        "tokyo", "TOKYO", "Deep indigo + soft ice", True,
        "#16161E", "#C8D3F5", "#1F2335", "#292E42", "#7A88B8", "#3B4261",
        "#24283B", "#C8D3F5", "#73DACA", "#FFC777", "#FF757F", "#2F354D",
    ),
    "gruvbox": _pal(
        "gruvbox", "GRUVBOX", "Retro dark + parchment", True,
        "#1D2021", "#EBDBB2", "#282828", "#32302F", "#A89984", "#504945",
        "#32302F", "#EBDBB2", "#B8BB26", "#FABD2F", "#FB4934", "#3C3836",
    ),
    "catppuccin": _pal(
        "catppuccin", "MOCHA", "Velvet mocha + lilac", True,
        "#1E1E2E", "#CDD6F4", "#26263A", "#313244", "#9399B2", "#45475A",
        "#313244", "#CDD6F4", "#A6E3A1", "#F9E2AF", "#F38BA8", "#3B3D52",
    ),
    "phosphor": _pal(
        "phosphor", "PHOSPHOR", "Classic CRT matrix", True,
        "#060D08", "#7CFFA6", "#0B1910", "#112618", "#439962", "#1F5231",
        "#102418", "#A6FFC4", "#7CFFA6", "#FFE066", "#FF5E5E", "#153621",
    ),
    "amber": _pal(
        "amber", "AMBER", "Vintage amber terminal", True,
        "#120C06", "#FFB84D", "#1C130A", "#261A0E", "#A67632", "#573C18",
        "#26180B", "#FFD180", "#8BE08B", "#FFD166", "#FF6B57", "#332212",
    ),
    # ── Pure Black OLED (#000000) ─────────────────────────────────────────
    "oled": _pal(
        "oled", "OLED", "Pure black + crisp white", True,
        "#000000", "#FFFFFF", "#0E0E0E", "#1A1A1A", "#8F8F8F", "#333333",
        "#1C1C1C", "#FFFFFF", "#00F58A", "#FFD23F", "#FF4D6D", "#262626",
    ),
    "infrared": _pal(
        "infrared", "INFRARED", "Pure black + thermal red", True,
        "#000000", "#FF5A36", "#120604", "#210B07", "#C2604A", "#571E14",
        "#290D07", "#FFD2C7", "#5EFFA1", "#FFD166", "#FF9A8B", "#33120C",
    ),
    "ultraviolet": _pal(
        "ultraviolet", "UV LAMP", "Pure black + electric violet", True,
        "#000000", "#C99BFF", "#0E0814", "#1B1026", "#9A74C4", "#452A63",
        "#1E1130", "#EFE3FF", "#4AFFD2", "#FFE066", "#FF6B8B", "#2A1B3D",
    ),
    "eclipse": _pal(
        "eclipse", "ECLIPSE", "Pure black + solar gold", True,
        "#000000", "#F5CB7A", "#120E06", "#21190B", "#B39256", "#544222",
        "#241C0B", "#FFF0CC", "#67E8A5", "#FFE066", "#FF7070", "#302612",
    ),
    # ── Unique Dark Combinations ──────────────────────────────────────────
    "oxblood": _pal(
        "oxblood", "OXBLOOD", "Deep wine + bone cream", True,
        "#2B0910", "#F7DFD4", "#3B1019", "#4D1723", "#C7969E", "#752F3E",
        "#521826", "#FFF0E8", "#74F2B3", "#FFD166", "#FF8FA3", "#612130",
    ),
    "abyss": _pal(
        "abyss", "ABYSS", "Petrol teal + seafoam", True,
        "#072426", "#C8F7EC", "#0C3133", "#124042", "#7ABFB5", "#276669",
        "#4F221A", "#FFE3DC", "#68FFB3", "#FFD966", "#FF8070", "#1E5254",
    ),
    "pine": _pal(
        "pine", "PINE", "Deep conifer + butter", True,
        "#0E2118", "#F2E6A0", "#142E22", "#1D3D2D", "#9FB087", "#35614A",
        "#26422C", "#FFF6C7", "#7BFFB0", "#FFD45C", "#FF8075", "#284F3C",
    ),
    "plum": _pal(
        "plum", "PLUM", "Aubergine + neon peach", True,
        "#1E0F26", "#FFB38A", "#2B1636", "#381E45", "#BF8CB8", "#5E3769",
        "#421F3B", "#FFE0CC", "#73F5BE", "#FFE07D", "#FF7090", "#4A2959",
    ),
    "foundry": _pal(
        "foundry", "FOUNDRY", "Gunmetal + molten copper", True,
        "#1A1E24", "#FF9248", "#232830", "#2D343E", "#99A3B2", "#475161",
        "#362519", "#FFD9BA", "#6CEB9D", "#FFE066", "#FF6B6B", "#3B4452",
    ),
    "velvet": _pal(
        "velvet", "VELVET", "Royal indigo + hot rose", True,
        "#181140", "#FFA8CC", "#221854", "#2E216E", "#A69AD9", "#4B3B96",
        "#421B4D", "#FFE0EE", "#6BFFBD", "#FFD966", "#FF6E88", "#3B2D7D",
    ),
    # ── Unique Mid-Tone / Poster Combinations ─────────────────────────────
    "bauhaus": _pal(
        "bauhaus", "BAUHAUS", "Ochre mustard + deep navy", False,
        "#DBA825", "#131722", "#CE9C1E", "#BF9019", "#4C3B0C", "#9A7410",
        "#1E458A", "#F7F7F5", "#0B5C2F", "#5E2B00", "#8C1212", "#B58918",
    ),
    "terazzo": _pal(
        "terazzo", "TERAZZO", "Mineral teal + peach", True,
        "#255250", "#FFE5D4", "#1E4543", "#2D6360", "#B5D6CE", "#4B8581",
        "#6E3B2B", "#FFF0E6", "#7EFFBE", "#FFE07D", "#FF9E9E", "#3B706D",
    ),
    "denim": _pal(
        "denim", "DENIM", "Indigo twill + marigold", True,
        "#233754", "#FFD573", "#1C2D45", "#2B4466", "#A6BBE0", "#4A6994",
        "#4D3B16", "#FFF2CF", "#7DF5B8", "#FFE694", "#FF8F8F", "#38547D",
    ),
    "pistachio": _pal(
        "pistachio", "PISTACHIO", "Gelato green + oxblood", False,
        "#B0C291", "#381219", "#A3B682", "#95A974", "#4B4230", "#768A58",
        "#E6D3B3", "#381219", "#175930", "#6B3800", "#85101F", "#8C9E6E",
    ),
    "kino": _pal(
        "kino", "KINO", "Cinema crimson + cream", True,
        "#B8271E", "#FFF5E6", "#A32018", "#8F1A13", "#F5CFC6", "#DE6459",
        "#5E100B", "#FFF5E6", "#8BFFBC", "#FFE885", "#FFD4D4", "#821811",
    ),
    "blueprint": _pal(
        "blueprint", "BLUEPRINT", "Drafting blue + chalk", True,
        "#17467D", "#F0F7FF", "#123A69", "#1E5494", "#B0CCF0", "#477BB8",
        "#0E2A4D", "#FFFFFF", "#7AFFBE", "#FFE380", "#FF9999", "#2D64A6",
    ),
    # ── Unique Light / Risograph Combinations ─────────────────────────────
    "verdigris": _pal(
        "verdigris", "VERDIGRIS", "Vellum + peacock teal", False,
        "#F3EBDC", "#0F4D52", "#E8DEC9", "#DCD0B6", "#456B6E", "#B2A890",
        "#CBE0DC", "#0F4D52", "#14663B", "#8C4A00", "#A61C2B", "#CFC3AA",
    ),
    "margarine": _pal(
        "margarine", "ZINE", "Butter yellow + cobalt", False,
        "#FFF3B3", "#1A2B8A", "#F5E79F", "#E8D98B", "#4B568A", "#C4B466",
        "#D4DBFF", "#1A2B8A", "#0D6639", "#8A4500", "#AD172E", "#DBD084",
    ),
    "sherbet": _pal(
        "sherbet", "SHERBET", "Spearmint + plum ink", False,
        "#D7F7EC", "#590F38", "#C8EDE0", "#B7E0D1", "#6F445E", "#8DC4B2",
        "#F7D2E4", "#590F38", "#0F663C", "#8A4200", "#A81330", "#A8D4C5",
    ),
    "apricot": _pal(
        "apricot", "APRICOT", "Sun peach + petrol slate", False,
        "#FDE2CF", "#17343D", "#F5D4BD", "#EBC4A9", "#4D6066", "#C9A58D",
        "#CBE3E6", "#17343D", "#14663D", "#8F4700", "#A81E2D", "#DEC0AB",
    ),
    "broadsheet": _pal(
        "broadsheet", "PRESS", "Newsprint + crimson ink", False,
        "#DCD9D0", "#731111", "#D0CCC2", "#C4BFB4", "#6E4A4A", "#9E978B",
        "#E6CBCB", "#731111", "#165E33", "#854500", "#9E0F1E", "#BDB8AC",
    ),
    "cerulean": _pal(
        "cerulean", "CERULEAN", "Powder sky + roasted umber", False,
        "#D6ECFA", "#382112", "#C6E2F5", "#B5D6ED", "#5E4F45", "#8FB8D4",
        "#F2DEC7", "#382112", "#146338", "#854700", "#A31C24", "#A6CBE3",
    ),
}

THEME_ORDER: tuple[str, ...] = (
    # Pure black OLED & reference originals
    "oled", "infrared", "ultraviolet", "eclipse",
    "paper", "obsidian", "swiss", "volt", "acid", "cobalt",
    # Unique dark combinations
    "oxblood", "abyss", "pine", "plum", "foundry", "velvet",
    # Unique mid-tone / poster combinations
    "bauhaus", "terazzo", "denim", "pistachio", "kino", "blueprint", "terracotta",
    # Unique light / risograph combinations
    "verdigris", "margarine", "sherbet", "apricot", "broadsheet", "cerulean",
    "espresso", "matcha", "sakura", "lavender", "sand",
    # Classic editor & CRT palettes
    "nord", "tokyo", "gruvbox", "catppuccin", "phosphor", "amber",
)


def get_palette(theme_id: str | None) -> TIDMPalette:
    if theme_id and theme_id in PALETTES:
        return PALETTES[theme_id]
    return PALETTES[DEFAULT_THEME_ID]


def load_settings() -> dict[str, Any]:
    ensure_portable_dirs()
    if not SETTINGS_PATH.is_file():
        return {"theme": DEFAULT_THEME_ID}
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"theme": DEFAULT_THEME_ID}
        if data.get("theme") not in PALETTES:
            data["theme"] = DEFAULT_THEME_ID
        return data
    except Exception:
        return {"theme": DEFAULT_THEME_ID}


def save_settings(updates: dict[str, Any]) -> dict[str, Any]:
    ensure_portable_dirs()
    current = load_settings()
    current.update(updates)
    if current.get("theme") not in PALETTES:
        current["theme"] = DEFAULT_THEME_ID
    tmp = SETTINGS_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(current, indent=2), encoding="utf-8")
    os.replace(tmp, SETTINGS_PATH)
    return current


def load_saved_theme() -> str:
    return str(load_settings().get("theme") or DEFAULT_THEME_ID)


def save_selected_theme(theme_id: str) -> str:
    valid = theme_id if theme_id in PALETTES else DEFAULT_THEME_ID
    save_settings({"theme": valid})
    return valid
