"""Persistent SQLite job store (./data/state.db) with WAL and crash-recovery helpers."""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import aiosqlite

from app.core.env import DB_PATH, ensure_portable_dirs

logger = logging.getLogger("tidm.db")

# Valid job statuses
STATUS_QUEUED = "QUEUED"
STATUS_DOWNLOADING = "DOWNLOADING"
STATUS_PAUSED = "PAUSED"
STATUS_INTERRUPTED = "INTERRUPTED"
STATUS_VERIFYING = "VERIFYING"
STATUS_SEEDING = "SEEDING"
STATUS_DONE = "DONE"
STATUS_FAILED = "CORRUPT/FAILED"

ACTIVE_STATUSES = (STATUS_DOWNLOADING, STATUS_VERIFYING)

_STATUS_SORT_ORDER: dict[str, int] = {
    STATUS_DOWNLOADING: 0,
    STATUS_VERIFYING: 0,
    STATUS_SEEDING: 1,
    STATUS_PAUSED: 2,
    STATUS_INTERRUPTED: 2,
    STATUS_QUEUED: 2,
    STATUS_FAILED: 3,
    STATUS_DONE: 4,
}


@dataclass(frozen=True)
class JobTelemetry:
    """Transient in-memory live telemetry (never spams SQLite on every poll tick)."""

    phase: str = ""  # FETCHING METADATA | FINDING PEERS | HANDSHAKING | CHECKING PIECES | QUEUED | SEEDING | DOWNLOADING
    seeders: int = 0
    leechers: int = 0
    connections: int = 0
    upload_speed_bps: float = 0.0
    verified_bytes: int = 0
    verify_pending: bool = False
    is_seeding: bool = False
    is_metadata: bool = False


def sort_jobs(jobs: list["DownloadJob"]) -> list["DownloadJob"]:
    """Always keep active/downloading first, then seeding, paused, failed, done; newest first inside each tier."""
    def _key(j: "DownloadJob") -> tuple[int, float, str]:
        tier = _STATUS_SORT_ORDER.get(j.status, 2)
        raw_ts = j.options.get("last_active_at") if isinstance(j.options, dict) else None
        try:
            ts = float(raw_ts) if raw_ts is not None else float(j.created_at or 0.0)
        except (TypeError, ValueError):
            ts = float(j.created_at or 0.0)
        return (tier, -ts, j.id)

    return sorted(jobs, key=_key)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    engine TEXT NOT NULL CHECK(engine IN ('aria2', 'ytdlp')),
    gid TEXT,
    title TEXT NOT NULL,
    format_id TEXT,
    dest_dir TEXT NOT NULL,
    staging_path TEXT,
    final_path TEXT,
    status TEXT NOT NULL,
    bytes_downloaded INTEGER NOT NULL DEFAULT 0,
    total_bytes INTEGER NOT NULL DEFAULT 0,
    speed_bps REAL NOT NULL DEFAULT 0,
    eta_seconds REAL,
    referer TEXT,
    user_agent TEXT,
    cookies_path TEXT,
    thumbnail_path TEXT,
    options_json TEXT NOT NULL DEFAULT '{}',
    error_msg TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC);
