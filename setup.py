#!/usr/bin/env python3
"""Zero-footprint portable bootstrapper for TIDM.

Downloads portable standalone binaries into ./bin/ and builds an isolated
virtual environment in ./.venv/ without installing anything globally or
modifying the OS PATH.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import venv
import zipfile
from pathlib import Path
from typing import Optional

ROOT_DIR = Path(__file__).resolve().parent
BIN_DIR = ROOT_DIR / "bin"
VENV_DIR = ROOT_DIR / ".venv"
DATA_DIR = ROOT_DIR / "data"

IS_WINDOWS = sys.platform == "win32"
IS_MACOS = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
EXE = ".exe" if IS_WINDOWS else ""

PIP_PACKAGES = [
    "textual>=0.85.0",
    "textual-image>=0.8.0",
    "yt-dlp>=2025.1.1",
    "aria2p>=0.12.0",
    "pyperclip>=1.9.0",
    "httpx>=0.27.0",
    "Pillow>=10.0.0",
    "aiosqlite>=0.20.0",
]

USER_AGENT = "TIDM-Portable-Bootstrapper/1.0"
MAX_DOWNLOAD_BYTES = 600 * 1024 * 1024  # 600 MB safety cap


def _log(msg: str) -> None:
    print(f"[TIDM SETUP] {msg}", flush=True)


def _detect_arch() -> str:
    machine = platform.machine().lower()
    if machine in ("amd64", "x86_64", "x64"):
        return "x64"
    if machine in ("arm64", "aarch64"):
        return "arm64"
    if machine in ("x86", "i386", "i686"):
        return "x86"
    return machine


def _validate_https_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise ValueError(f"Refusing non-HTTPS download URL: {url}")


def _http_get_json(url: str, timeout: int = 30) -> dict:
    _validate_https_url(url)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(16 * 1024 * 1024)
    return json.loads(raw.decode("utf-8"))


def _http_get_text(url: str, timeout: int = 30) -> str:
    _validate_https_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(4 * 1024 * 1024)
    return raw.decode("utf-8", errors="replace")


def _download_file(url: str, dest: Path, label: str, timeout: int = 120) -> str:
    """Download an HTTPS URL to `dest` with size cap and return its SHA-256 hex digest."""
    _validate_https_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    digest = hashlib.sha256()
    downloaded = 0
    last_pct = -1

    with urllib.request.urlopen(req, timeout=timeout) as resp:
        total_hdr = resp.headers.get("Content-Length")
        total = int(total_hdr) if total_hdr and total_hdr.isdigit() else 0
        if total > MAX_DOWNLOAD_BYTES:
            raise RuntimeError(f"Refusing oversized download for {label}: {total} bytes.")

        with dest.open("wb") as fh:
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                downloaded += len(chunk)
                if downloaded > MAX_DOWNLOAD_BYTES:
                    raise RuntimeError(f"Download exceeded safety cap for {label}.")
                fh.write(chunk)
                digest.update(chunk)
                if total > 0:
                    pct = int((downloaded / total) * 100)
                    if pct >= last_pct + 10 or pct == 100:
                        last_pct = pct
                        mb_done = downloaded / (1024 * 1024)
                        mb_tot = total / (1024 * 1024)
                        print(f"  -> {label}: {pct:3d}% ({mb_done:.1f}/{mb_tot:.1f} MB)", flush=True)
                elif downloaded % (5 * 1024 * 1024) < 256 * 1024:
                    print(f"  -> {label}: {downloaded / (1024 * 1024):.1f} MB downloaded", flush=True)
    return digest.hexdigest()


def _parse_expected_sha256(text: str, asset_name: str) -> Optional[str]:
    """Extract SHA-256 hash matching `asset_name` from a checksums file or single-hash text."""
    stripped = text.strip()
    if len(stripped) == 64 and all(c in "0123456789abcdefABCDEF" for c in stripped):
        return stripped.lower()
    for line in stripped.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2:
            h = parts[0].strip()
            name = parts[-1].lstrip("*").split("/")[-1]
            if len(h) == 64 and all(c in "0123456789abcdefABCDEF" for c in h):
                if name == asset_name or asset_name in line:
                    return h.lower()
    # Single hash followed by optional comment
    first = stripped.split()[0] if stripped.split() else ""
    if len(first) == 64 and all(c in "0123456789abcdefABCDEF" for c in first):
        return first.lower()
    return None


def _atomic_install_binary(src_bytes_stream, target_path: Path) -> None:
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tidm-bin-", dir=str(BIN_DIR))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out:
            shutil.copyfileobj(src_bytes_stream, out, length=1024 * 1024)
            out.flush()
            os.fsync(out.fileno())
        if not IS_WINDOWS:
            mode = tmp_path.stat().st_mode
            tmp_path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        os.replace(tmp_path, target_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _extract_binaries_from_zip(archive_path: Path, wanted_names: set[str]) -> list[str]:
    """Safely extract ONLY exact target executable basenames into ./bin/ (zip-slip immune)."""
    extracted: list[str] = []
    wanted_lower = {w.lower(): w for w in wanted_names}
    with zipfile.ZipFile(archive_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            # Ignore archive directory traversal completely; match only exact leaf filename.
            member_name = info.filename.replace("\\", "/")
            if ".." in member_name.split("/"):
                continue
            leaf = member_name.split("/")[-1]
            canonical = wanted_lower.get(leaf.lower())
            if not canonical:
                continue
            target = BIN_DIR / canonical
            with zf.open(info, "r") as src:
                _atomic_install_binary(src, target)
            extracted.append(canonical)
    return extracted


def _extract_binaries_from_tar(archive_path: Path, wanted_names: set[str]) -> list[str]:
    """Safely extract ONLY exact target executable basenames from tar archives into ./bin/."""
    extracted: list[str] = []
    wanted_lower = {w.lower(): w for w in wanted_names}
    with tarfile.open(archive_path, "r:*") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            member_name = member.name.replace("\\", "/")
            if ".." in member_name.split("/"):
                continue
            leaf = member_name.split("/")[-1]
            canonical = wanted_lower.get(leaf.lower())
            if not canonical:
                continue
            src = tf.extractfile(member)
            if src is None:
                continue
            with src:
                _atomic_install_binary(src, BIN_DIR / canonical)
            extracted.append(canonical)
    return extracted


def _find_asset(release: dict, predicate) -> Optional[dict]:
    for asset in release.get("assets", []):
        if predicate(asset.get("name", "")):
            return asset
    return None


def _verify_digest_if_available(actual_sha256: str, asset_name: str, checksum_url: Optional[str]) -> None:
    if not checksum_url:
        return
    try:
        checksum_text = _http_get_text(checksum_url, timeout=20)
        expected = _parse_expected_sha256(checksum_text, asset_name)
        if not expected:
            _log(f"Warning: could not parse checksum entry for {asset_name}; continuing.")
            return
        if actual_sha256.lower() != expected.lower():
            raise RuntimeError(
                f"SHA-256 verification FAILED for {asset_name}! "
                f"Expected {expected}, got {actual_sha256}."
            )
        _log(f"Verified SHA-256 for {asset_name}.")
    except urllib.error.URLError as exc:
        _log(f"Warning: could not fetch checksum file for {asset_name} ({exc}); continuing.")


def install_aria2(tmp_dir: Path, arch: str, force: bool = False) -> None:
    target = BIN_DIR / f"aria2c{EXE}"
    if target.is_file() and not force:
        _log(f"aria2c already present at {target}")
        return

    _log("Resolving latest official aria2 release...")
    if IS_WINDOWS:
        rel = _http_get_json("https://api.github.com/repos/aria2/aria2/releases/latest")
        if arch == "x64":
            asset = _find_asset(rel, lambda n: "win-64bit" in n.lower() and n.lower().endswith(".zip"))
        elif arch == "x86":
            asset = _find_asset(rel, lambda n: "win-32bit" in n.lower() and n.lower().endswith(".zip"))
        else:
            asset = _find_asset(rel, lambda n: "win-64bit" in n.lower() and n.lower().endswith(".zip"))
        if not asset:
            raise RuntimeError(f"Could not find Windows aria2 release asset for arch={arch}.")
        archive = tmp_dir / asset["name"]
        _log(f"Downloading {asset['name']} ({rel.get('tag_name', 'latest')})...")
        _download_file(asset["browser_download_url"], archive, "aria2c")
        got = _extract_binaries_from_zip(archive, {f"aria2c{EXE}"})
        if f"aria2c{EXE}" not in got:
            raise RuntimeError("aria2c.exe was not found inside downloaded archive.")
        _log(f"Installed {target}")
        return

    # Cross-platform fallback note (no global package manager invoked)
    raise RuntimeError(
        "Official aria2 GitHub releases do not publish standalone prebuilt binaries for "
        f"{platform.system()}/{arch}. Place a portable `aria2c` executable inside {BIN_DIR} "
        "and re-run setup.py --skip-binaries (or --verify-only)."
    )


def install_ffmpeg(tmp_dir: Path, arch: str, force: bool = False) -> None:
    ffmpeg_target = BIN_DIR / f"ffmpeg{EXE}"
    ffprobe_target = BIN_DIR / f"ffprobe{EXE}"
    if ffmpeg_target.is_file() and ffprobe_target.is_file() and not force:
        _log("ffmpeg and ffprobe already present in ./bin/")
        return

    _log("Resolving latest official portable FFmpeg build (BtbN/FFmpeg-Builds)...")
    rel = None
    try:
        rel = _http_get_json("https://api.github.com/repos/BtbN/FFmpeg-Builds/releases/latest")
    except Exception as exc:
        _log(f"GitHub BtbN lookup failed ({exc}); trying fallback if available.")

    if rel:
        if IS_WINDOWS:
            pattern = "win64-gpl.zip" if arch != "arm64" else "winarm64-gpl.zip"
            asset = _find_asset(rel, lambda n: pattern in n.lower() and "shared" not in n.lower())
        elif IS_LINUX:
            pattern = "linux64-gpl.tar.xz" if arch != "arm64" else "linuxarm64-gpl.tar.xz"
            asset = _find_asset(rel, lambda n: pattern in n.lower() and "shared" not in n.lower())
        else:
            asset = None

        if asset:
            checksum_asset = _find_asset(rel, lambda n: n.lower() == "checksums.sha256")
            archive = tmp_dir / asset["name"]
            _log(f"Downloading {asset['name']} ({rel.get('tag_name', 'latest')})...")
            sha = _download_file(asset["browser_download_url"], archive, "ffmpeg+ffprobe", timeout=300)
            _verify_digest_if_available(
                sha,
                asset["name"],
                checksum_asset["browser_download_url"] if checksum_asset else None,
            )
            wanted = {f"ffmpeg{EXE}", f"ffprobe{EXE}"}
            if archive.name.lower().endswith(".zip"):
                got = _extract_binaries_from_zip(archive, wanted)
            else:
                got = _extract_binaries_from_tar(archive, wanted)
            if not wanted.issubset(set(got)):
                raise RuntimeError(f"Expected {wanted} in archive, extracted {got}.")
            _log("Installed ffmpeg and ffprobe into ./bin/")
            return

    if IS_WINDOWS and arch != "arm64":
        url = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
        sha_url = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip.sha256"
        archive = tmp_dir / "ffmpeg-release-essentials.zip"
        _log("Downloading gyan.dev ffmpeg-release-essentials.zip...")
        sha = _download_file(url, archive, "ffmpeg+ffprobe", timeout=300)
        _verify_digest_if_available(sha, archive.name, sha_url)
        wanted = {f"ffmpeg{EXE}", f"ffprobe{EXE}"}
        got = _extract_binaries_from_zip(archive, wanted)
        if not wanted.issubset(set(got)):
            raise RuntimeError(f"Expected {wanted} in archive, extracted {got}.")
        _log("Installed ffmpeg and ffprobe into ./bin/")
        return

    raise RuntimeError(
        f"No automatic portable FFmpeg build configured for {platform.system()}/{arch}. "
        f"Place portable ffmpeg and ffprobe executables into {BIN_DIR}."
    )


def install_deno(tmp_dir: Path, arch: str, force: bool = False) -> None:
    target = BIN_DIR / f"deno{EXE}"
    if target.is_file() and not force:
        _log(f"deno already present at {target}")
        return

    target_triple: Optional[str] = None
    if IS_WINDOWS:
        target_triple = "aarch64-pc-windows-msvc" if arch == "arm64" else "x86_64-pc-windows-msvc"
    elif IS_MACOS:
        target_triple = "aarch64-apple-darwin" if arch == "arm64" else "x86_64-apple-darwin"
    elif IS_LINUX:
        target_triple = "aarch64-unknown-linux-gnu" if arch == "arm64" else "x86_64-unknown-linux-gnu"

    if not target_triple:
        raise RuntimeError(f"Unsupported platform for deno download: {platform.system()}/{arch}")

    _log("Resolving latest official deno release...")
    rel = _http_get_json("https://api.github.com/repos/denoland/deno/releases/latest")
    asset_name = f"deno-{target_triple}.zip"
    asset = _find_asset(rel, lambda n: n == asset_name)
    if not asset:
        raise RuntimeError(f"Could not find deno release asset '{asset_name}'.")
    checksum_asset = _find_asset(rel, lambda n: n == f"{asset_name}.sha256sum")

    archive = tmp_dir / asset_name
    _log(f"Downloading {asset_name} ({rel.get('tag_name', 'latest')})...")
    sha = _download_file(asset["browser_download_url"], archive, "deno", timeout=180)
    _verify_digest_if_available(
        sha,
        asset_name,
        checksum_asset["browser_download_url"] if checksum_asset else None,
    )
    got = _extract_binaries_from_zip(archive, {f"deno{EXE}"})
    if f"deno{EXE}" not in got:
        raise RuntimeError(f"deno{EXE} was not found inside downloaded archive.")
    _log(f"Installed {target}")


def build_venv(force: bool = False) -> None:
    venv_python = VENV_DIR / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")
    if force and VENV_DIR.exists():
        # Guard: only ever remove ./<ROOT>/.venv
        resolved = VENV_DIR.resolve()
        if resolved.parent != ROOT_DIR.resolve() or resolved.name != ".venv":
            raise RuntimeError(f"Refusing to remove unexpected venv path: {resolved}")
        _log("Rebuilding ./.venv...")
        shutil.rmtree(resolved)

    if not venv_python.is_file():
        _log(f"Creating isolated virtual environment at {VENV_DIR} ...")
        builder = venv.EnvBuilder(with_pip=True, clear=False, symlinks=not IS_WINDOWS)
        builder.create(str(VENV_DIR))
    else:
        _log(f"Reusing existing virtual environment at {VENV_DIR}")

    _log("Installing portable Python dependencies strictly into ./.venv ...")
    env = os.environ.copy()
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["PIP_NO_INPUT"] = "1"
    # Ensure pip never installs outside venv
    env["PIP_REQUIRE_VIRTUALENV"] = "1"
    subprocess.run(
        [str(venv_python), "-m", "pip", "install", "--upgrade", "pip"],
        check=True,
        env=env,
    )
    subprocess.run(
        [str(venv_python), "-m", "pip", "install", "--upgrade", *PIP_PACKAGES],
        check=True,
        env=env,
    )
    _log("Python dependencies installed inside ./.venv successfully.")


def verify_setup() -> bool:
    """Verify portable binaries and .venv imports strictly via process-scoped PATH."""
    ok = True
    env = os.environ.copy()
    env["PATH"] = os.pathsep.join([str(BIN_DIR.resolve()), env.get("PATH", "")])
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0

    for name, flag in (
        (f"aria2c{EXE}", "--version"),
        (f"ffmpeg{EXE}", "-version"),
        (f"ffprobe{EXE}", "-version"),
        (f"deno{EXE}", "--version"),
    ):
        path = BIN_DIR / name
        if not path.is_file():
            _log(f"MISSING binary: {path}")
            ok = False
            continue
        try:
            proc = subprocess.run(
                [str(path), flag],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
                env=env,
                creationflags=creationflags,
            )
            first_line = (proc.stdout or proc.stderr or "").splitlines()
            ver = first_line[0][:90] if first_line else f"exit={proc.returncode}"
            if proc.returncode == 0:
                _log(f"OK  {name:<12} -> {ver}")
            else:
                _log(f"ERR {name:<12} -> {ver}")
                ok = False
        except Exception as exc:
            _log(f"ERR {name:<12} -> {exc}")
            ok = False

    venv_python = VENV_DIR / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")
    if not venv_python.is_file():
        _log(f"MISSING venv python: {venv_python}")
        return False

    check_code = (
        "import textual, textual_image, yt_dlp, aria2p, pyperclip, httpx, PIL, aiosqlite; "
        "print('Imports OK | yt-dlp', yt_dlp.version.__version__, '| textual', textual.__version__)"
    )
    proc = subprocess.run(
        [str(venv_python), "-c", check_code],
        capture_output=True,
        text=True,
        timeout=25,
        check=False,
        env=env,
        creationflags=creationflags,
    )
    if proc.returncode == 0:
        _log(f"OK  .venv        -> {proc.stdout.strip()}")
    else:
        _log(f"ERR .venv        -> {(proc.stderr or proc.stdout).strip()}")
        ok = False
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description="TIDM zero-footprint portable setup")
    parser.add_argument("--skip-binaries", action="store_true", help="Skip downloading ./bin executables")
    parser.add_argument("--skip-venv", action="store_true", help="Skip creating/updating ./.venv")
    parser.add_argument("--force", action="store_true", help="Re-download binaries / rebuild .venv")
    parser.add_argument("--verify-only", action="store_true", help="Only verify existing portable setup")
    args = parser.parse_args()

    for d in (BIN_DIR, DATA_DIR, DATA_DIR / "staging", DATA_DIR / "thumbs", DATA_DIR / "logs"):
        d.mkdir(parents=True, exist_ok=True)
    session_file = DATA_DIR / "aria2.session"
    if not session_file.exists():
        session_file.touch()

    arch = _detect_arch()
    _log(f"Host detected: {platform.system()} {platform.release()} ({arch})")
    _log(f"Portable root: {ROOT_DIR}")
    _log("Zero-footprint mode: NOTHING will be installed globally or added to OS PATH.")

    if args.verify_only:
        return 0 if verify_setup() else 1

    if not args.skip_binaries:
        with tempfile.TemporaryDirectory(prefix="tidm-setup-") as tmp:
            tmp_dir = Path(tmp)
            install_aria2(tmp_dir, arch, force=args.force)
            install_ffmpeg(tmp_dir, arch, force=args.force)
            install_deno(tmp_dir, arch, force=args.force)

    if not args.skip_venv:
        build_venv(force=args.force)

    _log("Verifying portable installation...")
    ok = verify_setup()
    if ok:
        _log("Setup complete! Launch TIDM with tidm.bat (Windows) or ./tidm.sh (macOS/Linux).")
        return 0
    _log("Setup completed with verification errors. Check messages above.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
