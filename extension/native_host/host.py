#!/usr/bin/env python3
"""Chrome/Edge/Brave Native Messaging host for TIDM.

Reads a length-prefixed JSON payload from stdin, validates the URL safely,
forwards to the running TIDM IPC server, or launches tidm via a temp JSON
launch file so semicolons/quotes in User-Agent or URLs never split wt.exe tabs!
IMPORTANT: stdout is reserved strictly for Native Messaging protocol frames.
"""

from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.core.env import DATA_DIR, IS_WINDOWS, VENV_PYTHON, ensure_portable_dirs
from app.core.ipc import try_send_to_running_instance
from app.core.router import is_valid_source, normalize_input

MAX_MESSAGE_BYTES = 1024 * 1024  # 1 MB cap


def _read_message() -> dict | None:
    raw_len = sys.stdin.buffer.read(4)
    if len(raw_len) < 4:
        return None
    msg_len = struct.unpack("<I", raw_len)[0]
    if msg_len == 0 or msg_len > MAX_MESSAGE_BYTES:
        raise ValueError("Invalid native message length.")
    raw_msg = sys.stdin.buffer.read(msg_len)
    if len(raw_msg) < msg_len:
        raise ValueError("Truncated native message.")
    obj = json.loads(raw_msg.decode("utf-8"))
    return obj if isinstance(obj, dict) else {}


def _write_message(payload: dict) -> None:
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    sys.stdout.buffer.write(struct.pack("<I", len(encoded)))
    sys.stdout.buffer.write(encoded)
    sys.stdout.buffer.flush()


def _write_launch_file(payload: dict) -> Path:
    """Persist launch arguments atomically inside ./data/ so wt.exe never parses ';' or quotes."""
    ensure_portable_dirs()
    # Prune stale launch files older than 5 minutes
    cutoff = time.time() - 300
    for stale in DATA_DIR.glob("launch_*.json"):
        try:
            if stale.stat().st_mtime < cutoff:
                stale.unlink(missing_ok=True)
        except OSError:
            pass
    path = DATA_DIR / f"launch_{uuid.uuid4().hex[:12]}.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return path


def _launch_tidm(url: str, referer: str, title: str, user_agent: str) -> None:
    launch_file = _write_launch_file(
        {
            "url": url,
            "referer": referer or None,
            "title": title or None,
            "user_agent": user_agent or None,
        }
    )
    py = str(VENV_PYTHON if VENV_PYTHON.is_file() else sys.executable)
    args = [py, "-m", "app.main", "--launch-file", str(launch_file)]

    if IS_WINDOWS:
        wt = shutil.which("wt.exe")
        if wt:
            # Safe: launch_file path contains no ';' characters, so wt.exe opens exactly ONE tab!
            subprocess.Popen(
                [wt, "-d", str(ROOT_DIR), "--title", "TIDM // Terminal Download Manager", *args],
                cwd=str(ROOT_DIR),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                shell=False,
            )
            return
        subprocess.Popen(
            args,
            cwd=str(ROOT_DIR),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
            shell=False,
        )
        return

    launcher = str(ROOT_DIR / "tidm.sh")
    subprocess.Popen(
        [launcher, "--launch-file", str(launch_file)],
        cwd=str(ROOT_DIR),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        shell=False,
    )


def main() -> int:
    try:
        msg = _read_message()
        if not msg:
            _write_message({"ok": False, "error": "Empty message"})
            return 0
        url = normalize_input(str(msg.get("url") or ""))
        if not is_valid_source(url):
            _write_message({"ok": False, "error": "Unsupported or invalid URL."})
            return 0
        referer = str(msg.get("referer") or "").strip()[:2048]
        title = str(msg.get("title") or "").strip()[:300]
        user_agent = str(msg.get("user_agent") or "").strip()[:512]

        sent = try_send_to_running_instance(
            url=url,
            referer=referer or None,
            title=title or None,
            user_agent=user_agent or None,
        )
        if not sent:
            _launch_tidm(url, referer, title, user_agent)
        _write_message({"ok": True, "mode": "ipc" if sent else "spawn"})
        return 0
    except Exception as exc:
        try:
            _write_message({"ok": False, "error": str(exc)[:180]})
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
