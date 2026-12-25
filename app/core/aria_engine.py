"""Local aria2c RPC daemon manager via aria2p with persistent session & torrent inspection."""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import socket
import subprocess
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import aria2p

from app.core.bencode import parse_torrent_file
from app.core.db import (
    STATUS_DOWNLOADING,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_INTERRUPTED,
    STATUS_PAUSED,
    STATUS_SEEDING,
    STATUS_VERIFYING,
    DownloadJob,
    JobTelemetry,
    StateDB,
)
from app.core.env import (
    ARIA2C_BIN,
    ARIA2_PID_PATH,
    ARIA2_SESSION_PATH,
    DEFAULT_ARIA2_PORT,
    IS_WINDOWS,
    STAGING_DIR,
    check_free_space,
    ensure_portable_dirs,
    job_staging_dir,
    safe_filename,
    safe_rmtree,
    validate_destination_dir,
)
from app.core.integrity import verify_direct_file, wipe_aria2_remnants

logger = logging.getLogger("tidm.aria2")

JobUpdateCallback = Callable[[str], Awaitable[None]]


def _find_free_port(preferred: int = DEFAULT_ARIA2_PORT) -> int:
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    raise RuntimeError("Could not bind a localhost port for aria2c RPC.")


def _pid_matches_aria2c(pid: int) -> bool:
    """Confirm a PID belongs specifically to our portable ./bin/aria2c binary (<1ms Win32 API)."""
    if pid <= 0:
        return False
    expected = str(ARIA2C_BIN.resolve()).lower()
    try:
        if IS_WINDOWS:
            import ctypes

            process_query_limited = 0x1000
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(process_query_limited, False, int(pid))
            if not handle:
                return False
            try:
                buf_len = ctypes.c_ulong(1024)
                buf = ctypes.create_unicode_buffer(1024)
                if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
                    actual = buf.value.strip().lower()
                    return bool(actual) and os.path.normpath(actual) == os.path.normpath(expected)
                return False
            finally:
                kernel32.CloseHandle(handle)
        exe_link = Path(f"/proc/{pid}/exe")
        if exe_link.exists():
            return os.path.normpath(str(exe_link.resolve()).lower()) == os.path.normpath(expected)
    except Exception:
        return False
    return False


def _cleanup_stale_pid() -> None:
    if not ARIA2_PID_PATH.is_file():
        return
    try:
        raw = ARIA2_PID_PATH.read_text(encoding="utf-8").strip()
        pid = int(raw)
        if _pid_matches_aria2c(pid):
            logger.warning("Terminating stale portable aria2c daemon (PID %d).", pid)
            if IS_WINDOWS:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/F"],
                    capture_output=True,
                    timeout=5,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                os.kill(pid, 15)
                time.sleep(0.3)
    except Exception:
        pass
    finally:
        ARIA2_PID_PATH.unlink(missing_ok=True)