"""


def new_job_id() -> str:
    return uuid.uuid4().hex[:16]


@dataclass
class DownloadJob:
    id: str
    url: str
    engine: str  # 'aria2' | 'ytdlp'
    title: str
    dest_dir: str
    status: str = STATUS_QUEUED
    gid: Optional[str] = None
    format_id: Optional[str] = None
    staging_path: Optional[str] = None
    final_path: Optional[str] = None
    bytes_downloaded: int = 0
    total_bytes: int = 0
    speed_bps: float = 0.0
    eta_seconds: Optional[float] = None
    referer: Optional[str] = None
    user_agent: Optional[str] = None
    cookies_path: Optional[str] = None
    thumbnail_path: Optional[str] = None
    options: dict[str, Any] = field(default_factory=dict)
    error_msg: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    @property
    def progress(self) -> float:
        if self.status == STATUS_DONE:
            return 100.0
        if self.total_bytes and self.total_bytes > 0:
            pct = (self.bytes_downloaded / self.total_bytes) * 100.0
            return max(0.0, min(100.0, pct))
        return 0.0

    @classmethod
    def from_row(cls, row: aiosqlite.Row | sqlite3.Row) -> "DownloadJob":
        raw_opts = row["options_json"] if "options_json" in row.keys() else "{}"
        try:
            opts = json.loads(raw_opts) if raw_opts else {}
            if not isinstance(opts, dict):
                opts = {}
        except json.JSONDecodeError:
            opts = {}
        return cls(
            id=row["id"],
            url=row["url"],
            engine=row["engine"],
            gid=row["gid"],
            title=row["title"],
            format_id=row["format_id"],
            dest_dir=row["dest_dir"],
            staging_path=row["staging_path"],
            final_path=row["final_path"],
            status=row["status"],
            bytes_downloaded=int(row["bytes_downloaded"] or 0),
            total_bytes=int(row["total_bytes"] or 0),
            speed_bps=float(row["speed_bps"] or 0.0),
            eta_seconds=float(row["eta_seconds"]) if row["eta_seconds"] is not None else None,
            referer=row["referer"],
            user_agent=row["user_agent"],
            cookies_path=row["cookies_path"],
            thumbnail_path=row["thumbnail_path"],
            options=opts,
            error_msg=row["error_msg"],
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )


def _check_and_quarantine_corrupt_db(path: Path) -> None:
    """If an existing SQLite DB fails integrity_check, back it up instead of crashing or wiping silently."""
    if not path.exists() or path.stat().st_size == 0:
        return
    try:
        conn = sqlite3.connect(str(path), timeout=3.0)
        try:
            result = conn.execute("PRAGMA quick_check;").fetchone()
            if result and result[0] == "ok":
                return
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        pass
    backup = path.with_suffix(f".corrupt-{int(time.time())}.bak")
    logger.error("Database integrity check failed; backing up '%s' to '%s'.", path, backup)
    shutil.move(str(path), str(backup))


class StateDB:
    """Async SQLite repository for TIDM download jobs."""

    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = db_path
        self._conn: Optional[aiosqlite.Connection] = None

    async def open(self) -> None:
        ensure_portable_dirs()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        _check_and_quarantine_corrupt_db(self.db_path)
        self._conn = await aiosqlite.connect(str(self.db_path), timeout=10.0)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA synchronous=NORMAL;")
        await self._conn.execute("PRAGMA busy_timeout=5000;")
        await self._conn.execute("PRAGMA foreign_keys=ON;")
        await self._conn.executescript(_SCHEMA_SQL)
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            try:
                await self._conn.commit()
            finally:
                await self._conn.close()
                self._conn = None

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("StateDB is not open.")
        return self._conn

    async def recover_interrupted_jobs(self) -> int:
        """Transition any jobs stuck in DOWNLOADING/VERIFYING after a crash to INTERRUPTED."""
        conn = self._require_conn()
        now = time.time()
        cursor = await conn.execute(
            """
            UPDATE jobs
            SET status = ?, speed_bps = 0, eta_seconds = NULL, updated_at = ?,
                error_msg = COALESCE(error_msg, 'Session interrupted — click RESUME to continue safely.')
            WHERE status IN (?, ?)
            """,
            (STATUS_INTERRUPTED, now, STATUS_DOWNLOADING, STATUS_VERIFYING),
        )
        # Seeding jobs already completed downloading before shutdown -> settle cleanly to DONE
        await conn.execute(
            """
            UPDATE jobs
            SET status = ?, speed_bps = 0, eta_seconds = NULL, updated_at = ?
            WHERE status = ?
            """,
            (STATUS_DONE, now, STATUS_SEEDING),
        )
        await conn.commit()
        count = cursor.rowcount or 0
        if count:
            logger.info("Recovered %d interrupted job(s) to INTERRUPTED state.", count)
        return count

    async def add_job(self, job: DownloadJob) -> DownloadJob:
        conn = self._require_conn()
        now = time.time()
        job.created_at = job.created_at or now
        job.updated_at = now
        await conn.execute(
            """
            INSERT INTO jobs (
                id, url, engine, gid, title, format_id, dest_dir, staging_path, final_path,
                status, bytes_downloaded, total_bytes, speed_bps, eta_seconds,
                referer, user_agent, cookies_path, thumbnail_path, options_json,
                error_msg, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job.id,
                job.url,
                job.engine,
                job.gid,
                job.title,
                job.format_id,
                job.dest_dir,
                job.staging_path,
                job.final_path,
                job.status,
                int(job.bytes_downloaded),
                int(job.total_bytes),
                float(job.speed_bps),
                job.eta_seconds,
                job.referer,
                job.user_agent,
                job.cookies_path,
                job.thumbnail_path,
                json.dumps(job.options, ensure_ascii=False),
                job.error_msg,
                job.created_at,
                job.updated_at,
            ),
        )
        await conn.commit()
        return job

    _UPDATABLE_COLUMNS = frozenset(
        {
            "url",
            "engine",
            "gid",
            "title",
            "format_id",
            "dest_dir",
            "staging_path",
            "final_path",
            "status",
            "bytes_downloaded",
            "total_bytes",
            "speed_bps",
            "eta_seconds",
            "referer",
            "user_agent",
            "cookies_path",
            "thumbnail_path",
            "options_json",
            "error_msg",
        }
    )

    async def update_job(self, job_id: str, **fields: Any) -> None:
        conn = self._require_conn()
        if "options" in fields:
            opts = fields.pop("options")
            fields["options_json"] = json.dumps(opts if isinstance(opts, dict) else {}, ensure_ascii=False)
        invalid = set(fields.keys()) - self._UPDATABLE_COLUMNS
        if invalid:
            raise ValueError(f"Unsupported DB columns: {sorted(invalid)}")
        if not fields:
            return
        fields["updated_at"] = time.time()
        cols = list(fields.keys())
        set_clause = ", ".join(f"{c} = ?" for c in cols)
        values = [fields[c] for c in cols]
        values.append(job_id)
        await conn.execute(f"UPDATE jobs SET {set_clause} WHERE id = ?", values)
        await conn.commit()

    async def get_job(self, job_id: str) -> Optional[DownloadJob]:
        conn = self._require_conn()
        cursor = await conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,))
        row = await cursor.fetchone()
        return DownloadJob.from_row(row) if row else None

    async def get_job_by_gid(self, gid: str) -> Optional[DownloadJob]:
        conn = self._require_conn()
        cursor = await conn.execute("SELECT * FROM jobs WHERE gid = ?", (gid,))
        row = await cursor.fetchone()
        return DownloadJob.from_row(row) if row else None

    async def list_jobs(self) -> list[DownloadJob]:
        conn = self._require_conn()
        cursor = await conn.execute("SELECT * FROM jobs ORDER BY created_at DESC")
        rows = await cursor.fetchall()
        return sort_jobs([DownloadJob.from_row(r) for r in rows])

    async def delete_job(self, job_id: str) -> None:
        conn = self._require_conn()
        await conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        await conn.commit()
