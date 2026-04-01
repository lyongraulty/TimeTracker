"""
generate_summaries.py — one-time (and re-runnable) migration script.

For every raw CSV in the Dropbox folder tree, generates a companion
{YYYY_MM_DD}_summary.csv with per-hour, per-category totals.

Summary format:
    Date, Hour, Category, TotalSeconds, TotalMinutes

    e.g.  2026-01-15, 09, Coding, 1800, 30.0
          2026-01-15, 09, After Effects, 900, 15.0
          2026-01-15, 10, Coding, 2400, 40.0

Expected folder structure:
    {root}/{Computer}/{YYYY_MM_DD}/{YYYY_MM_DD}.csv

Safe to re-run:
  • Skips a summary that is already newer than its raw file.
  • Pass --force to regenerate everything unconditionally.

Usage:
    python generate_summaries.py
    python generate_summaries.py --force
    python generate_summaries.py --root "D:\\MyCloud\\TimeTracker"
"""

import argparse
import csv
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from categories import categorize

SUMMARY_COLUMNS = ["Date", "Hour", "Category", "TotalSeconds", "TotalMinutes"]
MAX_DURATION    = 300   # cap single-entry duration at 5 minutes (same as copy_to_dropbox)

OLD_TS_FORMATS = [
    "%Y-%m-%d %H:%M:%S",
    "%m/%d/%Y %I:%M:%S %p",
    "%m/%d/%Y %H:%M:%S",
]


# ── Helpers ────────────────────────────────────────────────────────────────── #

def _parse_ts(val: str) -> datetime | None:
    """Try to parse a datetime string in any known format."""
    val = str(val).strip()
    for fmt in OLD_TS_FORMATS:
        try:
            return datetime.strptime(val, fmt)
        except ValueError:
            continue
    # ISO partial: "2026-01-15 09:23:45" — already covered above,
    # but handle truncated versions too
    if len(val) >= 16:
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(val[:16], fmt[:len(fmt)])
            except ValueError:
                continue
    return None


def _read_duration(row: dict) -> int:
    for col in ("Time Spent", "Duration", "time_spent", "duration"):
        val = row.get(col, "")
        if val:
            try:
                return max(0, int(float(val)))
            except (ValueError, TypeError):
                pass
    return 0


def _is_summary(path: Path) -> bool:
    return "_summary" in path.name


