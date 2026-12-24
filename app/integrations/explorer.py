"""OS File Manager right-click context menu integration (HKCU only — zero admin rights)."""

from __future__ import annotations

import logging
from pathlib import Path

from app.core.env import IS_LINUX, IS_MACOS, IS_WINDOWS, ROOT_DIR

logger = logging.getLogger("tidm.explorer")

_OWNERSHIP_VALUE = "TIDM_Managed"
_WIN_KEYS = (
    r"Software\Classes\SystemFileAssociations\.torrent\shell\TIDM",
    r"Software\Classes\Directory\Background\shell\TIDM",
    r"Software\Classes\Directory\shell\TIDM",
)


def _delete_reg_tree_hkcu(subkey: str) -> bool:
    """Safely delete an HKCU subkey ONLY if it exists and carries TIDM ownership marker."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_READ) as key:
            marker, _ = winreg.QueryValueEx(key, _OWNERSHIP_VALUE)
            if str(marker) != "1":
                logger.warning("Refused to delete HKCU\\%s (missing TIDM ownership marker).", subkey)
                return False
    except FileNotFoundError:
        return False
    except OSError:
        return False

    # Delete child command key first, then parent
    for child in (f"{subkey}\\command", subkey):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, child)
        except FileNotFoundError:
            pass
    return True


def install_explorer_hooks() -> list[str]:
    """Register Explorer right-click hooks under HKCU (no admin required, fully reversible)."""
    if IS_WINDOWS:
        import winreg

        launcher = str((ROOT_DIR / "tidm.bat").resolve())
        if not Path(launcher).is_file():
            raise FileNotFoundError(f"Launcher not found: {launcher}")

        entries = [
            (
                r"Software\Classes\SystemFileAssociations\.torrent\shell\TIDM",
                "Download with TIDM",
                f'"{launcher}" "%1"',
            ),
            (
                r"Software\Classes\Directory\Background\shell\TIDM",
                "Download Clipboard URL Here with TIDM",
                f'"{launcher}" --dir "%V" --from-clipboard',
            ),
            (
                r"Software\Classes\Directory\shell\TIDM",
                "Download Clipboard URL Here with TIDM",
                f'"{launcher}" --dir "%1" --from-clipboard',
            ),
        ]
        installed: list[str] = []
        for subkey, label, cmd in entries:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, subkey) as key:
                winreg.SetValueEx(key, "", 0, winreg.REG_SZ, label)
                winreg.SetValueEx(key, _OWNERSHIP_VALUE, 0, winreg.REG_SZ, "1")
                winreg.SetValueEx(key, "TIDM_Root", 0, winreg.REG_SZ, str(ROOT_DIR.resolve()))
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, f"{subkey}\\command") as cmd_key:
                winreg.SetValueEx(cmd_key, "", 0, winreg.REG_SZ, cmd)
            installed.append(f"HKCU\\{subkey}")
        return installed

    if IS_LINUX:
        desktop_dir = Path.home() / ".local" / "share" / "applications"
        desktop_dir.mkdir(parents=True, exist_ok=True)
        desktop_file = desktop_dir / "tidm.desktop"
        launcher = str((ROOT_DIR / "tidm.sh").resolve())
        desktop_file.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=TIDM (Terminal Download Manager)\n"
            f'Exec="{launcher}" %u\n'
            "Terminal=false\n"
            "MimeType=application/x-bittorrent;x-scheme-handler/magnet;\n"
            "Categories=Network;FileTransfer;\n"
            "# X-TIDM-Managed=1\n",
            encoding="utf-8",
        )
        return [str(desktop_file)]

    if IS_MACOS:
        return ["macOS: Use tidm.sh directly or create a Finder Quick Action pointing to tidm.sh."]

    return []


def uninstall_explorer_hooks() -> list[str]:
    """Remove ONLY TIDM-owned file manager context-menu hooks."""
    removed: list[str] = []
    if IS_WINDOWS:
        for subkey in _WIN_KEYS:
            if _delete_reg_tree_hkcu(subkey):
                removed.append(f"HKCU\\{subkey}")
        return removed

    if IS_LINUX:
        desktop_file = Path.home() / ".local" / "share" / "applications" / "tidm.desktop"
        if desktop_file.is_file():
            content = desktop_file.read_text(encoding="utf-8", errors="replace")
            if "# X-TIDM-Managed=1" in content:
                desktop_file.unlink()
                removed.append(str(desktop_file))
    return removed
