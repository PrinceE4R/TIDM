# TIDM — Terminal Internet Download Manager

A portable, zero-footprint Terminal UI (TUI) download manager built with **Python + Textual** featuring a stark black-and-white brutalist interface, full mouse click support, in-terminal thumbnails, IDM-style 16-connection direct acceleration (`aria2c`), BitTorrent/Magnet support with file selection, YouTube/media downloading (`yt-dlp` + `ffmpeg` + `ffprobe` + `deno`), crash-proof pause/resume across restarts, Explorer right-click hooks, and a Chrome/Edge/Brave Manifest V3 browser extension.

---

## Zero-Footprint Guarantee

- **Nothing** is installed globally (no global `pip`, no `winget`/`brew`/`apt`, no global `PATH` edits).
- All binaries live strictly inside `./bin/` (`aria2c`, `ffmpeg`, `ffprobe`, `deno`) and are injected into `os.environ["PATH"]` **in-process only**.
- All Python packages live strictly inside `./.venv/`.
- All runtime state, logs, staged downloads, and cached thumbnails live inside `./data/`.
- OS/browser hooks are **opt-in**, user-scoped (`HKCU` only — no admin rights), and completely removed by `--uninstall`.
- **Completed downloads in `~/Downloads` are NEVER overwritten or deleted by TIDM.**

---

## Safety Systems Built In

1. **Atomic Staging & Verification**
   - `yt-dlp` downloads run in an isolated subprocess strictly inside `./data/staging/<job_id>/`.
   - After `ffmpeg` muxing finishes with exit code `0`, `ffprobe` validates the container, streams, and duration **before** moving the file to your destination folder.
   - Cross-drive moves use write-to-temp + `fsync` + atomic `os.replace`.
2. **Collision-Safe File Saving**
   - Existing files in `~/Downloads` (or any custom folder) are **never overwritten**; colliding names automatically become `file (1).ext`, `file (2).ext`, etc.
3. **Path & Directory Guards**
   - Blocks saving directly into drive roots, OS system folders (`C:\Windows`, `Program Files`, `/System`, `/usr`, etc.), or TIDM's own `./bin/`, `./app/`, `./.venv/`, `./extension/` folders.
   - Sanitizes untrusted filenames (strips traversal `..`, invalid characters, Windows reserved names like `CON`/`NUL`, and caps length to avoid `MAX_PATH` errors).
   - Verifies free disk space before starting downloads when size is known.
   - Every staging/wipe deletion is strictly verified inside its allowed directory (`ensure_within`).
4. **Crash Recovery & Persistent Pause/Resume**
   - On startup, any job left in `DOWNLOADING`/`VERIFYING` after a crash or closed terminal becomes `INTERRUPTED` (preserving `.part` files and `aria2.session` byte offsets).
   - Clicking `RESUME` continues from existing partial data and automatically refreshes expired YouTube signed URLs.
   - On corruption, HTTP `416`, or `ffprobe` failure, the job shows `CORRUPT/FAILED` with a 1-line reason and a **`WIPE & RETRY`** button that removes only incomplete remnants and restarts clean.
5. **Loopback-Only Security**
   - Both the local `aria2c` RPC daemon and the single-instance IPC server (`127.0.0.1:45821`) bind strictly to localhost with high-entropy per-session secret tokens verified via constant-time comparison.
   - Only `http://`, `https://`, `magnet:?`, and existing `.torrent` file paths are accepted.
6. **Clean Shutdown**
   - Exiting (`Q`, `Ctrl+C`, or closing gracefully) pauses `yt-dlp` workers cleanly, saves `aria2.session`, shuts down `aria2c`, commits SQLite WAL state, and cleans up child processes.

---

## Setup

### Windows 11 / 10 (PowerShell)
```powershell
powershell -ExecutionPolicy Bypass -File .\setup.ps1
```

### macOS / Linux
```bash
python3 setup.py
```

*(Downloads portable `aria2c`, `ffmpeg`, `ffprobe`, and `deno` into `./bin/` and creates `./.venv/`.)*

To verify binaries and imports at any time:
```powershell
.\tidm.bat --verify
```

---

## Basic Usage