def _load_entries(raw_path: Path) -> list[tuple[datetime, str, int]]:
    """
    Read a raw capture file and return (timestamp, category, duration_secs) tuples.

    Handles two formats automatically:
      • New format  — Timestamp, Window Name, Category, Time Spent, ...
      • Old PAD fmt — Date/Timestamp + Window title, no duration column.
                      Duration is computed from consecutive timestamp gaps.
    Both tab-delimited and comma-delimited files are supported.
    """
    entries: list[tuple[datetime, str, int]] = []

    try:
        with open(raw_path, newline="", encoding="utf-8", errors="ignore") as f:
            raw_text = f.read()
        if not raw_text.strip():
            return []

        first_line = raw_text.split("\n")[0]
        delimiter  = "\t" if "\t" in first_line else ","
        rows = list(csv.DictReader(raw_text.splitlines(), delimiter=delimiter))
        if not rows:
            return []

        # Detect format: does any row have a non-zero duration column?
        has_duration = any(_read_duration(r) > 0 for r in rows[:30])

        if has_duration:
            # ── New format ────────────────────────────────────────────────── #
            # Check whether a Process column is present (new V1.2+ files)
            has_process = any(row.get("Process") for row in rows[:30])
            for row in rows:
                secs = _read_duration(row)
                if secs <= 0:
                    continue
                # Re-categorize on-the-fly if Process column present; otherwise
                # fall back to the stored Category value (backward-compatible).
                proc = (row.get("Process") or "").strip() or None
                if has_process and proc:
                    window = (row.get("Window Name") or row.get("window_name") or "").strip()
                    cat = categorize(window, proc) if window else "Uncategorized"
                else:
                    cat = (row.get("Category") or "").strip() or "Uncategorized"
                ts_str = (row.get("Timestamp") or row.get("timestamp") or "").strip()
                ts = _parse_ts(ts_str)
                if ts is None:
                    continue
                entries.append((ts, cat, secs))

        else:
            # ── Old PAD format: compute duration from timestamp gaps ───────── #
            timed: list[tuple[datetime, str]] = []
            for row in rows:
                # Find timestamp: try known column names, then all values
                ts = None
                for col in ("Timestamp", "timestamp", "Date", "date"):
                    if row.get(col):
                        ts = _parse_ts(row[col])
                        if ts:
                            break
                if ts is None:
                    for val in row.values():
                        ts = _parse_ts(val)
                        if ts:
                            break
                if ts is None:
                    continue

                # Find window title: try known names, then second column value
                window = (row.get("Window Name") or row.get("WindowTitle") or
                          row.get("Program") or row.get("window") or "").strip()
                if not window:
                    vals = list(row.values())
                    window = vals[1].strip() if len(vals) > 1 else ""
                if not window:
                    continue
                timed.append((ts, window))

            timed.sort(key=lambda x: x[0])

            for i, (ts, window) in enumerate(timed):
                if i + 1 < len(timed):
                    delta = (timed[i + 1][0] - ts).total_seconds()
                    duration = max(1, min(int(delta), MAX_DURATION))
                else:
                    duration = 5
                cat = categorize(window)
                entries.append((ts, cat, duration))

    except Exception as e:
        print(f"    [ERROR] reading {raw_path.name}: {e}")

    return entries


# ── Temporal smoothing ─────────────────────────────────────────────────────── #

def _smooth_categories(
    entries: list[tuple], gap_secs: int = 120
) -> list[tuple]:
    """
    Replace Uncategorized entries sandwiched between the same known category
    on both sides, provided the total span (prev → next categorized entry)
    is within gap_secs.

    Example — gap_secs=120:
        [After Effects 5:57] [Composition Marker/Uncategorized 5:58 (30s)]
        [After Effects 5:59]  →  middle entry becomes After Effects.

    Handles runs of multiple consecutive Uncategorized entries: every entry
    in the run is checked independently against its nearest categorized
    neighbours, so a long run that spans the gap threshold won't be smoothed.
    """
    if not entries:
        return entries

    result = list(entries)
    n      = len(result)

    for i, (ts, cat, _dur) in enumerate(result):
        if cat != "Uncategorized":
            continue

        # Nearest categorized entry before this one
        prev_cat: str | None = None
        prev_ts              = None
        for j in range(i - 1, -1, -1):
            if result[j][1] != "Uncategorized":
                prev_cat, prev_ts = result[j][1], result[j][0]
                break

        # Nearest categorized entry after this one
        next_cat: str | None = None
        next_ts              = None
        for j in range(i + 1, n):
            if result[j][1] != "Uncategorized":
                next_cat, next_ts = result[j][1], result[j][0]
                break

        # Both neighbours must agree AND the full span must be within threshold
        if prev_cat and prev_cat == next_cat and prev_ts and next_ts:
            total_span = (next_ts - prev_ts).total_seconds()
            if total_span <= gap_secs:
                result[i] = (ts, prev_cat, _dur)

    return result


# ── Core function ──────────────────────────────────────────────────────────── #

