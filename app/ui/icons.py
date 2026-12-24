"""Theme-matched high-resolution Nerd Font icon PNG generator for Download cards.

Because a terminal uses one configured font across all cells, we rasterize real
Nerd Font glyphs directly via Pillow into cached crisp PNGs (./data/thumbs/icons/)
displayed via textual-image, leaving the entire rest of the UI in the user's
default terminal font. Falls back cleanly to anti-aliased Pillow vector icons
or single Unicode glyphs if no Nerd Font is installed.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

from app.core.env import THUMBS_DIR, ensure_portable_dirs
from app.core.themes import TIDMPalette

logger = logging.getLogger("tidm.icons")

ICONS_CACHE_DIR: Path = THUMBS_DIR / "icons"

# Exact verified glyphs from FontAwesome / Nerd Font
_NERD_GLYPHS: dict[str, str] = {
    "video": "\uf03d",    # fa-video-camera
    "audio": "\uf001",    # fa-music (beamed notes ♫)
    "image": "\uf03e",    # fa-image (mountain + sun)
    "zip": "\uf1c6",      # fa-file-archive
    "doc": "\uf15c",      # fa-file-text
    "app": "\uf1b2",      # fa-cube
    "torrent": "\uf076",  # fa-magnet
    "unknown": "?",
}

_CATEGORY_LABELS: dict[str, str] = {
    "video": "VIDEO",
    "audio": "AUDIO",
    "image": "IMAGE",
    "zip": "ZIP",
    "doc": "DOC",
    "app": "APP",
    "torrent": "P2P",
    "unknown": "FILE",
}

_FALLBACK_TEXT_GLYPHS: dict[str, str] = {
    "video": "▶",
    "audio": "♫",
    "image": "▣",
    "zip": "▤",
    "doc": "≡",
    "app": "◈",
    "torrent": "⇅",
    "unknown": "?",
}

_CACHED_NF_PATH: Optional[Path] = None
_NF_SEARCHED = False


def category_label(category: str) -> str:
    return _CATEGORY_LABELS.get(category, "FILE")


def fallback_glyph(category: str) -> str:
    return _FALLBACK_TEXT_GLYPHS.get(category, "?")


def _find_nerd_font() -> Optional[Path]:
    """Locate an installed Nerd Font once per process (read-only lookup)."""
    global _CACHED_NF_PATH, _NF_SEARCHED
    if _NF_SEARCHED:
        return _CACHED_NF_PATH
    _NF_SEARCHED = True

    search_dirs: list[Path] = []
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        search_dirs.append(Path(local_app) / "Microsoft" / "Windows" / "Fonts")
    windir = os.environ.get("WINDIR")
    if windir:
        search_dirs.append(Path(windir) / "Fonts")
    home = Path.home()
    search_dirs.extend(
        [
            home / ".local" / "share" / "fonts",
            home / "Library" / "Fonts",
            Path("/usr/share/fonts"),
        ]
    )

    preferred = (
        "NaverionMonoNerdFont-Regular.ttf",
        "JetBrainsMonoNerdFont-Regular.ttf",
        "HackNerdFont-Regular.ttf",
        "FiraCodeNerdFont-Regular.ttf",
        "MesloLGSNerdFont-Regular.ttf",
        "CaskaydiaCoveNerdFont-Regular.ttf",
    )
    for d in search_dirs:
        if not d.is_dir():
            continue
        for name in preferred:
            cand = d / name
            if cand.is_file():
                _CACHED_NF_PATH = cand
                return cand
        # Fuzzy match any *NerdFont*.ttf/.otf
        for pattern in ("*NerdFont*.ttf", "*NerdFont*.otf", "*NF*.ttf"):
            hits = sorted(d.glob(pattern))
            if hits:
                _CACHED_NF_PATH = hits[0]
                return hits[0]
    return None


def _hex_to_rgb(hx: str) -> tuple[int, int, int]:
    cleaned = hx.strip().lstrip("#")
    if len(cleaned) != 6:
        return (234, 234, 234)
    return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))


def _draw_vector_fallback(draw: ImageDraw.ImageDraw, category: str, w: int, h: int, fg: tuple[int, int, int]) -> None:
    """Crisp 4x supersampled vector fallback if no Nerd Font is installed."""
    cx, cy = w / 2.0, h / 2.0
    if category == "video":
        draw.polygon([(cx - 48, cy - 58), (cx - 48, cy + 58), (cx + 62, cy)], fill=fg)
    elif category == "image":
        draw.rectangle([cx - 72, cy - 54, cx + 72, cy + 54], outline=fg, width=12)
        draw.ellipse([cx - 44, cy - 32, cx - 18, cy - 6], fill=fg)
        draw.polygon([(cx - 54, cy + 38), (cx - 8, cy - 12), (cx + 26, cy + 20), (cx + 54, cy - 6), (cx + 54, cy + 38)], fill=fg)
    elif category == "doc":
        draw.rectangle([cx - 52, cy - 66, cx + 52, cy + 66], outline=fg, width=12)
        for dy in (-26, 0, 26):
            draw.line([(cx - 28, cy + dy), (cx + 28, cy + dy)], fill=fg, width=10)
    elif category == "zip":
        draw.rectangle([cx - 52, cy - 66, cx + 52, cy + 66], outline=fg, width=12)
        for dy in (-44, -22, 0, 22):
            draw.rectangle([cx - 10, cy + dy, cx + 10, cy + dy + 12], fill=fg)
    else:
        draw.ellipse([cx - 56, cy - 56, cx + 56, cy + 56], outline=fg, width=12)


_ICON_PATH_CACHE: dict[tuple[str, str], Path] = {}


def get_category_icon_png(category: str, palette: TIDMPalette) -> Optional[Path]:
    """Return cached theme-matched 80x60 (exact 1:1 native 8x3 cell) PNG icon for fast scrolling."""
    cat = category if category in _NERD_GLYPHS else "unknown"
    cache_key = (palette.id, cat)
    cached = _ICON_PATH_CACHE.get(cache_key)
    if cached is not None:
        return cached

    ensure_portable_dirs()
    ICONS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    safe_theme = palette.id.replace("/", "_")
    out_path = ICONS_CACHE_DIR / f"{safe_theme}_{cat}_v3.png"
    if out_path.is_file() and out_path.stat().st_size > 0:
        _ICON_PATH_CACHE[cache_key] = out_path
        return out_path

    try:
        # Supersample from 320x240 down to exact 80x60 (4x smaller Sixel payload = fast scrolling!)
        sw, sh = 320, 240
        bg_rgb = _hex_to_rgb(palette.bg)
        fg_rgb = _hex_to_rgb(palette.fg)
        img = Image.new("RGB", (sw, sh), bg_rgb)
        draw = ImageDraw.Draw(img)

        nf_path = _find_nerd_font()
        glyph = _NERD_GLYPHS[cat]
        drawn = False
        if nf_path is not None:
            try:
                font_size = 165 if cat == "unknown" else 155
                font = ImageFont.truetype(str(nf_path), font_size)
                bb = draw.textbbox((0, 0), glyph, font=font)
                tw, th = bb[2] - bb[0], bb[3] - bb[1]
                if tw > 6 and th > 6:
                    if tw > sw * 0.78 or th > sh * 0.78:
                        scale = min((sw * 0.78) / tw, (sh * 0.78) / th)
                        font = ImageFont.truetype(str(nf_path), max(24, int(font_size * scale)))
                        bb = draw.textbbox((0, 0), glyph, font=font)
                        tw, th = bb[2] - bb[0], bb[3] - bb[1]
                    x = (sw - tw) / 2.0 - bb[0]
                    y = (sh - th) / 2.0 - bb[1]
                    draw.text((x, y), glyph, font=font, fill=fg_rgb)
                    drawn = True
            except Exception as exc:
                logger.debug("Nerd Font rasterize failed (%s): %s", nf_path, exc)

        if not drawn:
            _draw_vector_fallback(draw, cat, sw, sh, fg_rgb)

        final = img.resize((80, 60), Image.Resampling.LANCZOS)
        tmp = out_path.with_suffix(".png.tmp")
        final.save(tmp, format="PNG")
        tmp.replace(out_path)
        _ICON_PATH_CACHE[cache_key] = out_path
        return out_path
    except Exception as exc:
        logger.debug("Icon PNG generation failed: %s", exc)
        return None
