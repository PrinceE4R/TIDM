"""Async manager for yt-dlp worker subprocesses with atomic staging, pause/resume & ffprobe validation."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Awaitable, Callable, Optional

from app.core.db import (
    STATUS_DOWNLOADING,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_PAUSED,
    STATUS_VERIFYING,
    DownloadJob,
    StateDB,
)
from app.core.env import (
    IS_WINDOWS,
    ROOT_DIR,
    STAGING_DIR,
    VENV_PYTHON,
    check_free_space,
    job_staging_dir,
)
from app.core.integrity import (
    atomic_publish,
    cleanup_job_staging,
    pick_staged_media_output,
    verify_media_file,
)

logger = logging.getLogger("tidm.ytdlp")

JobUpdateCallback = Callable[[str], Awaitable[None]]


def _terminate_process_tree(proc: asyncio.subprocess.Process) -> None:
    """Safely terminate a specific yt-dlp worker subprocess and any ffmpeg child it spawned."""
    if proc.returncode is not None:
        return
    if IS_WINDOWS:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                timeout=8,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return
        except Exception:
            pass
    try:
        proc.terminate()
    except ProcessLookupError:
        pass


class YtDlpEngine:
    """Supervises isolated yt-dlp worker subprocesses for safe pause/resume and verification."""

    def __init__(self, db: StateDB, on_update: Optional[JobUpdateCallback] = None) -> None:
        self.db = db
        self.on_update = on_update
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._procs: dict[str, asyncio.subprocess.Process] = {}
        self._paused_flags: set[str] = set()

    def is_running(self, job_id: str) -> bool:
        task = self._tasks.get(job_id)
        return task is not None and not task.done()

    async def _notify(self, job_id: str) -> None:
        if self.on_update:
            await self.on_update(job_id)

    async def start_or_resume(self, job_id: str) -> None:
        """Launch or resume a yt-dlp job in ./data/staging/<job_id>/."""
        if self.is_running(job_id):
            return
        job = await self.db.get_job(job_id)
        if not job:
            return
        self._paused_flags.discard(job_id)

        staging_dir = job_staging_dir(job_id)
        staging_dir.mkdir(parents=True, exist_ok=True)

        # Pre-flight disk space check (when size known)
        has_space, free_bytes = check_free_space(Path(job.dest_dir), job.total_bytes)
        if not has_space:
            await self.db.update_job(
                job_id,
                status=STATUS_FAILED,
                speed_bps=0.0,
                eta_seconds=None,
                error_msg=f"Insufficient disk space ({free_bytes // (1024 * 1024)} MB free).",
            )
            await self._notify(job_id)
            return

        opts = dict(job.options or {})
        opts["last_active_at"] = time.time()
        await self.db.update_job(
            job_id,
            status=STATUS_DOWNLOADING,
            staging_path=str(staging_dir),
            error_msg=None,
            speed_bps=0.0,
            eta_seconds=None,
            options=opts,
        )
        await self._notify(job_id)

        task = asyncio.create_task(self._run_worker(job, staging_dir), name=f"ytdlp-{job_id}")
        self._tasks[job_id] = task

    async def pause(self, job_id: str) -> None:
        """Gracefully pause worker while keeping all .part / .part-Frag* files intact."""
        self._paused_flags.add(job_id)
        proc = self._procs.get(job_id)
        if proc and proc.returncode is None:
            try:
                if proc.stdin and not proc.stdin.is_closing():
                    proc.stdin.write(b"STOP\n")
                    await proc.stdin.drain()
            except OSError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.5)
            except asyncio.TimeoutError:
                _terminate_process_tree(proc)
        task = self._tasks.get(job_id)
        if task and not task.done():
            try:
                await asyncio.wait_for(task, timeout=3.0)
            except asyncio.TimeoutError:
                task.cancel()
        await self.db.update_job(
            job_id,
            status=STATUS_PAUSED,
            speed_bps=0.0,
            eta_seconds=None,
        )
        await self._notify(job_id)

    async def wipe_and_retry(self, job_id: str) -> None:
        """Remove ONLY this job's staging/.part remnants and restart cleanly."""
        if self.is_running(job_id):
            await self.pause(job_id)
        cleanup_job_staging(job_id)
        await self.db.update_job(
            job_id,
            status=STATUS_PAUSED,
            bytes_downloaded=0,
            speed_bps=0.0,
            eta_seconds=None,
            error_msg=None,
        )
        await self.start_or_resume(job_id)

    async def remove_staging(self, job_id: str) -> None:
        if self.is_running(job_id):
            await self.pause(job_id)
        cleanup_job_staging(job_id)

    async def shutdown_all(self) -> None:
        """Stop all active yt-dlp workers cleanly on app exit while preserving .part progress."""
        active_ids = list(self._tasks.keys())
        for job_id in active_ids:
            if self.is_running(job_id):
                await self.pause(job_id)

    async def _run_worker(self, job: DownloadJob, staging_dir: Path) -> None:
        python_exe = str(VENV_PYTHON if VENV_PYTHON.is_file() else sys.executable)
        cfg = {
            "url": job.url,
            "staging_dir": str(staging_dir),
            "format_id": job.format_id or "BEST",
            "container": str(job.options.get("container") or "mp4"),
            "embed_subs": bool(job.options.get("embed_subs", False)),
            "embed_thumb": bool(job.options.get("embed_thumb", False)),
            "embed_metadata": bool(job.options.get("embed_metadata", False)),
            "referer": job.referer,
            "user_agent": job.user_agent,
            "cookies_path": job.cookies_path,
        }
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0
        proc: Optional[asyncio.subprocess.Process] = None
        last_filename: Optional[str] = None
        last_error: Optional[str] = None
        completed_event = False
        paused_event = False

        try:
            worker_env = dict(os.environ)
            worker_env["PYTHONUTF8"] = "1"
            worker_env["PYTHONIOENCODING"] = "utf-8"
            proc = await asyncio.create_subprocess_exec(
                python_exe,
                "-u",
                "-m",
                "app.core.ytdlp_worker",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(ROOT_DIR),
                env=worker_env,
                creationflags=creationflags,
            )
            self._procs[job.id] = proc
            assert proc.stdin is not None
            proc.stdin.write((json.dumps(cfg, ensure_ascii=False) + "\n").encode("utf-8"))
            await proc.stdin.drain()

            assert proc.stdout is not None
            while True:
                line_bytes = await proc.stdout.readline()
                if not line_bytes:
                    break
                line = line_bytes.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    evt = json.loads(line)
                except json.JSONDecodeError:
                    continue

                etype = evt.get("type")
                if etype == "progress":
                    if job.id in self._paused_flags:
                        continue
                    downloaded = int(evt.get("downloaded") or 0)
                    total = int(evt.get("total") or 0)
                    updates: dict[str, object] = {
                        "bytes_downloaded": max(downloaded, 0),
                        "speed_bps": float(evt.get("speed") or 0.0),
                        "eta_seconds": evt.get("eta"),
                    }
                    if total > 0:
                        updates["total_bytes"] = total
                    await self.db.update_job(job.id, **updates)
                    await self._notify(job.id)
                elif etype == "postprocess":
                    if evt.get("filename"):
                        last_filename = str(evt["filename"])
                    await self.db.update_job(
                        job.id,
                        status=STATUS_VERIFYING,
                        speed_bps=0.0,
                        eta_seconds=None,
                        error_msg=f"Muxing via ffmpeg ({evt.get('name', 'postprocess')})...",
                    )
                    await self._notify(job.id)
                elif etype == "stream_finished":
                    if evt.get("filename"):
                        last_filename = str(evt["filename"])
                elif etype == "completed":
                    completed_event = True
                    if evt.get("filename"):
                        last_filename = str(evt["filename"])
                elif etype == "paused":
                    paused_event = True
                elif etype in ("error", "ytdlp_error"):
                    last_error = str(evt.get("message") or "yt-dlp error")
                elif etype == "warning":
                    msg = str(evt.get("message") or "")
                    if "416" in msg:
                        last_error = f"HTTP 416 range mismatch — use WIPE & RETRY ({msg[:100]})"

            rc = await proc.wait()
            stderr_tail = ""
            if proc.stderr:
                raw_err = await proc.stderr.read()
                if raw_err:
                    lines = raw_err.decode("utf-8", errors="replace").strip().splitlines()
                    stderr_tail = lines[-1][:180] if lines else ""

            if job.id in self._paused_flags or paused_event or rc == 3:
                await self.db.update_job(
                    job.id,
                    status=STATUS_PAUSED,
                    speed_bps=0.0,
                    eta_seconds=None,
                )
                await self._notify(job.id)
                return

            if rc != 0 or not completed_event:
                reason = last_error or stderr_tail or f"yt-dlp exited with code {rc}"
                await self.db.update_job(
                    job.id,
                    status=STATUS_FAILED,
                    speed_bps=0.0,
                    eta_seconds=None,
                    error_msg=reason[:200],
                )
                await self._notify(job.id)
                return

            # Post-download integrity verification (ffprobe) before publishing to dest_dir
            await self.db.update_job(
                job.id,
                status=STATUS_VERIFYING,
                speed_bps=0.0,
                eta_seconds=None,
                error_msg="Validating container & streams with ffprobe...",
            )
            await self._notify(job.id)

            preferred = Path(last_filename) if last_filename else None
            output_file = pick_staged_media_output(staging_dir, preferred_path=preferred)
            if not output_file:
                await self.db.update_job(
                    job.id,
                    status=STATUS_FAILED,
                    error_msg="No valid media output found in staging directory.",
                )
                await self._notify(job.id)
                return

            check = await asyncio.to_thread(verify_media_file, output_file)
            if not check.ok:
                await self.db.update_job(
                    job.id,
                    status=STATUS_FAILED,
                    error_msg=check.reason[:200],
                )
                await self._notify(job.id)
                return

            # Atomic publish into ~/Downloads (or user dest_dir) — never overwrites existing files
            final_path = await asyncio.to_thread(atomic_publish, output_file, job.dest_dir)
            final_size = final_path.stat().st_size

            # Clean staging strictly within ./data/staging/<job_id>/
            cleanup_job_staging(job.id)

            await self.db.update_job(
                job.id,
                status=STATUS_DONE,
                final_path=str(final_path),
                bytes_downloaded=final_size,
                total_bytes=final_size,
                speed_bps=0.0,
                eta_seconds=0.0,
                error_msg=None,
            )
            await self._notify(job.id)

        except asyncio.CancelledError:
            if proc and proc.returncode is None:
                _terminate_process_tree(proc)
            await self.db.update_job(
                job.id,
                status=STATUS_PAUSED,
                speed_bps=0.0,
                eta_seconds=None,
            )
            await self._notify(job.id)
            raise
        except Exception as exc:
            logger.exception("yt-dlp manager error for job %s", job.id)
            await self.db.update_job(
                job.id,
                status=STATUS_FAILED,
                speed_bps=0.0,
                eta_seconds=None,
                error_msg=str(exc)[:200],
            )
            await self._notify(job.id)
        finally:
            self._procs.pop(job.id, None)
            self._tasks.pop(job.id, None)
            self._paused_flags.discard(job.id)
