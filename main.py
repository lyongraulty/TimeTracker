"""
Time Tracker — system tray entry point.

Usage:
    python main.py          (dev)
    TimeTracker.exe         (built with PyInstaller)

The app:
  • Runs a background window tracker (mouse-activity-based).
  • Writes enriched CSV files to Dropbox / configured path.
  • Serves a Flask dashboard at http://localhost:<port>.
  • Shows the dashboard in a native EdgeWebView2 app window.
  • Lives in the system tray — closing the window hides it, doesn't quit.
  • Can register itself as a Windows startup item (no admin required).
"""
import json
import os
import sys
import threading
import time
import winreg
from pathlib import Path

from PIL import Image, ImageDraw

import pystray
from pystray import MenuItem as Item
import webview

from paths   import EXE_DIR
from tracker import WindowTracker
from storage import CSVStorage
from api     import create_app


# ──────────────────────────────────────────────────────────────────────────────
# JS API  (functions callable from the webview frontend)
# ──────────────────────────────────────────────────────────────────────────────

class _JsApi:
    """Exposed to the dashboard JS as window.pywebview.api.*"""

    def __init__(self):
        self._window = None   # set after webview.create_window()

    def pick_folder(self):
        """Open a native OS folder-picker dialog and return the chosen path."""
        if self._window is None:
            return None
        try:
            result = self._window.create_file_dialog(webview.FOLDER_DIALOG)
            return result[0] if result else None
        except Exception as exc:
            print(f"[JsApi] pick_folder error: {exc}")
            return None


# ──────────────────────────────────────────────────────────────────────────────
# Config
# ──────────────────────────────────────────────────────────────────────────────

def load_config() -> dict:
    path = EXE_DIR / "config.json"
    if not path.exists():
        print(f"config.json not found at {path}. Copy config.example.json to config.json.")
        sys.exit(1)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ──────────────────────────────────────────────────────────────────────────────
# Windows startup (registry — no admin required)
# ──────────────────────────────────────────────────────────────────────────────

_STARTUP_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_APP_NAME    = "TimeTracker"


def _exe_path() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    return f'"{sys.executable}" "{Path(__file__).resolve()}"'


def is_startup_enabled() -> bool:
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _STARTUP_KEY)
        winreg.QueryValueEx(key, _APP_NAME)
        winreg.CloseKey(key)
        return True
    except OSError:
        return False


def set_startup(enabled: bool) -> None:
    key = winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, _STARTUP_KEY, 0, winreg.KEY_SET_VALUE
    )
    if enabled:
        winreg.SetValueEx(key, _APP_NAME, 0, winreg.REG_SZ, _exe_path())
    else:
        try:
            winreg.DeleteValue(key, _APP_NAME)
        except FileNotFoundError:
            pass
    winreg.CloseKey(key)


# ──────────────────────────────────────────────────────────────────────────────
# Tray icon image
# ──────────────────────────────────────────────────────────────────────────────

def _make_icon(paused: bool = False) -> Image.Image:
    size = 64
    img  = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d    = ImageDraw.Draw(img)
    ring = (0, 212, 170, 255) if not paused else (251, 191, 36, 255)
    hand = ring
    d.ellipse([2, 2, 62, 62], fill=(22, 27, 34, 255), outline=ring, width=4)
    cx, cy = 32, 32
    d.line([cx, cy, cx, cy - 16], fill=hand, width=4)
    d.line([cx, cy, cx + 12, cy + 6], fill=hand, width=4)
    d.ellipse([cx - 3, cy - 3, cx + 3, cy + 3], fill=hand)
    return img


# ──────────────────────────────────────────────────────────────────────────────
# Flask server thread
# ──────────────────────────────────────────────────────────────────────────────

def _run_server(app, port: int):
    import logging
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False, threaded=True)


def _wait_for_server(port: int, timeout: float = 10.0) -> bool:
    """Block until Flask is accepting connections (or timeout)."""
    import socket as _socket
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with _socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return True
        except OSError:
            time.sleep(0.1)
    return False


# ──────────────────────────────────────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────────────────────────────────────

def main():
    config = load_config()

    dropbox_root = config.get("dropbox_path", "")
    port         = config.get("dashboard_port", 5555)

    # ── Storage + tracker ─────────────────────────────────────────────────── #
    csv_storage = CSVStorage(dropbox_root)

    def on_entry(timestamp, window_title, time_spent, process_name=None):
        csv_storage.append(timestamp, window_title, time_spent, process_name)

    tracker = WindowTracker(config, on_entry)
    tracker.start_background()

    # ── Flask ─────────────────────────────────────────────────────────────── #
    flask_app = create_app(config, tracker, csv_storage)
    threading.Thread(
        target=_run_server, args=(flask_app, port),
        daemon=True, name="FlaskServer"
    ).start()

    # Wait for Flask to be ready before the webview window loads the URL
    if not _wait_for_server(port):
        print(f"[TimeTracker] WARNING: Flask did not start on port {port} in time.")

    # ── Webview window ────────────────────────────────────────────────────── #
    js_api = _JsApi()
    window = webview.create_window(
        title    = "Time Tracker",
        url      = f"http://localhost:{port}",
        width    = 1280,
        height   = 860,
        min_size = (800, 600),
        js_api   = js_api,
        # frameless = True,
    )
    js_api._window = window   # back-reference so pick_folder() can call the dialog

    def _on_closing():
        """Hide the window instead of destroying it so the app stays in tray."""
        window.hide()
        return False   # returning False cancels the webview close

    window.events.closing += _on_closing

    # ── Tray callbacks ────────────────────────────────────────────────────── #

    def open_dashboard(icon, item):
        window.show()

    def toggle_tracking(icon, item):
        if tracker.is_paused:
            tracker.resume()
            icon.icon  = _make_icon(paused=False)
            icon.title = "Time Tracker — Recording"
        else:
            tracker.pause()
            icon.icon  = _make_icon(paused=True)
            icon.title = "Time Tracker — Paused"

    def toggle_startup(icon, item):
        set_startup(not is_startup_enabled())
        icon.menu = _build_menu(icon)
        icon.update_menu()

    def quit_app(icon, item):
        tracker.stop()
        csv_storage.flush_now()
        try:
            window.destroy()
        except Exception:
            pass
        icon.stop()
        os._exit(0)

    def _build_menu(icon):
        return pystray.Menu(
            Item("Open Dashboard",   open_dashboard, default=True),
            Item("Pause / Resume",   toggle_tracking),
            pystray.Menu.SEPARATOR,
            Item(
                "Launch at Startup",
                toggle_startup,
                checked=lambda item: is_startup_enabled(),
            ),
            pystray.Menu.SEPARATOR,
            Item("Quit", quit_app),
        )

    # ── Tray icon (runs in background thread) ─────────────────────────────── #
    icon = pystray.Icon(
        name  = "TimeTracker",
        icon  = _make_icon(paused=False),
        title = "Time Tracker — Recording",
    )
    icon.menu = _build_menu(icon)

    threading.Thread(target=icon.run, daemon=True, name="TrayIcon").start()

    print(f"[TimeTracker] Dashboard: http://localhost:{port}")
    print(f"[TimeTracker] Data:      {dropbox_root}")

    # ── Webview event loop — must run on the main thread ──────────────────── #
    webview.start(debug=False)

    # webview.start() only returns if all windows are destroyed (i.e. Quit).
    # If we get here the tray's quit_app already called os._exit(0), but
    # just in case:
    os._exit(0)


if __name__ == "__main__":
    main()