### Launch
- **Windows:** Double-click `tidm.bat` or run `.\tidm.bat` (opens in Windows Terminal when available).
- **macOS / Linux:** Run `./tidm.sh`.

### Pass a link directly
```powershell
.\tidm.bat "https://example.com/file.zip"
.\tidm.bat "magnet:?xt=urn:btih:..."
.\tidm.bat "C:\path\to\file.torrent"
.\tidm.bat --dir "D:\MyDownloads" --from-clipboard
```

### Inside the App
- **Add a download:** Paste a URL / magnet / `.torrent` path and click **`PASTE & INSPECT`** (or press **`Ctrl+V`**), or type it in the box and click **`INSPECT`**.
- **Clipboard auto-detect:** If a valid link is already on your clipboard at launch, click **`INSPECT LINK`** on the top prompt banner.
- **Inspect Modal:**
  - **YouTube / Media:** True aspect-ratio-locked thumbnail preview + presets for `BEST MAX`, `4K 60FPS`, `4K`, `1440P 60`, `1080P 60`, `1080P`, `720P`, `480P`, audio-only `MP3 320`, `MP3 192`, `M4A AAC`, `FLAC`, `OPUS`, `WAV`, container selector (`MP4` / `MKV` / `WEBM`), optional `SUBS` / `THUMBNAIL` / `CHAPTERS & META` embeds, and expandable `ALL FORMATS` picker (up to 120 real streams).
  - **Direct Files:** Choose connection count (`1X`–`16X`, default `16X`) and confirm resume support (`Accept-Ranges`).
  - **Torrents / Magnets:** Wait for metadata (or start immediately), pick which files to keep using the checkboxes, and check seed/peer counts.
  - **Destination:** Defaults to `~/Downloads`. Click `DEFAULT` to reset or type any safe absolute folder path.
- **Color Themes (Persisted Automatically):**
  - Click **`THEME: PAPER`** (or press **`T`**) to pick from **`PAPER`** (default aesthetic B/W), **`OBSIDIAN`** (dark B/W), **`VOLT`**, **`ACID`**, or **`COBALT`**, or click **`CYCLE COLOR`** to jump between palettes. Your choice is saved inside `./data/settings.json`.
- **Queue Controls (mouse-clickable pill buttons):**
  - **`PAUSE` / `RESUME`** — safe across restarts.
  - **`WIPE & RETRY`** — appears on failed/corrupt jobs to delete broken partial chunks and restart clean.
  - **`OPEN FOLDER`** — opens the destination folder and highlights the completed file.
  - **`DELETE`** — asks for confirmation, removes the queue entry & staging remnants, and keeps finished files safe.
- **Keyboard shortcuts:** `Ctrl+V` paste & inspect · `T` themes · `Esc` close modal · `Q` quit cleanly.

---

## Optional Integrations (No Admin Required)

### Explorer Right-Click Menu (Windows HKCU)
```powershell
.\tidm.bat --install-explorer
```
Adds:
- Right-click `.torrent` files → **Download with TIDM**
- Right-click a folder or folder background → **Download Clipboard URL Here with TIDM**

### Browser Extension (Chrome / Edge / Brave)
1. Open `chrome://extensions` (or `edge://extensions` / `brave://extensions`).
2. Enable **Developer mode** (top right).
3. Click **Load unpacked** and select the `./extension/` folder inside TIDM.
4. Copy the generated 32-character **Extension ID**.
5. Register the portable Native Messaging bridge:
   ```powershell
   .\tidm.bat --install-browser <YOUR_32_CHAR_EXTENSION_ID>
   ```
6. Right-click any link, video, audio element, or page → **Download with TIDM**, or click the toolbar icon → **SEND ACTIVE TAB**.

---

## Zero-Trace Uninstall

```powershell
.\tidm.bat --uninstall
```

This removes all TIDM Explorer context-menu entries and browser Native Messaging registrations (verifying TIDM ownership first) without touching your downloads in `~/Downloads`. You can then safely delete the entire `tidm/` folder to leave zero trace on your system.

---

## Logs & Troubleshooting

- Rotating app logs: `./data/logs/tidm.log`
- Persistent database: `./data/state.db`
- aria2 session file: `./data/aria2.session`
- In-progress media staging: `./data/staging/`
- Cached thumbnails: `./data/thumbs/`
