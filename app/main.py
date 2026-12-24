"""TIDM entry point: injects process-scoped PATH, handles CLI flags, and launches TUI."""

from __future__ import annotations

import argparse
import json
import signal
import sys
from pathlib import Path

# HARD REQUIREMENT: inject ./bin into os.environ["PATH"] IN-PROCESS ONLY before anything else.
from app.core.env import (
    DATA_DIR,
    ROOT_DIR,
    binary_status,
    ensure_portable_dirs,
    ensure_within,
    inject_process_path,
    setup_logging,
)

inject_process_path()

from app import __version__
from app.core.ipc import try_send_to_running_instance
from app.integrations.browser import install_browser_host, uninstall_browser_host
from app.integrations.explorer import install_explorer_hooks, uninstall_explorer_hooks


def _cmd_uninstall() -> int:
    print("============================================================")
    print("  TIDM // ZERO-TRACE UNINSTALL")
    print("============================================================")
    exp_removed = uninstall_explorer_hooks()
    if exp_removed:
        print("Removed file manager hooks:")
        for item in exp_removed:
            print(f"  - {item}")
    else:
        print("No TIDM file manager hooks were registered.")

    br_removed = uninstall_browser_host()
    if br_removed:
        print("Removed browser Native Messaging registrations:")
        for item in br_removed:
            print(f"  - {item}")
    else:
        print("No TIDM browser Native Messaging hosts were registered.")

    print("")
    print("Nothing was ever added to your global OS PATH or installed globally.")
    print("Your completed downloads in ~/Downloads were NOT touched.")
    print(f"You can now safely delete this folder to leave zero trace:\n  {ROOT_DIR}")
    print("============================================================")
    return 0


def _cmd_uninstall_explorer() -> int:
    exp_removed = uninstall_explorer_hooks()
    if exp_removed:
        print("[TIDM] Removed file manager hooks:")
        for item in exp_removed:
            print(f"  - {item}")
    else:
        print("[TIDM] No TIDM file manager hooks were registered.")
    return 0


def _cmd_uninstall_browsers() -> int:
    br_removed = uninstall_browser_host()
    if br_removed:
        print("[TIDM] Removed browser Native Messaging registrations:")
        for item in br_removed:
            print(f"  - {item}")
    else:
        print("[TIDM] No TIDM browser Native Messaging hosts were registered.")
    return 0


def _cmd_install_explorer() -> int:
    try:
        installed = install_explorer_hooks()
        print("[TIDM] Installed file manager right-click integration (user scope, no admin):")
        for item in installed:
            print(f"  + {item}")
        print("[TIDM] Run `tidm.bat --uninstall-explorer` anytime to remove cleanly.")
        return 0
    except Exception as exc:
        print(f"[TIDM] Failed to install explorer hooks: {exc}", file=sys.stderr)
        return 1


def _cmd_install_browser(extension_id: str) -> int:
    try:
        installed = install_browser_host(extension_id)
        print("[TIDM] Installed browser Native Messaging host (user scope, no admin):")
        for item in installed:
            print(f"  + {item}")
        print("[TIDM] Right-click any link, video, audio, or page -> 'Download with TIDM'.")
        print("[TIDM] Run `tidm.bat --uninstall-browsers` anytime to remove cleanly.")
        return 0
    except Exception as exc:
        print(f"[TIDM] Failed to install browser host: {exc}", file=sys.stderr)
        return 1


