"""
Storage layer.

Writes raw capture rows to:
    {root}/{Computer}/{YYYY_MM_DD}/{YYYY_MM_DD}.csv

Maintains a running hourly summary at:
    {root}/{Computer}/{YYYY_MM_DD}/{YYYY_MM_DD}_summary.csv

Summary format (one row per hour × category):
    Date, Hour, Category, TotalSeconds, TotalMinutes

The summary accumulates in memory and flushes atomically every
SUMMARY_FLUSH_INTERVAL seconds — at most that many seconds of data
are at risk if the process is killed.

The dashboard reads only summary files; raw CSVs are kept for archival
and re-categorisation but the dashboard never reads them.
"""
import csv
import socket
import threading
import time
from datetime import datetime, date
from pathlib import Path

from categories import categorize

# ── Column schemas ─────────────────────────────────────────────────────────── #

RAW_COLUMNS     = ["Timestamp", "Window Name", "Category", "Time Spent", "Day", "Computer", "Process"]
SUMMARY_COLUMNS = ["Date", "Hour", "Category", "TotalSeconds", "TotalMinutes"]

SUMMARY_FLUSH_INTERVAL = 60   # seconds between summary flushes

_COMPUTER_NAME = socket.gethostname()


class CSVStorage:
    def __init__(self, dropbox_root: str):
        self.root = Path(dropbox_root)
        self._lock = threading.Lock()

        # Hourly accumulator: {hour_str: {category: total_seconds}}
        # e.g. {"09": {"Coding": 1800, "After Effects": 900}}
        self._summary_acc: dict[str, dict[str, int]] = {}
        self._summary_date: date | None = None
        self._last_flush: float = 0.0

        # Pre-populate accumulator from today's existing summary so a
        # restart mid-day doesn't overwrite the morning's totals.
        self._restore_today_summary()

    def _restore_today_summary(self):
        """Read today's summary file (if it exists) into the in-memory accumulator.
        Called once at startup so a mid-day restart doesn't lose previous totals."""
        today = date.today()
        # Build path manually — _day_folder() would call mkdir, which is fine
        date_str     = today.strftime("%Y_%m_%d")
        summary_path = self.root / _COMPUTER_NAME / date_str / f"{date_str}_summary.csv"
        if not summary_path.exists():
            return
        try:
            with open(summary_path, newline="", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    hour = row.get("Hour", "").strip()
                    cat  = row.get("Category", "").strip()
                    secs = int(float(row.get("TotalSeconds", 0) or 0))
                    if hour and cat and secs > 0:
                        self._summary_acc.setdefault(hour, {})[cat] = (
                            self._summary_acc.get(hour, {}).get(cat, 0) + secs
                        )
            self._summary_date = today
            print(f"[Storage] Restored {today} summary from disk ({sum(len(v) for v in self._summary_acc.values())} buckets).")
        except Exception as e:
            print(f"[Storage] Could not restore today's summary: {e}")

    # ── Path helpers ──────────────────────────────────────────────────────── #

    def _day_folder(self, entry_date: date) -> Path:
        date_str = entry_date.strftime("%Y_%m_%d")
        folder = self.root / _COMPUTER_NAME / date_str
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def _raw_path(self, entry_date: date) -> Path:
        folder = self._day_folder(entry_date)
        return folder / f"{entry_date.strftime('%Y_%m_%d')}.csv"

    def _summary_path(self, entry_date: date) -> Path:
        folder = self._day_folder(entry_date)
        return folder / f"{entry_date.strftime('%Y_%m_%d')}_summary.csv"

    def get_todays_path(self) -> Path:
        return self._raw_path(date.today())

    # ── Write helpers ─────────────────────────────────────────────────────── #

    def _ensure_header(self, path: Path):
        if not path.exists() or path.stat().st_size == 0:
            with open(path, "w", newline="", encoding="utf-8") as f:
                csv.writer(f).writerow(RAW_COLUMNS)

    def _flush_summary(self, flush_date: date, acc: dict[str, dict[str, int]]):
        """Write hourly summary to disk atomically (tmp → rename)."""
        if not acc:
            return
        summary_path = self._summary_path(flush_date)
        tmp_path = summary_path.with_suffix(".tmp")
        date_iso = flush_date.strftime("%Y-%m-%d")
        try:
            with open(tmp_path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(SUMMARY_COLUMNS)
                for hour_str in sorted(acc):
                    for cat, secs in sorted(acc[hour_str].items()):
                        w.writerow([date_iso, hour_str, cat, secs, round(secs / 60, 1)])
            tmp_path.replace(summary_path)
        except Exception as e:
            print(f"[Storage] Summary flush error: {e}")
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass

    # ── Public API ────────────────────────────────────────────────────────── #

    def append(self, timestamp: datetime, window_title: str, time_spent: int,
               process_name: str | None = None):
        """Write one raw capture row and update the running hourly summary."""
        category = categorize(window_title, process_name)
        day      = timestamp.date()
        hour_str = timestamp.strftime("%H")

        row = [
            timestamp.strftime("%Y-%m-%d %H:%M:%S"),
            window_title,
            category,
            time_spent,
            day.strftime("%Y-%m-%d"),
            _COMPUTER_NAME,
            process_name or "",
        ]

        with self._lock:
            # ── Day rollover ─────────────────────────────────────────────── #
            if self._summary_date is not None and day != self._summary_date:
                self._flush_summary(self._summary_date, dict(self._summary_acc))
                self._summary_acc = {}

            self._summary_date = day

            # Accumulate into hourly bucket
            if hour_str not in self._summary_acc:
                self._summary_acc[hour_str] = {}
            self._summary_acc[hour_str][category] = (
                self._summary_acc[hour_str].get(category, 0) + time_spent
            )

            # ── Write raw row ─────────────────────────────────────────────── #
            raw = self._raw_path(day)
            self._ensure_header(raw)
            with open(raw, "a", newline="", encoding="utf-8") as f:
                csv.writer(f).writerow(row)

            # ── Periodic flush ────────────────────────────────────────────── #
            now = time.monotonic()
            if now - self._last_flush >= SUMMARY_FLUSH_INTERVAL:
                self._flush_summary(day, dict(self._summary_acc))
                self._last_flush = now

    def flush_now(self):
        """Force-flush current summary (call on clean shutdown)."""
        with self._lock:
            if self._summary_date and self._summary_acc:
                self._flush_summary(self._summary_date, dict(self._summary_acc))

    # ── File discovery ────────────────────────────────────────────────────── #

    def _is_new_format(self, path: Path) -> bool:
        try:
            with open(path, newline="", encoding="utf-8") as f:
                return f.readline().strip().startswith("Timestamp")
        except Exception:
            return False

    def list_csv_files(self) -> list[Path]:
        """Raw CSV files only (never summary files), newest first."""
        files = []
        try:
            for computer_dir in self.root.iterdir():
                if not computer_dir.is_dir():
                    continue
                for date_dir in computer_dir.iterdir():
                    if not date_dir.is_dir():
                        continue
                    for f in date_dir.glob("*.csv"):
                        if "_summary" in f.name:
                            continue
                        if self._is_new_format(f):
                            files.append(f)
        except Exception:
            pass
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return files

    def list_summary_files(self) -> list[tuple[str, Path]]:
        """Return (computer_name, path) for every summary CSV, newest first."""
        result = []
        try:
            for computer_dir in self.root.iterdir():
                if not computer_dir.is_dir() or computer_dir.name.startswith(".") or computer_dir.name == "prefs":
                    continue
                computer = computer_dir.name
                for date_dir in computer_dir.iterdir():
                    if not date_dir.is_dir():
                        continue
                    for f in date_dir.glob("*_summary.csv"):
                        result.append((computer, f))
        except Exception:
            pass
        result.sort(key=lambda t: t[1].stat().st_mtime, reverse=True)
        return result

