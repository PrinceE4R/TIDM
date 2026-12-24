"""Single-instance localhost IPC server/client (127.0.0.1:45821) with token auth."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import secrets
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from app.core.env import (
    DEFAULT_IPC_HOST,
    DEFAULT_IPC_PORT,
    IPC_STATE_PATH,
    IS_WINDOWS,
    ensure_portable_dirs,
    validate_destination_dir,
)
from app.core.router import is_valid_source, normalize_input

logger = logging.getLogger("tidm.ipc")

MAX_BODY_BYTES = 64 * 1024  # 64 KB cap against malformed floods

EnqueueCallback = Callable[[dict[str, Any]], Awaitable[None]]


def focus_window() -> None:
    """Best-effort bring the current GUI terminal window to the foreground on Windows."""
    if not IS_WINDOWS:
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        user32 = ctypes.windll.user32
        hwnd = kernel32.GetConsoleWindow()
        if not hwnd:
            hwnd = user32.GetForegroundWindow()
        if hwnd:
            sw_restore = 9
            user32.ShowWindow(hwnd, sw_restore)
            user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def _read_ipc_state() -> Optional[dict[str, Any]]:
    if not IPC_STATE_PATH.is_file():
        return None
    try:
        data = json.loads(IPC_STATE_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        if not all(k in data for k in ("host", "port", "token")):
            return None
        return data
    except Exception:
        return None


def _write_ipc_state(host: str, port: int, token: str) -> None:
    ensure_portable_dirs()
    payload = {
        "host": host,
        "port": int(port),
        "token": token,
        "pid": os.getpid(),
    }
    tmp = IPC_STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, IPC_STATE_PATH)


def _remove_own_ipc_state() -> None:
    data = _read_ipc_state()
    if data and int(data.get("pid", -1)) == os.getpid():
        IPC_STATE_PATH.unlink(missing_ok=True)


def sanitize_ipc_payload(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize an incoming IPC enqueue payload."""
    if not isinstance(raw, dict):
        raise ValueError("Payload must be a JSON object.")
    url = normalize_input(str(raw.get("url") or ""))
    if url and not is_valid_source(url):
        raise ValueError("Rejected unsupported or unsafe URL/path in IPC payload.")

    dest_dir: Optional[str] = None
    raw_dir = raw.get("dir")
    if raw_dir:
        dest_dir = str(validate_destination_dir(str(raw_dir)))

    referer = str(raw.get("referer") or "").strip()[:2048] or None
    if referer and not referer.lower().startswith(("http://", "https://")):
        referer = None

    user_agent = str(raw.get("user_agent") or "").strip()[:512] or None
    title = str(raw.get("title") or "").strip()[:300] or None
    from_clipboard = bool(raw.get("from_clipboard", False))

    return {
        "url": url,
        "dir": dest_dir,
        "referer": referer,
        "user_agent": user_agent,
        "title": title,
        "from_clipboard": from_clipboard,
    }


