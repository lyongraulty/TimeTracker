"""
copy_to_dropbox.py
==================
Copies old PAD CSV files from G: drive into the Dropbox time-tracker folder,
converting to new format along the way so the dashboard reads them automatically.

Old format:  tab-delimited  →  Date | Program | Number
New format:  comma CSV       →  Timestamp | Window Name | Category | Time Spent | Day | Computer

Source folders:
  G:\\AutoScreenShot\\2024   (computer label: G-Drive-2024)
  G:\\AutoScreenShot\\2025   (computer label: G-Drive-2025)

Destination:
  {dropbox_path}\\G-Drive-YYYY\\YYYY_MM_DD\\YYYY_MM_DD.csv

Run from the time-tracker folder:
    py copy_to_dropbox.py

Safe to re-run — already-converted destination files are skipped.
"""

import csv
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from categories import categorize

# ── Config ────────────────────────────────────────────────────────────────── #
CONFIG_PATH    = Path(__file__).parent / "config.json"
MAX_TIME_SPENT = 300   # cap per entry at 5 minutes

NEW_COLUMNS = ["Timestamp", "Window Name", "Category", "Time Spent", "Day", "Computer"]

OLD_DATE_FORMATS = [
    "%m/%d/%Y %I:%M:%S %p",   # 1/1/2024 6:04:26 PM
    "%m/%d/%Y %H:%M:%S",      # 1/1/2024 18:04:26
    "%Y-%m-%d %H:%M:%S",      # 2024-01-01 17:16:17
]

SOURCES = [
    (Path(r"G:\AutoScreenShot\2024"), "G-Drive-2024"),
    (Path(r"G:\AutoScreenShot\2025"), "G-Drive-2025"),
]


# ── Helpers ───────────────────────────────────────────────────────────────── #

def load_dropbox_path() -> Path:
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return Path(json.load(f)["dropbox_path"])


def parse_date(s: str) -> datetime | None:
    for fmt in OLD_DATE_FORMATS:
        try:
            return datetime.strptime(s.strip(), fmt)
        except ValueError:
            continue
    return None


def read_old_csv(path: Path) -> list[dict]:
    """Read old PAD CSV → list of {ts, window}. Auto-detects tab vs comma."""
    rows = []
    try:
        with open(path, newline="", encoding="utf-8", errors="ignore") as f:
            raw = f.read()
        first_line = raw.split("\n")[0] if raw else ""
        delimiter  = "\t" if "\t" in first_line else ","
        for row in csv.reader(raw.splitlines(), delimiter=delimiter):
            if len(row) < 2:
                continue
            if row[0].strip().lower() in ("date", "column1", "timestamp", ""):
                continue
            ts = parse_date(row[0])
            if ts is None:
                continue
            window = row[1].strip()
            if window:
                rows.append({"ts": ts, "window": window})
    except Exception as e:
        print(f"  [!] Could not read {path.name}: {e}")
    return rows


def convert_rows(raw: list[dict], computer: str) -> dict[str, list[list]]:
    """
    Convert raw captures to new-format rows, grouped by date string (YYYY-MM-DD).
    Returns {date_str: [row, row, ...]}
    """
    by_date: dict[str, list[list]] = defaultdict(list)
    for i, entry in enumerate(raw):
        ts     = entry["ts"]
        window = entry["window"]

        if i + 1 < len(raw):
            delta      = (raw[i + 1]["ts"] - ts).total_seconds()
            time_spent = max(1, min(int(delta), MAX_TIME_SPENT))
        else:
            time_spent = 5

        category = categorize(window)
        date_str = ts.strftime("%Y-%m-%d")
        by_date[date_str].append([
            ts.strftime("%Y-%m-%d %H:%M:%S"),
            window,
            category,
            time_spent,
            date_str,
            computer,
        ])
    return by_date


def find_source_csvs(root: Path) -> list[Path]:
    """Return all .csv files under root (any depth), ignoring non-csv files."""
    csvs = []
    try:
        for item in root.rglob("*"):
            if item.is_file() and item.suffix.lower() == ".csv":
                csvs.append(item)
    except Exception as e:
        print(f"  [!] Error scanning {root}: {e}")
    return sorted(csvs)


def write_dest_csv(dest_path: Path, rows: list[list]):
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with open(dest_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(NEW_COLUMNS)
        w.writerows(rows)


# ── Main ──────────────────────────────────────────────────────────────────── #

def main():
    dropbox_root = load_dropbox_path()
    print(f"Dropbox root: {dropbox_root}\n")

    total_files_read  = 0
    total_files_written = 0
    total_rows        = 0
    skipped_exists    = 0

    for source_root, computer_name in SOURCES:
        if not source_root.exists():
            print(f"[skip] {source_root} — not found\n")
            continue

        print(f"Scanning {source_root}  (label: {computer_name})")
        source_csvs = find_source_csvs(source_root)
        print(f"  Found {len(source_csvs)} CSV file(s)")

        # Accumulate all rows across all source files, then group by date
        # (multiple source files may contribute to the same day)
        all_raw: list[dict] = []
        for src in source_csvs:
            raw = read_old_csv(src)
            all_raw.extend(raw)
            total_files_read += 1

        if not all_raw:
            print("  No valid rows found.\n")
            continue

        # Sort by timestamp before grouping (source files may be out of order)
        all_raw.sort(key=lambda r: r["ts"])

        by_date = convert_rows(all_raw, computer_name)
        print(f"  Converted {len(all_raw):,} captures across {len(by_date)} day(s)")

        for date_str, rows in sorted(by_date.items()):
            folder_name = date_str.replace("-", "_")   # YYYY_MM_DD
            dest_path   = dropbox_root / computer_name / folder_name / f"{folder_name}.csv"

            if dest_path.exists():
                skipped_exists += 1
                continue

            write_dest_csv(dest_path, rows)
            total_files_written += 1
            total_rows += len(rows)

        print(f"  Written: {total_files_written} new day-file(s) so far\n")

    print("─" * 50)
    print(f"Source files read:    {total_files_read:,}")
    print(f"Day-files written:    {total_files_written:,}")
    print(f"Rows written:         {total_rows:,}")
    if skipped_exists:
        print(f"Skipped (exist):      {skipped_exists}")
    print("\nDone! Restart the tracker app (or wait for auto-refresh)")
    print("and the dashboard History view will include the imported data.")


if __name__ == "__main__":
    main()