def _cmd_verify() -> int:
    bins = binary_status()
    all_ok = all(bins.values())
    print(f"TIDM v{__version__} | Root: {ROOT_DIR}")
    for name, present in bins.items():
        mark = "OK " if present else "MISSING"
        print(f"  [{mark}] ./bin/{name}")
    return 0 if all_ok else 1


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tidm",
        description="TIDM — Portable Zero-Footprint Terminal Internet Download Manager",
    )
    parser.add_argument("target", nargs="?", default=None, help="URL, magnet:? link, or local .torrent file")
    parser.add_argument("--dir", dest="dest_dir", default=None, help="Default destination folder")
    parser.add_argument("--referer", default=None, help="Optional HTTP Referer header")
    parser.add_argument("--title", default=None, help="Optional display title hint")
    parser.add_argument("--user-agent", default=None, help="Optional HTTP User-Agent header")
    parser.add_argument("--from-clipboard", action="store_true", help="Inspect clipboard URL/magnet on launch")
    parser.add_argument("--launch-file", dest="launch_file", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--try-ipc", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--inline", action="store_true", help="Run inside the current terminal")
    parser.add_argument("--install-explorer", action="store_true", help="Install HKCU Explorer right-click menu")
    parser.add_argument("--install-browser", metavar="EXTENSION_ID", default=None, help="Install browser Native Messaging host")
    parser.add_argument("--uninstall", action="store_true", help="Remove all TIDM OS/browser registrations cleanly")
    parser.add_argument("--uninstall-explorer", action="store_true", help="Remove only HKCU Explorer right-click hooks")
    parser.add_argument("--uninstall-browsers", action="store_true", help="Remove only browser Native Messaging registrations")
    parser.add_argument("--verify", action="store_true", help="Verify portable ./bin executables")
    parser.add_argument("--version", action="version", version=f"TIDM {__version__}")
    return parser


def main() -> int:
    ensure_portable_dirs()
    setup_logging()
    parser = _build_parser()
    args = parser.parse_args()

    if args.uninstall:
        return _cmd_uninstall()
    if args.uninstall_explorer:
        return _cmd_uninstall_explorer()
    if args.uninstall_browsers:
        return _cmd_uninstall_browsers()
    if args.install_explorer:
        return _cmd_install_explorer()
    if args.install_browser is not None:
        return _cmd_install_browser(args.install_browser)
    if args.verify:
        return _cmd_verify()

    # Load browser-provided payload safely from ./data/launch_*.json (avoids wt.exe ';' tab splitting)
    if args.launch_file:
        try:
            lf = ensure_within(Path(args.launch_file), DATA_DIR)
            if lf.is_file() and lf.name.startswith("launch_") and lf.suffix == ".json":
                data = json.loads(lf.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    if not args.target and data.get("url"):
                        args.target = str(data["url"])
                    if not args.dest_dir and data.get("dir"):
                        args.dest_dir = str(data["dir"])
                    if not args.referer and data.get("referer"):
                        args.referer = str(data["referer"])
                    if not args.title and data.get("title"):
                        args.title = str(data["title"])
                    if not args.user_agent and data.get("user_agent"):
                        args.user_agent = str(data["user_agent"])
                lf.unlink(missing_ok=True)
        except Exception:
            pass

    if args.try_ipc:
        sent = try_send_to_running_instance(
            url=args.target or "",
            dest_dir=args.dest_dir,
            referer=args.referer,
            user_agent=args.user_agent,
            title=args.title,
            from_clipboard=args.from_clipboard,
        )
        return 0 if sent else 1

    # Single-instance shortcut even if invoked directly via python -m app.main <url>
    if args.target or args.from_clipboard:
        if try_send_to_running_instance(
            url=args.target or "",
            dest_dir=args.dest_dir,
            referer=args.referer,
            user_agent=args.user_agent,
            title=args.title,
            from_clipboard=args.from_clipboard,
        ):
            return 0

    from app.ui.dashboard import TIDMApp

    app = TIDMApp(
        initial_url=args.target,
        initial_dir=args.dest_dir,
        initial_referer=args.referer,
        initial_user_agent=args.user_agent,
        from_clipboard=args.from_clipboard,
    )

    def _handle_sig(_signum: int, _frame: object) -> None:
        try:
            app.call_from_thread(app.exit)
        except Exception:
            try:
                app.exit()
            except Exception:
                pass

    signal.signal(signal.SIGINT, _handle_sig)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_sig)

    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
