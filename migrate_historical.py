"""
migrate_historical.py
=====================
One-time script to migrate old Power Automate Desktop CSV data into
the "Historical Data" tab of your Google Sheet.

Old PAD format:  Date, Program, Number  (tab or comma separated)
Sheet format:    Date | Category | Total_Seconds | Total_Minutes | Day_of_Week | Computer

Data is AGGREGATED to daily category totals before pushing, which:
  - Keeps row count small (~5 K rows for 2 years vs millions of raw captures)
  - Stays well within Google Sheets' 10-million-cell limit
  - Gives exactly the resolution the dashboard needs

Run from the time-tracker folder:
    py migrate_historical.py

It will:
  1. Scan G:\\AutoScreenShot\\2024 and G:\\AutoScreenShot\\2025
  2. Calculate time spent per window by diffing consecutive timestamps
  3. Apply category matching
  4. Aggregate to daily category totals
  5. Push to the "Historical Data" tab in batches
  6. Write a .migrated marker file per source folder so nothing is re-processed
"""

import csv
import json
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

# ── Try to load categories from the same folder ────────────────────────────── #
sys.path.insert(0, str(Path(__file__).parent))
from categories import categorize

# ── Config ────────────────────────────────────────────────────────────────── #
CONFIG_PATH = Path(__file__).parent / "config.json"
MARKER_FILE  = ".migrated"
OLD_DATE_FORMATS = [
    "%m/%d/%Y %I:%M:%S %p",   # 1/1/2024 6:04:26 PM   (12-hour with AM/PM)
    "%m/%d/%Y %H:%M:%S",      # 1/1/2024 18:04:26     (24-hour)
    "%Y-%m-%d %H:%M:%S",      # 2024-01-01 17:16:17   (ISO — skip if new-format)
]
MAX_TIME_SPENT = 300          # Cap individual entries at 5 minutes
BATCH_SIZE     = 200          # Rows per API call
BATCH_DELAY    = 1.5          # Seconds between batches
TAB_NAME       = "Historical Data"
TAB_HEADERS    = ["Date", "Category", "Total_Seconds", "Total_Minutes", "Day_of_Week", "Computer"]


# ── Helpers ───────────────────────────────────────────────────────────────── #

def load_config() -> dict:
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


def parse_date(s: str) -> datetime | None:
    for fmt in OLD_DATE_FORMATS:
        try:
            return datetime.strptime(s.strip(), fmt)
        except ValueError:
            continue
    return None


def is_old_format(path: Path) -> bool:
    """Old PAD CSVs start with Date/Program/Number (not Timestamp)."""
    try:
        with open(path, newline="", encoding="utf-8", errors="ignore") as f:
            first = f.readline().strip()
        first_field = first.split("\t")[0].split(",")[0].strip().lower()
        return first_field != "timestamp"
    except Exception:
        return False


def already_migrated(path: Path) -> bool:
    return (path.parent / MARKER_FILE).exists()


def mark_migrated(path: Path):
    (path.parent / MARKER_FILE).write_text("migrated")


# ── CSV Reading ───────────────────────────────────────────────────────────── #

def read_old_csv(path: Path) -> list[dict]:
    """Read old PAD CSV → list of {ts: datetime, window: str}."""
    rows = []
    try:
        with open(path, newline="", encoding="utf-8", errors="ignore") as f:
            raw = f.read()
        first_line = raw.split("\n")[0] if raw else ""
        delimiter  = "\t" if "\t" in first_line else ","
        reader = list(csv.reader(raw.splitlines(), delimiter=delimiter))
        for row in reader:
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


# ── Aggregation ───────────────────────────────────────────────────────────── #

def aggregate_to_daily(raw_rows: list[dict], computer_name: str) -> dict:
    """
    Convert raw captures → daily category totals.

    Returns: {(date_str, category, computer): total_seconds}
    """
    totals: dict[tuple, int] = defaultdict(int)

    for i, row in enumerate(raw_rows):
        ts     = row["ts"]
        window = row["window"]

        if i + 1 < len(raw_rows):
            delta      = (raw_rows[i + 1]["ts"] - ts).total_seconds()
            time_spent = max(1, min(int(delta), MAX_TIME_SPENT))
        else:
            time_spent = 5  # last row default

        category = categorize(window)
        date_str = ts.strftime("%Y-%m-%d")
        totals[(date_str, category, computer_name)] += time_spent

    return totals


def totals_to_rows(totals: dict) -> list[list]:
    """Convert the aggregated totals dict to sheet rows, sorted by date."""
    rows = []
    for (date_str, category, computer), seconds in totals.items():
        dt          = datetime.strptime(date_str, "%Y-%m-%d")
        day_of_week = dt.strftime("%A")
        minutes     = round(seconds / 60, 2)
        rows.append([date_str, category, seconds, minutes, day_of_week, computer])
    rows.sort(key=lambda r: r[0])  # chronological
    return rows


# ── Google Sheets ─────────────────────────────────────────────────────────── #