class AriaEngine:
    """Manages local loopback-only aria2c daemon, direct acceleration, torrents, and recovery."""

    def __init__(self, db: StateDB, on_update: Optional[JobUpdateCallback] = None) -> None:
        self.db = db
        self.on_update = on_update
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._port: int = DEFAULT_ARIA2_PORT
        self._secret: str = ""
        self._api: Optional[aria2p.API] = None
        self._poll_task: Optional[asyncio.Task[None]] = None
        self._stopping = False
        self._meta_gids: set[str] = set()
        self.telemetry: dict[str, JobTelemetry] = {}
        self._last_telem_sig: dict[str, tuple] = {}

    @staticmethod
    def _is_torrent_source(url: str) -> bool:
        low = (url or "").strip().lower()
        return low.startswith("magnet:?") or low.endswith(".torrent")

    @staticmethod
    def _seed_options(allow_seeding: bool) -> dict[str, str]:
        if allow_seeding:
            # seed-ratio 0.0 + very long seed-time keeps seeding active until user stops/toggles off
            return {"seed-ratio": "0.0", "seed-time": "525600"}
        return {"seed-time": "0", "seed-ratio": "0.0"}

    @staticmethod
    def _touch_active_opts(options: dict[str, Any] | None) -> dict[str, Any]:
        opts = dict(options or {})
        opts["last_active_at"] = time.time()
        return opts

    @property
    def is_healthy(self) -> bool:
        return self._proc is not None and self._proc.poll() is None and self._api is not None

    async def start(self) -> bool:
        """Spawn portable ./bin/aria2c with loopback RPC and persistent session."""
        ensure_portable_dirs()
        if not ARIA2C_BIN.is_file():
            logger.error("aria2c binary missing at %s", ARIA2C_BIN)
            return False

        if self.is_healthy:
            return True

        _cleanup_stale_pid()
        self._port = _find_free_port(DEFAULT_ARIA2_PORT)
        self._secret = secrets.token_urlsafe(24)
        self._stopping = False

        if not ARIA2_SESSION_PATH.exists():
            ARIA2_SESSION_PATH.touch()

        cmd = [
            str(ARIA2C_BIN.resolve()),
            "--enable-rpc=true",
            "--rpc-listen-all=false",
            "--rpc-allow-origin-all=false",
            f"--rpc-listen-port={self._port}",
            f"--rpc-secret={self._secret}",
            f"--input-file={ARIA2_SESSION_PATH.resolve()}",
            f"--save-session={ARIA2_SESSION_PATH.resolve()}",
            "--save-session-interval=5",
            "--continue=true",
            "--check-integrity=true",
            "--auto-file-renaming=true",
            "--allow-overwrite=false",
            "--file-allocation=none",
            "--max-connection-per-server=16",
            "--split=16",
            "--min-split-size=1M",
            "--max-concurrent-downloads=5",
            "--bt-save-metadata=true",
            "--bt-stop-timeout=0",
            "--follow-torrent=true",
            "--enable-dht=true",
            "--enable-peer-exchange=true",
            "--seed-time=0",
            "--summary-interval=0",
            "--quiet=true",
            "--pause=false",
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            ARIA2_PID_PATH.write_text(str(self._proc.pid), encoding="utf-8")
        except OSError as exc:
            logger.error("Failed to spawn aria2c daemon: %s", exc)
            return False

        client = aria2p.Client(
            host="http://127.0.0.1",
            port=self._port,
            secret=self._secret,
            timeout=5.0,
        )
        self._api = aria2p.API(client)

        # Wait briefly for RPC readiness
        ready = False
        for _ in range(30):
            if self._proc.poll() is not None:
                logger.error("aria2c exited early with code %s", self._proc.returncode)
                return False
            try:
                await asyncio.to_thread(self._api.client.get_version)
                ready = True
                break
            except Exception:
                await asyncio.sleep(0.15)

        if not ready:
            logger.error("aria2c RPC did not become ready in time.")
            await self.shutdown()
            return False

        await self._reconcile_session_jobs()
        self._poll_task = asyncio.create_task(self._poll_loop(), name="aria2-poller")
        logger.info("aria2c RPC daemon ready on 127.0.0.1:%d (PID %d).", self._port, self._proc.pid)
        return True

    async def _reconcile_session_jobs(self) -> None:
        """Pause restored in-flight tasks on startup? Keep them tracked cleanly by GID."""
        if not self._api:
            return
        try:
            downloads = await asyncio.to_thread(self._api.get_downloads)
        except Exception as exc:
            logger.warning("Could not list restored aria2 downloads: %s", exc)
            return

        by_gid: dict[str, Any] = {d.gid: d for d in downloads}
        jobs = await self.db.list_jobs()
        for job in jobs:
            if job.engine != "aria2" or not job.gid:
                continue
            dl = by_gid.get(job.gid)
            if not dl:
                continue
            # If the DB recovered a crashed job as INTERRUPTED, pause aria2 side so user clicks RESUME explicitly
            if job.status in (STATUS_INTERRUPTED, STATUS_PAUSED) and dl.status in ("active", "waiting"):
                try:
                    await asyncio.to_thread(dl.pause)
                except Exception:
                    pass
            await self._sync_job_from_dl(job, dl)

    async def _notify(self, job_id: str) -> None:
        if self.on_update:
            await self.on_update(job_id)

    async def add_direct(
        self,
        job: DownloadJob,
        connections: int = 16,
    ) -> str:
        """Start an IDM-style multi-connection direct download via aria2c."""
        if not self._api:
            raise RuntimeError("aria2c daemon is not running.")
        dest_dir = validate_destination_dir(job.dest_dir)
        has_space, free_bytes = check_free_space(dest_dir, job.total_bytes)
        if not has_space:
            raise RuntimeError(f"Insufficient disk space ({free_bytes // (1024 * 1024)} MB free).")

        conns = max(1, min(16, int(connections)))
        opts: dict[str, Any] = {
            "dir": str(dest_dir),
            "max-connection-per-server": str(conns),
            "split": str(conns),
            "min-split-size": "1M",
            "continue": "true",
            "auto-file-renaming": "true",
            "allow-overwrite": "false",
            "file-allocation": "none",
        }
        if job.options.get("suggested_filename"):
            opts["out"] = safe_filename(str(job.options["suggested_filename"]))
        headers: list[str] = []
        if job.referer:
            headers.append(f"Referer: {job.referer}")
        if job.user_agent:
            headers.append(f"User-Agent: {job.user_agent}")
        if headers:
            opts["header"] = headers

        dl = await asyncio.to_thread(self._api.add_uris, [job.url], opts)
        self.telemetry[job.id] = JobTelemetry(phase="QUEUED")
        await self.db.update_job(
            job.id,
            gid=dl.gid,
            status=STATUS_DOWNLOADING,
            error_msg=None,
            options=self._touch_active_opts(job.options),
        )
        await self._save_session()
        await self._notify(job.id)
        return dl.gid

    async def add_torrent(
        self,
        job: DownloadJob,
        selected_indices: Optional[list[int]] = None,
    ) -> str:
        """Start a magnet URI or local .torrent file download with optional file selection."""
        if not self._api:
            raise RuntimeError("aria2c daemon is not running.")
        dest_dir = validate_destination_dir(job.dest_dir)
        has_space, free_bytes = check_free_space(dest_dir, job.total_bytes)
        if not has_space:
            raise RuntimeError(f"Insufficient disk space ({free_bytes // (1024 * 1024)} MB free).")

        allow_seeding = bool(job.options.get("allow_seeding", False))
        opts: dict[str, Any] = {
            "dir": str(dest_dir),
            "continue": "true",
            "check-integrity": "true",
            "auto-file-renaming": "true",
            "allow-overwrite": "false",
            "file-allocation": "none",
            **self._seed_options(allow_seeding),
        }
        if selected_indices:
            opts["select-file"] = ",".join(str(int(i)) for i in sorted(set(selected_indices)) if int(i) > 0)

        source = job.url.strip()
        if source.lower().startswith("magnet:?"):
            dl = await asyncio.to_thread(self._api.add_magnet, source, opts)
            init_phase = "FETCHING METADATA"
        else:
            dl = await asyncio.to_thread(self._api.add_torrent, source, options=opts)
            init_phase = "FINDING PEERS"

        self.telemetry[job.id] = JobTelemetry(phase=init_phase, is_metadata=(init_phase == "FETCHING METADATA"))
        await self.db.update_job(
            job.id,
            gid=dl.gid,
            status=STATUS_DOWNLOADING,
            error_msg=None,
            options=self._touch_active_opts(job.options),
        )
        await self._save_session()
        await self._notify(job.id)
        return dl.gid

    async def fetch_magnet_metadata(
        self,
        magnet_uri: str,
        timeout_sec: float = 35.0,
    ) -> dict[str, Any]:
        """Fetch BitTorrent metadata only into ./data/staging/_meta_<id>/ and parse file list."""
        if not self._api:
            raise RuntimeError("aria2c daemon is not running.")
        meta_id = f"_meta_{secrets.token_hex(6)}"
        meta_dir = job_staging_dir(meta_id)
        meta_dir.mkdir(parents=True, exist_ok=True)
        gid: Optional[str] = None
        try:
            opts = {
                "dir": str(meta_dir),
                "bt-metadata-only": "true",
                "bt-save-metadata": "true",
                "follow-torrent": "false",
            }
            dl = await asyncio.to_thread(self._api.add_magnet, magnet_uri, opts)
            gid = dl.gid
            self._meta_gids.add(gid)

            deadline = time.monotonic() + timeout_sec
            seeders = 0
            leechers = 0
            while time.monotonic() < deadline:
                await asyncio.sleep(0.6)
                try:
                    cur = await asyncio.to_thread(self._api.get_download, gid)
                    seeders = int(getattr(cur, "num_seeders", 0) or 0)
                    leechers = max(0, int(getattr(cur, "connections", 0) or 0) - seeders)
                    if cur.is_complete:
                        torrents = list(meta_dir.glob("*.torrent"))
                        if torrents:
                            parsed = await asyncio.to_thread(parse_torrent_file, torrents[0])
                            parsed["seeders"] = seeders
                            parsed["leechers"] = leechers
                            return parsed
                    if cur.has_failed:
                        raise RuntimeError(cur.error_message or "Magnet metadata lookup failed.")
                except aria2p.ClientException:
                    break
            raise TimeoutError(f"Timed out waiting for magnet metadata ({int(timeout_sec)}s).")
        finally:
            if gid:
                self._meta_gids.discard(gid)
                try:
                    await asyncio.to_thread(self._api.client.force_remove, gid)
                except Exception:
                    pass
                try:
                    await asyncio.to_thread(self._api.client.remove_download_result, gid)
                except Exception:
                    pass
            safe_rmtree(meta_dir, STAGING_DIR)

    async def pause(self, job_id: str) -> None:
        job = await self.db.get_job(job_id)
        if not job:
            return
        if self._api and job.gid:
            try:
                await asyncio.to_thread(self._api.client.pause, job.gid)
            except Exception as exc:
                logger.debug("aria2 pause(%s): %s", job.gid, exc)
        self.telemetry.pop(job_id, None)
        self._last_telem_sig.pop(job_id, None)
        await self.db.update_job(
            job_id,
            status=STATUS_PAUSED,
            speed_bps=0.0,
            eta_seconds=None,
        )
        await self._save_session()
        await self._notify(job_id)

    async def set_allow_seeding(self, job_id: str, allow: bool) -> str:
        """Start or stop seeding on a completed torrent (never re-downloads missing files)."""
        job = await self.db.get_job(job_id)
        if not job:
            return "Job not found."
        if not self._is_torrent_source(job.url):
            return "Seeding is only available for torrents."

        if not allow:
            await self.stop_seeding(job_id)
            return f"Seeding stopped: {job.title}"

        # Only seed once the download is totally complete and the file/folder still exists on disk
        if job.status not in (STATUS_DONE, STATUS_SEEDING):
            return "Seeding is available once the download is complete."
        if not job.final_path or not Path(job.final_path).exists():
            return f"Cannot seed — downloaded file is missing or moved: {job.title}"

        if not self.is_healthy:
            ok = await self.start()
            if not ok or not self._api:
                return "aria2c daemon is unavailable."

        opts = dict(job.options or {})
        opts["allow_seeding"] = True
        await self.db.update_job(job_id, options=opts)

        # If aria2 still tracks this GID, switch seed options live
        if job.gid:
            try:
                await asyncio.to_thread(self._api.client.change_option, job.gid, self._seed_options(True))
                await asyncio.to_thread(self._api.client.unpause, job.gid)
                self.telemetry[job_id] = JobTelemetry(phase="SEEDING", is_seeding=True)
                await self.db.update_job(job_id, status=STATUS_SEEDING, speed_bps=0.0, eta_seconds=0.0, error_msg=None)
                await self._save_session()
                await self._notify(job_id)
                return f"Seeding started: {job.title}"
            except Exception as exc:
                logger.debug("Re-attaching GID %s for seeding failed (%s); re-adding torrent.", job.gid, exc)

        # Re-add completed torrent cleanly with auto-file-renaming=false so aria2 checks existing files and seeds
        dest_dir = validate_destination_dir(job.dest_dir)
        seed_opts: dict[str, Any] = {
            "dir": str(dest_dir),
            "continue": "true",
            "check-integrity": "true",
            "bt-seed-unverified": "false",
            "auto-file-renaming": "false",
            "allow-overwrite": "false",
            "file-allocation": "none",
            **self._seed_options(True),
        }
        selected_indices = job.options.get("selected_files")
        if selected_indices:
            seed_opts["select-file"] = ",".join(str(int(i)) for i in sorted(set(selected_indices)) if int(i) > 0)

        source = job.url.strip()
        try:
            if source.lower().startswith("magnet:?"):
                dl = await asyncio.to_thread(self._api.add_magnet, source, seed_opts)
            else:
                if not Path(source).is_file():
                    opts["allow_seeding"] = False
                    await self.db.update_job(job_id, options=opts)
                    return f"Cannot seed — original .torrent file was moved or deleted: {Path(source).name}"
                dl = await asyncio.to_thread(self._api.add_torrent, source, options=seed_opts)
        except Exception as exc:
            opts["allow_seeding"] = False
            await self.db.update_job(job_id, options=opts)
            return f"Could not start seeding: {exc}"

        self.telemetry[job_id] = JobTelemetry(phase="CHECKING PIECES", is_seeding=True)
        await self.db.update_job(
            job_id,
            gid=dl.gid,
            status=STATUS_SEEDING,
            speed_bps=0.0,
            eta_seconds=0.0,
            error_msg=None,
        )
        await self._save_session()
        await self._notify(job_id)
        return f"Verifying local files to start seeding: {job.title}"

    async def stop_seeding(self, job_id: str) -> None:
        """Stop an actively seeding torrent without deleting completed files, marking it DONE."""
        job = await self.db.get_job(job_id)
        if not job:
            return
        if self._api and job.gid:
            try:
                await asyncio.to_thread(self._api.client.change_option, job.gid, self._seed_options(False))
            except Exception:
                pass
            try:
                await asyncio.to_thread(self._api.client.force_remove, job.gid)
            except Exception:
                pass
            try:
                await asyncio.to_thread(self._api.client.remove_download_result, job.gid)
            except Exception:
                pass
        opts = dict(job.options or {})
        opts["allow_seeding"] = False
        self.telemetry.pop(job_id, None)
        self._last_telem_sig.pop(job_id, None)
        await self.db.update_job(
            job_id,
            gid=None,
            status=STATUS_DONE,
            speed_bps=0.0,
            eta_seconds=0.0,
            error_msg=None,
            options=opts,
        )
        await self._save_session()
        await self._notify(job_id)

    async def resume(self, job_id: str) -> None:
        job = await self.db.get_job(job_id)
        if not job or not self._api:
            return
        is_tor = self._is_torrent_source(job.url)
        if job.gid:
            try:
                if is_tor:
                    await asyncio.to_thread(
                        self._api.client.change_option,
                        job.gid,
                        self._seed_options(bool(job.options.get("allow_seeding", False))),
                    )
                await asyncio.to_thread(self._api.client.unpause, job.gid)
                self.telemetry[job_id] = JobTelemetry(phase="FINDING PEERS" if is_tor else "QUEUED")
                await self.db.update_job(
                    job_id,
                    status=STATUS_DOWNLOADING,
                    error_msg=None,
                    options=self._touch_active_opts(job.options),
                )
                await self._save_session()
                await self._notify(job_id)
                return
            except Exception:
                logger.info("GID %s no longer in aria2 session; re-queueing job %s.", job.gid, job_id)
        # Fallback: re-add cleanly (aria2 continues existing partial files via --continue=true)
        if is_tor:
            await self.add_torrent(job, job.options.get("selected_files"))
        else:
            await self.add_direct(job, int(job.options.get("connections", 16)))

    async def wipe_and_retry(self, job_id: str) -> None:
        """Delete ONLY .aria2 control files / incomplete remnants belonging to this job and restart clean."""
        job = await self.db.get_job(job_id)
        if not job:
            return
        file_paths: list[Path] = []
        if self._api and job.gid:
            try:
                dl = await asyncio.to_thread(self._api.get_download, job.gid)
                for f in dl.files:
                    if f.path:
                        file_paths.append(Path(f.path))
            except Exception:
                pass
            try:
                await asyncio.to_thread(self._api.client.force_remove, job.gid)
            except Exception:
                pass
            try:
                await asyncio.to_thread(self._api.client.remove_download_result, job.gid)
            except Exception:
                pass

        if job.staging_path:
            file_paths.append(Path(job.staging_path))
        if job.final_path and Path(f"{job.final_path}.aria2").exists():
            file_paths.append(Path(job.final_path))
        wipe_aria2_remnants(file_paths, Path(job.dest_dir))

        await self.db.update_job(
            job_id,
            gid=None,
            status=STATUS_PAUSED,
            bytes_downloaded=0,
            speed_bps=0.0,
            eta_seconds=None,
            error_msg=None,
        )
        if job.url.lower().startswith("magnet:?") or job.url.lower().endswith(".torrent"):
            await self.add_torrent(job, job.options.get("selected_files"))
        else:
            await self.add_direct(job, int(job.options.get("connections", 16)))

    async def remove_from_aria2(self, job: DownloadJob) -> None:
        """Remove task from aria2 RPC queue without deleting completed files in dest_dir."""
        if not self._api or not job.gid:
            return
        try:
            await asyncio.to_thread(self._api.client.force_remove, job.gid)
        except Exception:
            pass
        try:
            await asyncio.to_thread(self._api.client.remove_download_result, job.gid)
        except Exception:
            pass
        await self._save_session()

    async def _save_session(self) -> None:
        if not self._api:
            return
        try:
            await asyncio.to_thread(self._api.client.save_session)
        except Exception:
            pass

    @staticmethod
    def _dl_raw(dl: Any, struct_key: str, attr: str, default: Any = None) -> Any:
        """Read aria2p Download fields safely without crashing on KeyError for non-torrent jobs."""
        st = getattr(dl, "_struct", None)
        if isinstance(st, dict):
            if struct_key in st:
                return st[struct_key]
            return default
        try:
            val = getattr(dl, attr)
            return default if val is None else val
        except (KeyError, AttributeError):
            return default

    @classmethod
    def _dl_int(cls, dl: Any, struct_key: str, attr: str, default: int = 0) -> int:
        val = cls._dl_raw(dl, struct_key, attr, default)
        try:
            return int(val or 0)
        except (TypeError, ValueError):
            return default

    @classmethod
    def _dl_float(cls, dl: Any, struct_key: str, attr: str, default: float = 0.0) -> float:
        val = cls._dl_raw(dl, struct_key, attr, default)
        try:
            return float(val or 0.0)
        except (TypeError, ValueError):
            return default

    @classmethod
    def _dl_bool(cls, dl: Any, struct_key: str, attr: str, default: bool = False) -> bool:
        val = cls._dl_raw(dl, struct_key, attr, default)
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            return val.strip().lower() in ("true", "1", "yes")
        return bool(val)

    async def _poll_loop(self) -> None:
        while not self._stopping and self.is_healthy:
            sleep_sec = 2.0
            try:
                jobs = await self.db.list_jobs()
                aria_jobs = [
                    j for j in jobs
                    if j.engine == "aria2" and j.gid and j.gid not in self._meta_gids and j.status != STATUS_DONE
                ]
                has_transfer = any(j.status in (STATUS_DOWNLOADING, STATUS_VERIFYING) for j in aria_jobs)
                has_seeding = any(j.status == STATUS_SEEDING for j in aria_jobs)
                if has_transfer:
                    sleep_sec = 0.5
                elif has_seeding:
                    sleep_sec = 1.0
                for job in aria_jobs:
                    if not self._api or not job.gid:
                        continue
                    try:
                        dl = await asyncio.to_thread(self._api.get_download, job.gid)
                    except aria2p.ClientException:
                        continue
                    try:
                        await self._sync_job_from_dl(job, dl)
                    except Exception as exc:
                        logger.warning("aria2 sync error for job %s: %s", job.id, exc)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("aria2 poll error: %s", exc)
            # Fast polling only while downloads are active; 1s when seeding; 2s when idle
            await asyncio.sleep(sleep_sec)

    def _build_telemetry(self, job: DownloadJob, dl: Any, raw_status: str, downloaded: int, total: int, speed: float, dl_name: str) -> JobTelemetry:
        is_tor = self._is_torrent_source(job.url)
        seeders = self._dl_int(dl, "numSeeders", "num_seeders", 0) if is_tor else 0
        connections = self._dl_int(dl, "connections", "connections", 0)
        leechers = max(0, connections - seeders) if is_tor else 0
        ul_speed = self._dl_float(dl, "uploadSpeed", "upload_speed", 0.0)
        is_meta = (self._dl_bool(dl, "isMetadata", "is_metadata", False) if is_tor else False) or dl_name.startswith("[METADATA]")
        is_seeding = self._dl_bool(dl, "seeder", "seeder", False) and raw_status == "active" and is_tor and not is_meta
        verified_bytes = self._dl_int(dl, "verifiedLength", "verified_length", 0)
        verify_pending = self._dl_bool(dl, "verifyIntegrityPending", "verify_integrity_pending", False)

        if raw_status == "waiting":
            phase = "QUEUED"
        elif is_tor and (is_meta or (total == 0 and raw_status == "active")):
            phase = "FETCHING METADATA"
        elif verify_pending or (verified_bytes > 0 and verified_bytes < total and speed == 0 and not is_seeding):
            phase = "CHECKING PIECES"
        elif is_seeding:
            phase = "SEEDING"
        elif raw_status == "active" and speed <= 0:
            if is_tor:
                phase = "HANDSHAKING" if connections > 0 else "FINDING PEERS"
            else:
                phase = "CONNECTING"
        elif raw_status == "active":
            phase = "DOWNLOADING"
        else:
            phase = ""

        return JobTelemetry(
            phase=phase,
            seeders=seeders,
            leechers=leechers,
            connections=connections,
            upload_speed_bps=ul_speed,
            verified_bytes=verified_bytes,
            verify_pending=verify_pending,
            is_seeding=is_seeding,
            is_metadata=is_meta,
        )

    def _resolve_completed_path(self, job: DownloadJob, dl: Any) -> Optional[Path]:
        files = list(getattr(dl, "files", []) or [])
        selected_files = [f for f in files if getattr(f, "selected", True) and getattr(f, "path", None)]
        if len(selected_files) == 1:
            return Path(selected_files[0].path)
        if selected_files:
            return Path(selected_files[0].path).parent
        return None

    async def _sync_job_from_dl(self, job: DownloadJob, dl: Any) -> None:
        raw_status = str(getattr(dl, "status", "") or "")  # active | waiting | paused | error | complete | removed
        downloaded = self._dl_int(dl, "completedLength", "completed_length", 0)
        total = self._dl_int(dl, "totalLength", "total_length", 0) or job.total_bytes or 0
        speed = self._dl_float(dl, "downloadSpeed", "download_speed", 0.0)
        eta_val: Optional[float] = None
        if speed > 0 and total > downloaded:
            eta_val = (total - downloaded) / speed

        # Update title once magnet metadata resolves
        title = job.title
        try:
            dl_name = getattr(dl, "name", "") or ""
        except (KeyError, AttributeError):
            dl_name = ""
        if dl_name and (title in ("Magnet Torrent", "download") or dl_name.startswith("[METADATA]") is False and title.startswith("Magnet")):
            if not dl_name.startswith("[METADATA]"):
                title = dl_name

        telem = self._build_telemetry(job, dl, raw_status, downloaded, total, speed, dl_name)

        # Follow magnet metadata -> actual torrent GID seamlessly
        followed = self._dl_raw(dl, "followedBy", "followed_by_ids", None) or []
        if raw_status == "complete" and followed:
            next_gid = followed[0]
            self.telemetry[job.id] = JobTelemetry(
                phase="FINDING PEERS",
                seeders=telem.seeders,
                leechers=telem.leechers,
                connections=telem.connections,
            )
            await self.db.update_job(
                job.id,
                gid=next_gid,
                title=title,
                status=STATUS_DOWNLOADING,
                error_msg=None,
            )
            await self._notify(job.id)
            return

        # Handle active seeding state cleanly (aria2 stays 'active' with seeder=True while seeding)
        if telem.is_seeding:
            if not bool(job.options.get("allow_seeding", False)):
                primary_path = self._resolve_completed_path(job, dl)
                if primary_path:
                    await self.db.update_job(
                        job.id,
                        title=title,
                        final_path=str(primary_path),
                        bytes_downloaded=total or downloaded,
                        total_bytes=total or downloaded,
                    )
                await self.stop_seeding(job.id)
                return
            primary_path = self._resolve_completed_path(job, dl)
            self.telemetry[job.id] = telem
            await self.db.update_job(
                job.id,
                title=title,
                status=STATUS_SEEDING,
                final_path=str(primary_path) if primary_path else (job.final_path or job.dest_dir),
                bytes_downloaded=total or downloaded,
                total_bytes=total or downloaded,
                speed_bps=0.0,
                eta_seconds=0.0,
                error_msg=None,
            )
            await self._notify(job.id)
            return

        if raw_status == "complete":
            self.telemetry.pop(job.id, None)
            self._last_telem_sig.pop(job.id, None)
            # Verify downloaded file integrity & size
            await self.db.update_job(job.id, status=STATUS_VERIFYING, speed_bps=0.0, eta_seconds=0.0)
            await self._notify(job.id)

            files = list(getattr(dl, "files", []) or [])
            selected_files = [f for f in files if getattr(f, "selected", True) and getattr(f, "path", None)]
            primary_path: Optional[Path] = None
            if len(selected_files) == 1:
                p = Path(selected_files[0].path)
                expected_len = int(getattr(selected_files[0], "length", 0) or total or 0)
                check = await asyncio.to_thread(verify_direct_file, p, expected_len or None)
                if not check.ok:
                    await self.db.update_job(
                        job.id,
                        status=STATUS_FAILED,
                        bytes_downloaded=downloaded,
                        total_bytes=total,
                        speed_bps=0.0,
                        eta_seconds=None,
                        error_msg=check.reason[:200],
                    )
                    await self._notify(job.id)
                    return
                primary_path = p
            elif selected_files:
                # Multi-file torrent: aria2 already checked piece integrity; confirm selected files exist
                for f in selected_files:
                    fp = Path(f.path)
                    if not fp.exists():
                        await self.db.update_job(
                            job.id,
                            status=STATUS_FAILED,
                            error_msg=f"Missing torrent file: {fp.name}",
                        )
                        await self._notify(job.id)
                        return
                primary_path = Path(selected_files[0].path).parent

            await self.db.update_job(
                job.id,
                title=title,
                status=STATUS_DONE,
                final_path=str(primary_path) if primary_path else job.dest_dir,
                bytes_downloaded=total or downloaded,
                total_bytes=total or downloaded,
                speed_bps=0.0,
                eta_seconds=0.0,
                error_msg=None,
            )
            await self._save_session()
            await self._notify(job.id)
            return

        if raw_status == "error":
            self.telemetry.pop(job.id, None)
            self._last_telem_sig.pop(job.id, None)
            err_msg = str(getattr(dl, "error_message", None) or f"aria2 error code {getattr(dl, 'error_code', '?')}")
            await self.db.update_job(
                job.id,
                title=title,
                status=STATUS_FAILED,
                bytes_downloaded=downloaded,
                total_bytes=total,
                speed_bps=0.0,
                eta_seconds=None,
                error_msg=err_msg[:200],
            )
            await self._notify(job.id)
            return

        if raw_status == "paused":
            self.telemetry.pop(job.id, None)
            self._last_telem_sig.pop(job.id, None)
            new_status = STATUS_INTERRUPTED if job.status == STATUS_INTERRUPTED else STATUS_PAUSED
            await self.db.update_job(
                job.id,
                title=title,
                status=new_status,
                bytes_downloaded=downloaded,
                total_bytes=total,
                speed_bps=0.0,
                eta_seconds=None,
            )
            await self._notify(job.id)
            return

        # Keep seeding status alive while aria2 verifies local pieces after user toggled Seed ON
        if raw_status in ("active", "waiting") and job.status == STATUS_SEEDING and bool(job.options.get("allow_seeding", False)):
            if not telem.is_seeding:
                seed_phase = telem.phase if telem.phase in ("CHECKING PIECES", "FETCHING METADATA", "QUEUED") else "CHECKING PIECES"
                telem = JobTelemetry(
                    phase=seed_phase,
                    seeders=telem.seeders,
                    leechers=telem.leechers,
                    connections=telem.connections,
                    upload_speed_bps=telem.upload_speed_bps,
                    verified_bytes=telem.verified_bytes,
                    verify_pending=telem.verify_pending,
                    is_seeding=True,
                    is_metadata=telem.is_metadata,
                )
            self.telemetry[job.id] = telem
            await self.db.update_job(
                job.id,
                title=title,
                status=STATUS_SEEDING,
                speed_bps=0.0,
                eta_seconds=0.0,
                error_msg=None,
            )
            await self._notify(job.id)
            return

        if raw_status in ("active", "waiting"):
            self.telemetry[job.id] = telem
            await self.db.update_job(
                job.id,
                title=title,
                status=STATUS_DOWNLOADING,
                bytes_downloaded=downloaded,
                total_bytes=total,
                speed_bps=speed,
                eta_seconds=eta_val,
                staging_path=str(Path(dl.files[0].path)) if getattr(dl, "files", None) and dl.files[0].path else job.staging_path,
            )
            await self._notify(job.id)

    async def shutdown(self) -> None:
        """Save session and cleanly shut down ONLY our spawned aria2c daemon."""
        self._stopping = True
        if self._poll_task and not self._poll_task.done():
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
        self._poll_task = None

        if self._api:
            try:
                await asyncio.to_thread(self._api.client.save_session)
            except Exception:
                pass
            try:
                await asyncio.to_thread(self._api.client.shutdown)
            except Exception:
                pass
            self._api = None

        if self._proc is not None:
            try:
                self._proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
            self._proc = None

        ARIA2_PID_PATH.unlink(missing_ok=True)