def try_send_to_running_instance(
    url: str = "",
    dest_dir: Optional[str] = None,
    referer: Optional[str] = None,
    user_agent: Optional[str] = None,
    title: Optional[str] = None,
    from_clipboard: bool = False,
    timeout: float = 1.5,
) -> bool:
    """Return True if an active TIDM instance accepted the payload via local IPC."""
    state = _read_ipc_state()
    if not state:
        return False
    host = str(state["host"])
    if host not in ("127.0.0.1", "localhost"):
        return False
    port = int(state["port"])
    token = str(state["token"])

    endpoint = f"http://{host}:{port}/enqueue"
    body = json.dumps(
        {
            "url": url,
            "dir": dest_dir,
            "referer": referer,
            "user_agent": user_agent,
            "title": title,
            "from_clipboard": from_clipboard,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-TIDM-Token": token,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except (urllib.error.URLError, OSError, TimeoutError):
        return False


def _http_response(status: int, reason: str, payload: dict[str, Any]) -> bytes:
    body = json.dumps(payload).encode("utf-8")
    headers = (
        f"HTTP/1.1 {status} {reason}\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).encode("ascii")
    return headers + body


class LocalIPCServer:
    """Asyncio localhost-only HTTP IPC server bound to the Textual event loop."""

    def __init__(self, on_enqueue: EnqueueCallback, port: int = DEFAULT_IPC_PORT) -> None:
        self.on_enqueue = on_enqueue
        self.host = DEFAULT_IPC_HOST
        self.port = port
        self.token = secrets.token_urlsafe(32)
        self._server: Optional[asyncio.AbstractServer] = None

    async def start(self) -> int:
        last_exc: Optional[Exception] = None
        for candidate in (self.port, 0):
            try:
                self._server = await asyncio.start_server(
                    self._handle_client,
                    host=self.host,
                    port=candidate,
                    limit=MAX_BODY_BYTES,
                )
                sock = self._server.sockets[0]
                self.port = int(sock.getsockname()[1])
                _write_ipc_state(self.host, self.port, self.token)
                logger.info("IPC server listening on %s:%d", self.host, self.port)
                return self.port
            except OSError as exc:
                last_exc = exc
        raise RuntimeError(f"Failed to start local IPC server: {last_exc}")

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            try:
                await asyncio.wait_for(self._server.wait_closed(), timeout=2.0)
            except asyncio.TimeoutError:
                pass
            self._server = None
        _remove_own_ipc_state()

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head_bytes = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=3.0)
        except Exception:
            writer.close()
            return

        try:
            head_text = head_bytes.decode("iso-8859-1")
            lines = head_text.split("\r\n")
            if not lines:
                writer.write(_http_response(400, "Bad Request", {"ok": False, "error": "empty"}))
                await writer.drain()
                return
            parts = lines[0].split()
            if len(parts) < 2:
                writer.write(_http_response(400, "Bad Request", {"ok": False, "error": "bad_request_line"}))
                await writer.drain()
                return
            method, path = parts[0].upper(), parts[1].split("?", 1)[0]

            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            supplied = headers.get("x-tidm-token", "")
            if not supplied or not hmac.compare_digest(supplied, self.token):
                writer.write(_http_response(403, "Forbidden", {"ok": False, "error": "unauthorized"}))
                await writer.drain()
                return

            if method == "GET" and path == "/ping":
                writer.write(_http_response(200, "OK", {"ok": True, "pid": os.getpid()}))
                await writer.drain()
                return

            if method != "POST" or path != "/enqueue":
                writer.write(_http_response(404, "Not Found", {"ok": False, "error": "not_found"}))
                await writer.drain()
                return

            length_raw = headers.get("content-length", "0")
            try:
                content_len = int(length_raw)
            except ValueError:
                writer.write(_http_response(400, "Bad Request", {"ok": False, "error": "bad_length"}))
                await writer.drain()
                return

            if content_len < 0 or content_len > MAX_BODY_BYTES:
                writer.write(_http_response(413, "Payload Too Large", {"ok": False, "error": "too_large"}))
                await writer.drain()
                return

            body_bytes = b""
            if content_len > 0:
                body_bytes = await asyncio.wait_for(reader.readexactly(content_len), timeout=3.0)
            raw_obj = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
            payload = sanitize_ipc_payload(raw_obj)

            await self.on_enqueue(payload)
            asyncio.get_running_loop().call_soon(focus_window)

            writer.write(_http_response(200, "OK", {"ok": True}))
            await writer.drain()
        except ValueError as exc:
            writer.write(_http_response(400, "Bad Request", {"ok": False, "error": str(exc)}))
            await writer.drain()
        except Exception as exc:
            logger.debug("IPC handler error: %s", exc)
            writer.write(_http_response(500, "Internal Error", {"ok": False, "error": "internal_error"}))
            await writer.drain()
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