def generate_summary(raw_path: Path, force: bool = False,
                     smooth_gap_secs: int = 120) -> str:
    """
    Generate an hourly summary CSV alongside raw_path.
    Returns 'written', 'skipped', or 'empty'.

    smooth_gap_secs — max span (seconds) over which Uncategorized entries
                      sandwiched between the same category are re-labelled.
                      Set to 0 to disable smoothing.
    """
    date_stem    = raw_path.stem
    summary_path = raw_path.with_name(f"{date_stem}_summary.csv")

    if not force and summary_path.exists():
        if summary_path.stat().st_mtime >= raw_path.stat().st_mtime:
            return "skipped"

    entries = _load_entries(raw_path)
    if not entries:
        return "empty"

    if smooth_gap_secs > 0:
        entries = _smooth_categories(entries, gap_secs=smooth_gap_secs)

    hourly: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    date_iso = date_stem.replace("_", "-")

    for ts, cat, secs in entries:
        hour_str = ts.strftime("%H")
        date_iso = ts.strftime("%Y-%m-%d")   # use real date from data
        hourly[hour_str][cat] += secs

    if not hourly:
        return "empty"

    tmp = summary_path.with_suffix(".tmp")
    try:
        with open(tmp, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(SUMMARY_COLUMNS)
            for hour_str in sorted(hourly):
                for cat, secs in sorted(hourly[hour_str].items()):
                    w.writerow([date_iso, hour_str, cat, secs, round(secs / 60, 1)])
        tmp.replace(summary_path)
        return "written"
    except Exception as e:
        print(f"    [ERROR] writing {summary_path.name}: {e}")
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return "empty"


# ── Main ───────────────────────────────────────────────────────────────────── #

def main():
    parser = argparse.ArgumentParser(
        description="Generate hourly summary CSVs alongside existing raw capture files."
    )
    parser.add_argument(
        "--root", default=None,
        help="Dropbox root path (default: read from config.json)"
    )
    parser.add_argument(
        "--force", action="store_true",
        help="Regenerate all summaries even if already up-to-date"
    )
    parser.add_argument(
        "--smooth-gap", type=int, default=None,
        help="Smoothing gap in seconds (default: read from config.json, fallback 120). Set 0 to disable."
    )
    args = parser.parse_args()

    # Resolve root + smoothing gap from config
    smooth_gap = 120   # default
    if args.root:
        root = Path(args.root)
    else:
        config_path = Path(__file__).parent / "config.json"
        if not config_path.exists():
            print("config.json not found. Use --root to specify the path.")
            sys.exit(1)
        with open(config_path, encoding="utf-8") as f:
            cfg = json.load(f)
        root      = Path(cfg.get("dropbox_path", ""))
        smooth_gap = cfg.get("smoothing_gap_seconds", 120)

    if args.smooth_gap is not None:
        smooth_gap = args.smooth_gap   # CLI flag overrides config

    if not root or not root.exists():
        print(f"Root path does not exist: {root}")
        sys.exit(1)

    print(f"Root:        {root}")
    print(f"Mode:        {'force regenerate' if args.force else 'skip up-to-date'}")
    print(f"Smooth gap:  {smooth_gap}s{' (disabled)' if smooth_gap == 0 else ''}")
    print()

    counts = {"written": 0, "skipped": 0, "empty": 0, "total": 0}

    for computer_dir in sorted(root.iterdir()):
        if not computer_dir.is_dir() or computer_dir.name.startswith("."):
            continue
        print(f"[{computer_dir.name}]")

        for date_dir in sorted(computer_dir.iterdir()):
            if not date_dir.is_dir():
                continue

            raw_files = [
                f for f in date_dir.glob("*.csv")
                if not _is_summary(f)
            ]

            for raw in raw_files:
                counts["total"] += 1
                result = generate_summary(raw, force=args.force,
                                          smooth_gap_secs=smooth_gap)
                counts[result] += 1
                if result == "written":
                    print(f"  ✓  {date_dir.name}/{raw.stem}_summary.csv")
                elif result == "empty":
                    print(f"  –  {date_dir.name}/{raw.name}  (no data)")

    print()
    print(
        f"Done.  Total: {counts['total']}  |  "
        f"Written: {counts['written']}  |  "
        f"Skipped (up-to-date): {counts['skipped']}  |  "
        f"Empty: {counts['empty']}"
    )


if __name__ == "__main__":
    main()
