"""
Background window tracker.
Detects user activity via mouse movement and records the active window title
plus the executable name of the foreground process.
Mirrors the logic from the original Power Automate Desktop flow.
"""
import ctypes
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

try:
    import win32gui
    import win32api
    import win32con
    import win32process
    WIN32_AVAILABLE = True
except ImportError:
    WIN32_AVAILABLE = False


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def _get_mouse_pos() -> tuple[int, int]:
    pt = POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return (pt.x, pt.y)


def _get_active_window_title() -> str | None:
    if not WIN32_AVAILABLE:
        return None
    try:
        hwnd = win32gui.GetForegroundWindow()
        title = win32gui.GetWindowText(hwnd)
        if not title:
            return None
        # Clean commas (same as PAD flow: replace ',' with '-')
        return title.replace(",", "-")
    except Exception:
        return None


def _get_process_name() -> str | None:
    """Return the exe filename (e.g. 'AfterFX.exe') of the foreground window's process."""
    if not WIN32_AVAILABLE:
        return None
    try:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return None
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        handle = win32api.OpenProcess(
            win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid
        )
        try:
            exe_path = win32process.GetModuleFileNameEx(handle, 0)
            return Path(exe_path).name   # e.g. "AfterFX.exe"
        finally:
            win32api.CloseHandle(handle)
    except Exception:
        return None


# Callback type: (timestamp: datetime, window_title: str, time_spent_seconds: int, process_name: str | None) -> None
EntryCallback = Callable[[datetime, str, int, "str | None"], None]


class WindowTracker:
    """
    Polls mouse position every `poll_interval` seconds.
    When the mouse moves, it records the active window title and how many
    seconds elapsed since the last capture (= time spent on previous window).
    """

    def __init__(self, config: dict, on_entry: EntryCallback):
        self.config = config
        self.on_entry = on_entry

        self._poll_interval: float = config.get("poll_interval_seconds", 1.0)
        self._idle_threshold: int  = config.get("idle_threshold_seconds", 60)
        self._min_gap: float       = config.get("min_capture_gap_seconds", 2.0)

        self._running   = False
        self._paused    = False
        self._lock      = threading.Lock()
        self._thread: threading.Thread | None = None

        self._last_mouse     = _get_mouse_pos()
        self._last_capture   = datetime.now()
        self._idle_since: datetime | None = None

        self.current_window: str | None = None
        self.is_paused = False

    # ------------------------------------------------------------------ #
    # Public API                                                           #
    # ------------------------------------------------------------------ #

    def start(self):
        """Start the tracker in the current thread (blocking)."""
        self._running = True
        self._last_capture = datetime.now()
        self._last_mouse = _get_mouse_pos()
        self._loop()

    def start_background(self):
        """Start the tracker in a daemon thread."""
        self._thread = threading.Thread(target=self.start, daemon=True, name="WindowTracker")
        self._thread.start()

    def pause(self):
        with self._lock:
            self._paused = True
            self.is_paused = True

    def resume(self):
        with self._lock:
            self._paused = False
            self.is_paused = False
            self._last_capture = datetime.now()
            self._last_mouse = _get_mouse_pos()

    def stop(self):
        self._running = False

    @property
    def status(self) -> dict:
        return {
            "running": self._running,
            "paused": self._paused,
            "current_window": self.current_window,
            "idle": self._idle_since is not None,
        }

    # ------------------------------------------------------------------ #
    # Internal loop                                                        #
    # ------------------------------------------------------------------ #

    def _loop(self):
        while self._running:
            with self._lock:
                paused = self._paused
            if not paused:
                self._tick()
            time.sleep(self._poll_interval)

    def _tick(self):
        now          = datetime.now()
        current_pos  = _get_mouse_pos()
        mouse_moved  = current_pos != self._last_mouse

        if mouse_moved:
            self._last_mouse = current_pos
            self._idle_since = None

            elapsed = (now - self._last_capture).total_seconds()

            # Enforce minimum gap to avoid spamming tiny entries
            if elapsed < self._min_capture_gap:
                return

            window = _get_active_window_title()
            if window:
                self.current_window = window
                process_name = _get_process_name()
                self.on_entry(now, window, max(1, int(elapsed)), process_name)
                self._last_capture = now
        else:
            # Mouse hasn't moved — track idle time
            if self._idle_since is None:
                self._idle_since = now
            idle_seconds = (now - self._idle_since).total_seconds()
            if idle_seconds >= self._idle_threshold:
                # Reset last_capture so idle time isn't attributed to next window
                self._last_capture = now

    # Expose as property so it's always current from config
    @property
    def _min_capture_gap(self) -> float:
        return self._min_gap
