"""Browser Native Messaging host installer/uninstaller (HKCU / user config only)."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from app.core.env import (
    DATA_DIR,
    IS_LINUX,
    IS_MACOS,
    IS_WINDOWS,
    NATIVE_HOST_DIR,
    ROOT_DIR,
    ensure_portable_dirs,
)

logger = logging.getLogger("tidm.browser")

HOST_NAME = "com.tidm.host"
_EXT_ID_RE = re.compile(r"^[a-p]{32}$")
_MANIFEST_PATH = DATA_DIR / "com.tidm.host.json"
_INSTALL_RECORD_PATH = DATA_DIR / "browser_install.json"

_WIN_BROWSER_KEYS = (
    r"Software\Google\Chrome\NativeMessagingHosts\com.tidm.host",
    r"Software\Microsoft\Edge\NativeMessagingHosts\com.tidm.host",
    r"Software\BraveSoftware\Brave-Browser\NativeMessagingHosts\com.tidm.host",
)


def validate_extension_id(ext_id: str) -> str:
    cleaned = (ext_id or "").strip().lower()
    if not _EXT_ID_RE.fullmatch(cleaned):
        raise ValueError(
            "Invalid extension ID. Chrome/Edge/Brave extension IDs are 32 lowercase letters (a-p). "
            "Copy the ID shown under chrome://extensions after loading ./extension/ unpacked."
        )
    return cleaned


def _host_executable_path() -> Path:
    if IS_WINDOWS:
        return (NATIVE_HOST_DIR / "host.bat").resolve()
    return (NATIVE_HOST_DIR / "host.sh").resolve()


def _posix_manifest_dirs() -> list[Path]:
    home = Path.home()
    if IS_MACOS:
        return [
            home / "Library/Application Support/Google/Chrome/NativeMessagingHosts",
            home / "Library/Application Support/Microsoft Edge/NativeMessagingHosts",
            home / "Library/Application Support/BraveSoftware/Brave-Browser/NativeMessagingHosts",
        ]
    if IS_LINUX:
        return [
            home / ".config/google-chrome/NativeMessagingHosts",
            home / ".config/microsoft-edge/NativeMessagingHosts",
            home / ".config/BraveSoftware/Brave-Browser/NativeMessagingHosts",
        ]
    return []


def install_browser_host(extension_id: str) -> list[str]:
    """Write portable Native Messaging manifest and register for Chrome/Edge/Brave under user scope."""
    ext_id = validate_extension_id(extension_id)
    ensure_portable_dirs()

    host_exe = _host_executable_path()
    if not host_exe.is_file():
        raise FileNotFoundError(f"Native host launcher not found: {host_exe}")

    manifest = {
        "name": HOST_NAME,
        "description": "TIDM portable Native Messaging bridge",
        "path": str(host_exe),
        "type": "stdio",
        "allowed_origins": [f"chrome-extension://{ext_id}/"],
    }
    _MANIFEST_PATH.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    installed: list[str] = [str(_MANIFEST_PATH)]
    if IS_WINDOWS:
        import winreg

        for subkey in _WIN_BROWSER_KEYS:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, subkey) as key:
                winreg.SetValueEx(key, "", 0, winreg.REG_SZ, str(_MANIFEST_PATH.resolve()))
            installed.append(f"HKCU\\{subkey}")
        _INSTALL_RECORD_PATH.write_text(
            json.dumps({"root": str(ROOT_DIR), "manifest": str(_MANIFEST_PATH), "keys": list(_WIN_BROWSER_KEYS)}, indent=2),
            encoding="utf-8",
        )
        return installed

    # macOS / Linux user directories
    written_files: list[str] = []
    for mdir in _posix_manifest_dirs():
        if mdir.parent.exists():
            mdir.mkdir(parents=True, exist_ok=True)
            target = mdir / f"{HOST_NAME}.json"
            target.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            written_files.append(str(target))
            installed.append(str(target))
    _INSTALL_RECORD_PATH.write_text(
        json.dumps({"root": str(ROOT_DIR), "manifest": str(_MANIFEST_PATH), "files": written_files}, indent=2),
        encoding="utf-8",
    )
    return installed


def uninstall_browser_host() -> list[str]:
    """Remove Native Messaging registrations ONLY if they point to this TIDM portable folder."""
    removed: list[str] = []
    expected_manifest = str(_MANIFEST_PATH.resolve()).lower()

    if IS_WINDOWS:
        import winreg

        for subkey in _WIN_BROWSER_KEYS:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_READ) as key:
                    val, _ = winreg.QueryValueEx(key, "")
                if str(val).strip().lower() == expected_manifest:
                    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, subkey)
                    removed.append(f"HKCU\\{subkey}")
                else:
                    logger.warning("Skipped HKCU\\%s (points to %s, not this TIDM).", subkey, val)
            except FileNotFoundError:
                pass
            except OSError:
                pass
    else:
        for mdir in _posix_manifest_dirs():
            target = mdir / f"{HOST_NAME}.json"
            if target.is_file():
                try:
                    data = json.loads(target.read_text(encoding="utf-8"))
                    if str(data.get("path", "")).startswith(str(ROOT_DIR.resolve())):
                        target.unlink()
                        removed.append(str(target))
                except Exception:
                    pass

    if _MANIFEST_PATH.is_file():
        _MANIFEST_PATH.unlink()
        removed.append(str(_MANIFEST_PATH))
    if _INSTALL_RECORD_PATH.is_file():
        _INSTALL_RECORD_PATH.unlink()
    return removed
