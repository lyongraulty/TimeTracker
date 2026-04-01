"""
sheets_sync.py — Incrementally pushes time-tracker summary data to a Google Sheet.

Syncs only new rows: reads the max date already in the configured tab, then
appends all summary rows with a later date.  Safe to run repeatedly — never
overwrites or deletes existing sheet data.

Required config.json keys:
    sheets_sync_enabled          : true / false
    google_sheets_id             : spreadsheet ID (from the URL)
    google_sheets_tab            : tab name, e.g. "DATA"
    google_credentials_file      : service-account JSON filename (relative to exe)
    sheets_sync_interval_minutes : how often to auto-sync (default 15)

Sheet columns (written by this script):
    Date | Hour | Computer | Category | TotalSeconds | TotalMinutes

Usage (manual one-shot):
    python sheets_sync.py
"""

import csv
import json
import sys
from pathlib import Path


SHEET_HEADER = ["Date", "Hour", "Computer", "Category", "TotalSeconds", "TotalMinutes"]


# ── Data helpers ──────────────────────────────────────────────────────────── #

def _read_summary_rows(dropbox_root: Path) -> list[dict]:
    """Read every *_summary.csv and return a flat list of dicts."""
    rows: list[dict] = []
    try:
        for computer_dir in sorted(dropbox_root.iterdir()):
            if not computer_dir.is_dir() or computer_dir.name.startswith("."):
                continue
            computer = computer_dir.name
            for date_dir in sorted(computer_dir.iterdir()):
                if not date_dir.is_dir():
                    continue
                summary = date_dir / f"{date_dir.name}_summary.csv"
                if not summary.exists():
                    continue
                try:
                    with open(summary, newline="", encoding="utf-8", errors="ignore") as f:
                        for r in csv.DictReader(f):
                            rows.append({
                                "Date":         r.get("Date", ""),
                                "Hour":         int(r.get("Hour", 0)),
                                "Computer":     computer,
                                "Category":     r.get("Category", ""),
                                "TotalSeconds": int(r.get("TotalSeconds", 0)),
                                "TotalMinutes": float(r.get("TotalMinutes", 0)),
                            })
                except Exception as exc:
                    print(f"  [sheets_sync] error reading {summary.name}: {exc}")
    except Exception as exc:
        print(f"  [sheets_sync] error scanning {dropbox_root}: {exc}")
    return rows


# ── Core sync ─────────────────────────────────────────────────────────────── #

def sync_to_sheets(config: dict, dropbox_root: Path) -> str:
    """
    Sync summary data to Google Sheets.

    Returns a status string:
        'disabled'           — sheets_sync_enabled is false
        'ok:<N>'             — successfully appended N rows
        'error:<message>'    — something went wrong
    """
    if not config.get("sheets_sync_enabled"):
        return "disabled"

    # ── Imports (optional deps) ──────────────────────────────────────────── #
    try:
        import gspread
        from google.oauth2.service_account import Credentials
    except ImportError:
        return "error:gspread / google-auth not installed (pip install gspread google-auth)"

    sheets_id  = config.get("google_sheets_id", "").strip()
    tab_name   = config.get("google_sheets_tab", "DATA").strip()
    creds_file = config.get("google_credentials_file", "credentials.json")

    if not sheets_id:
        return "error:google_sheets_id not set in config.json"

    # Resolve credentials relative to the exe / project directory
    sys.path.insert(0, str(Path(__file__).parent))
    from paths import EXE_DIR
    creds_path = EXE_DIR / creds_file
    if not creds_path.exists():
        return f"error:credentials file not found at {creds_path}"

    # ── Auth ─────────────────────────────────────────────────────────────── #
    try:
        scopes = ["https://www.googleapis.com/auth/spreadsheets"]
        creds  = Credentials.from_service_account_file(str(creds_path), scopes=scopes)
        gc     = gspread.authorize(creds)
        sh     = gc.open_by_key(sheets_id)
    except Exception as exc:
        return f"error:auth failed — {exc}"

    # ── Get or create worksheet ───────────────────────────────────────────── #
    try:
        ws = sh.worksheet(tab_name)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=tab_name, rows=100000, cols=len(SHEET_HEADER))

    # ── Determine max date already in sheet ──────────────────────────────── #
    try:
        existing = ws.get_all_values()
    except Exception as exc:
        return f"error:could not read sheet — {exc}"

    if not existing:
        # Empty sheet — write header
        try:
            ws.append_row(SHEET_HEADER, value_input_option="USER_ENTERED")
        except Exception as exc:
            return f"error:could not write header — {exc}"
        max_date = ""
    elif existing[0] != SHEET_HEADER:
        # First row doesn't look like our header — insert it
        try:
            ws.insert_row(SHEET_HEADER, 1)
        except Exception as exc:
            return f"error:could not insert header — {exc}"
        max_date = ""
    else:
        dates = [row[0] for row in existing[1:] if row and row[0]]
        max_date = max(dates) if dates else ""

    # ── Read local summary data and filter to only new rows ───────────────── #
    all_rows = _read_summary_rows(dropbox_root)
    new_rows = [r for r in all_rows if r["Date"] > max_date]
    new_rows.sort(key=lambda r: (r["Date"], r["Hour"], r["Computer"]))

    if not new_rows:
        return "ok:0"

    batch = [
        [r["Date"], r["Hour"], r["Computer"], r["Category"],
         r["TotalSeconds"], r["TotalMinutes"]]
        for r in new_rows
    ]

    try:
        ws.append_rows(batch, value_input_option="USER_ENTERED")
    except Exception as exc:
        return f"error:append failed — {exc}"

    return f"ok:{len(new_rows)}"


# ── Manual one-shot ───────────────────────────────────────────────────────── #

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent))
    config_path = Path(__file__).parent / "config.json"
    if not config_path.exists():
        print("config.json not found.")
        sys.exit(1)
    with open(config_path, encoding="utf-8") as f:
        cfg = json.load(f)
    root = Path(cfg.get("dropbox_path", ""))
    if not root.exists():
        print(f"Dropbox path not found: {root}")
        sys.exit(1)
    result = sync_to_sheets(cfg, root)
    print("Sync result:", result)