def connect_sheets(config: dict):
    import gspread
    from google.oauth2.service_account import Credentials

    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds  = Credentials.from_service_account_file(
        config.get("google_credentials_file", "credentials.json"), scopes=scopes
    )
    client = gspread.authorize(creds)
    wb     = client.open_by_key(config["google_sheets_id"])

    try:
        sheet = wb.worksheet(TAB_NAME)
    except Exception:
        # Create the tab if it doesn't exist
        print(f"  Creating '{TAB_NAME}' tab...")
        sheet = wb.add_worksheet(title=TAB_NAME, rows=10000, cols=len(TAB_HEADERS))
        sheet.append_row(TAB_HEADERS)
        print(f"  Tab created with headers: {TAB_HEADERS}")

    # Ensure headers exist (first row)
    first_row = sheet.row_values(1)
    if not first_row or first_row[0].lower() != "date":
        sheet.insert_row(TAB_HEADERS, index=1)
        print("  Headers written.")

    return sheet


def push_rows(sheet, rows: list[list], label: str) -> int:
    """Push rows in batches with rate-limit protection."""
    total  = len(rows)
    pushed = 0
    for i in range(0, total, BATCH_SIZE):
        batch = rows[i : i + BATCH_SIZE]
        for attempt in range(3):
            try:
                sheet.append_rows(batch, value_input_option="RAW")
                break
            except Exception as e:
                if "429" in str(e) and attempt < 2:
                    wait = 60 * (attempt + 1)
                    print(f"  [rate limit] Waiting {wait}s before retry...")
                    time.sleep(wait)
                else:
                    raise
        pushed += len(batch)
        print(f"  [{label}] Pushed {pushed}/{total} rows...")
        if pushed < total:
            time.sleep(BATCH_DELAY)
    return total


# ── File Scanning ─────────────────────────────────────────────────────────── #

def find_csvs_flat(root: Path, computer_name: str) -> list[tuple[str, Path]]:
    """Scan G: drive structure: root/file.csv or root/date_folder/file.csv"""
    found = []
    try:
        for item in sorted(root.iterdir()):
            if item.is_dir():
                for f in sorted(item.glob("*.csv")):
                    if is_old_format(f) and not already_migrated(f):
                        found.append((computer_name, f))
            elif item.suffix.lower() == ".csv":
                if is_old_format(item) and not already_migrated(item):
                    found.append((computer_name, item))
    except Exception as e:
        print(f"  [!] Error scanning {root}: {e}")
    return found


# ── Main ──────────────────────────────────────────────────────────────────── #

def main():
    config = load_config()

    if not config.get("sheets_sync_enabled"):
        print("[!] sheets_sync_enabled is false in config.json. Enable it first.")
        sys.exit(1)

    print(f"Target tab: '{TAB_NAME}' in sheet {config['google_sheets_id'][:20]}...\n")
    print("Note: data will be AGGREGATED to daily category totals before upload.\n")

    # ── Collect old-format CSVs from G: drive only ───────────────────────── #
    g_drive_paths = [
        (Path(r"G:\AutoScreenShot\2024"), "G-Drive-2024"),
        (Path(r"G:\AutoScreenShot\2025"), "G-Drive-2025"),
    ]

    old_csvs: list[tuple[str, Path]] = []
    for g_path, cname in g_drive_paths:
        if g_path.exists():
            print(f"Scanning: {g_path}")
            found = find_csvs_flat(g_path, cname)
            print(f"  → {len(found)} file(s) found")
            old_csvs += found
        else:
            print(f"  [skip] {g_path} not found")

    if not old_csvs:
        print("\nNo old-format CSVs found (or all already migrated).")
        return

    old_csvs.sort(key=lambda x: str(x[1]))
    print(f"\nTotal: {len(old_csvs)} CSV file(s) to process.\n")

    # ── Read + aggregate ALL files before touching Sheets ─────────────────── #
    # Accumulate a single combined totals dict so files within the same day
    # (e.g. split across multiple CSVs) merge correctly.
    combined_totals: dict[tuple, int] = defaultdict(int)
    files_read = 0

    for computer_name, path in old_csvs:
        label = f"{computer_name}/{path.parent.name}/{path.name}"
        raw = read_old_csv(path)
        if not raw:
            print(f"  [skip] {label} — no valid rows")
            mark_migrated(path)
            continue
        daily = aggregate_to_daily(raw, computer_name)
        for key, secs in daily.items():
            combined_totals[key] += secs
        files_read += 1
        if files_read % 50 == 0:
            print(f"  Processed {files_read}/{len(old_csvs)} files...")

    rows_to_push = totals_to_rows(combined_totals)
    print(f"\nAggregated {files_read} file(s) → {len(rows_to_push):,} daily-category rows")
    print(f"(Estimated cells: {len(rows_to_push) * len(TAB_HEADERS):,} — well within 10M limit)\n")

    if not rows_to_push:
        print("Nothing to push.")
        return

    # ── Connect and push ──────────────────────────────────────────────────── #
    print("Connecting to Google Sheets...")
    sheet = connect_sheets(config)
    print("Connected.\n")

    push_rows(sheet, rows_to_push, "Historical Data")

    # ── Mark all source files as migrated ─────────────────────────────────── #
    for _, path in old_csvs:
        mark_migrated(path)

    print(f"\nDone! {len(rows_to_push):,} aggregated rows written to '{TAB_NAME}'.")


if __name__ == "__main__":
    main()
