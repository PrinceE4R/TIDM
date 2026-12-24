"""Safe pure-Python bencode decoder for inspecting .torrent metadata files."""

from __future__ import annotations

from pathlib import Path
from typing import Any

MAX_TORRENT_BYTES = 20 * 1024 * 1024  # 20 MB cap against zip-bomb/memory DoS
MAX_DEPTH = 32


class BencodeError(ValueError):
    """Raised when a .torrent payload is malformed or exceeds safety limits."""


class _Decoder:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.length = len(data)
        self.pos = 0

    def decode(self, depth: int = 0) -> Any:
        if depth > MAX_DEPTH:
            raise BencodeError("Torrent metadata nesting depth exceeded safety limit.")
        if self.pos >= self.length:
            raise BencodeError("Unexpected end of bencoded data.")
        token = self.data[self.pos : self.pos + 1]
        if token == b"i":
            return self._decode_int()
        if token == b"l":
            return self._decode_list(depth + 1)
        if token == b"d":
            return self._decode_dict(depth + 1)
        if b"0" <= token <= b"9":
            return self._decode_bytes()
        raise BencodeError(f"Invalid bencode token at offset {self.pos}.")

    def _decode_int(self) -> int:
        self.pos += 1  # skip 'i'
        end = self.data.find(b"e", self.pos)
        if end == -1:
            raise BencodeError("Unterminated bencode integer.")
        raw = self.data[self.pos : end]
        self.pos = end + 1
        if not raw:
            raise BencodeError("Empty bencode integer.")
        if raw.startswith(b"-0") or (len(raw) > 1 and raw.startswith(b"0")):
            raise BencodeError("Malformed leading zero in bencode integer.")
        try:
            return int(raw.decode("ascii"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise BencodeError("Invalid bencode integer.") from exc

    def _decode_bytes(self) -> bytes:
        colon = self.data.find(b":", self.pos)
        if colon == -1:
            raise BencodeError("Missing ':' in bencode byte string.")
        try:
            size = int(self.data[self.pos : colon].decode("ascii"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise BencodeError("Invalid bencode string length.") from exc
        if size < 0:
            raise BencodeError("Negative bencode string length.")
        start = colon + 1
        end = start + size
        if end > self.length:
            raise BencodeError("Truncated bencode byte string.")
        self.pos = end
        return self.data[start:end]

    def _decode_list(self, depth: int) -> list[Any]:
        self.pos += 1  # skip 'l'
        items: list[Any] = []
        while True:
            if self.pos >= self.length:
                raise BencodeError("Unterminated bencode list.")
            if self.data[self.pos : self.pos + 1] == b"e":
                self.pos += 1
                return items
            items.append(self.decode(depth))

    def _decode_dict(self, depth: int) -> dict[bytes, Any]:
        self.pos += 1  # skip 'd'
        mapping: dict[bytes, Any] = {}
        while True:
            if self.pos >= self.length:
                raise BencodeError("Unterminated bencode dict.")
            if self.data[self.pos : self.pos + 1] == b"e":
                self.pos += 1
                return mapping
            key = self._decode_bytes()
            mapping[key] = self.decode(depth)


def decode_bencode(data: bytes) -> Any:
    if len(data) > MAX_TORRENT_BYTES:
        raise BencodeError("Torrent metadata file exceeds 20 MB safety cap.")
    decoder = _Decoder(data)
    return decoder.decode(0)


def _decode_text(raw: Any, fallback: str = "") -> str:
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        return raw
    return fallback


def parse_torrent_file(torrent_path: Path) -> dict[str, Any]:
    """Parse a .torrent file into UI-ready metadata (name, total_bytes, files list)."""
    if not torrent_path.is_file():
        raise BencodeError(f"Torrent file not found: {torrent_path}")
    size = torrent_path.stat().st_size
    if size > MAX_TORRENT_BYTES:
        raise BencodeError("Torrent file exceeds 20 MB safety limit.")
    root = decode_bencode(torrent_path.read_bytes())
    if not isinstance(root, dict):
        raise BencodeError("Torrent root object is not a dictionary.")
    info = root.get(b"info")
    if not isinstance(info, dict):
        raise BencodeError("Torrent metadata is missing the 'info' dictionary.")

    name = _decode_text(info.get(b"name.utf-8") or info.get(b"name"), torrent_path.stem)
    files: list[dict[str, Any]] = []
    total_bytes = 0

    raw_files = info.get(b"files")
    if isinstance(raw_files, list):
        for idx, entry in enumerate(raw_files, start=1):
            if not isinstance(entry, dict):
                continue
            length = int(entry.get(b"length", 0) or 0)
            parts_raw = entry.get(b"path.utf-8") or entry.get(b"path") or []
            rel_parts = [_decode_text(p) for p in parts_raw if p]
            # Sanitize display path against traversal tokens
            safe_parts = [p for p in rel_parts if p not in ("", ".", "..")]
            rel_path = "/".join(safe_parts) or f"file_{idx}"
            files.append({"index": idx, "path": rel_path, "size": max(0, length)})
            total_bytes += max(0, length)
    else:
        length = int(info.get(b"length", 0) or 0)
        files.append({"index": 1, "path": name, "size": max(0, length)})
        total_bytes = max(0, length)

    return {
        "name": name,
        "total_bytes": total_bytes,
        "files": files,
        "is_multi_file": len(files) > 1,
    }
