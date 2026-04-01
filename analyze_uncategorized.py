"""
analyze_uncategorized.py

Scans all raw capture CSVs and tallies window titles that land in
'Uncategorized'. Prints a ranked report of the most time-wasting gaps,
with suggested category assignments.

Usage:
    py -3.12 analyze_uncategorized.py
    py -3.12 analyze_uncategorized.py --top 50
    py -3.12 analyze_uncategorized.py --root "D:\\MyCloud\\TimeTracker"
"""
import argparse
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from categories import categorize

RESERVED_DIRS = {"prefs"}


def scan(root: Path, top_n: int):
    # ── tally uncategorized window titles ─────────────────────────────────── #
    title_secs:  dict[str, int] = defaultdict(int)   # title → total seconds
    total_secs   = 0
    uncat_secs   = 0

    for computer_dir in sorted(root.iterdir()):
        if not computer_dir.is_dir():
            continue
        if computer_dir.name.startswith(".") or computer_dir.name in RESERVED_DIRS:
            continue
        for date_dir in sorted(computer_dir.iterdir()):
            if not date_dir.is_dir():
                continue
            for csv_path in date_dir.glob("*.csv"):
                if "_summary" in csv_path.name:
                    continue
                try:
                    with open(csv_path, newline="", encoding="utf-8", errors="ignore") as f:
                        first = f.readline()
                        if "Timestamp" not in first:
                            continue   # skip old PAD format
                        f.seek(0)
                        for row in csv.DictReader(f):
                            secs = int(float(row.get("Time Spent") or 0))
                            if secs <= 0:
                                continue
                            total_secs += secs
                            title  = (row.get("Window Name") or "").strip()
                            proc   = (row.get("Process") or "").strip() or None
                            cat    = categorize(title, proc)
                            if cat == "Uncategorized":
                                uncat_secs += secs
                                key = f"{title}  [{proc}]" if proc else title
                                title_secs[key] += secs
                except Exception as e:
                    print(f"  [skip] {csv_path.name}: {e}")

    if not title_secs:
        print("No uncategorized entries found — great!")
        return

    # ── rank and print ─────────────────────────────────────────────────────── #
    ranked = sorted(title_secs.items(), key=lambda x: x[1], reverse=True)[:top_n]
    total_h   = total_secs  / 3600
    uncat_h   = uncat_secs  / 3600
    uncat_pct = uncat_secs / total_secs * 100 if total_secs else 0

    print(f"\n{'─'*72}")
    print(f"  UNCATEGORIZED ANALYSIS")
    print(f"{'─'*72}")
    print(f"  Total tracked time : {total_h:.1f} h")
    print(f"  Uncategorized time : {uncat_h:.1f} h  ({uncat_pct:.1f}%)")
    print(f"  Unique titles      : {len(title_secs)}")
    print(f"{'─'*72}")
    print(f"  {'TIME':>8}   {'%UNCAT':>6}   WINDOW TITLE  [process]")
    print(f"{'─'*72}")

    shown_secs = 0
    for title, secs in ranked:
        pct = secs / uncat_secs * 100
        shown_secs += secs
        h, rem = divmod(secs, 3600)
        m = rem // 60
        time_str = f"{h}h {m:02d}m" if h else f"{m}m {rem%60:02d}s"
        print(f"  {time_str:>8}   {pct:>5.1f}%   {title}")

    shown_pct = shown_secs / uncat_secs * 100 if uncat_secs else 0
    print(f"{'─'*72}")
    print(f"  Top {len(ranked)} entries account for {shown_pct:.0f}% of uncategorized time.")
    print(f"{'─'*72}\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=None)
    parser.add_argument("--top",  type=int, default=40)
    args = parser.parse_args()

    if args.root:
        root = Path(args.root)
    else:
        cfg_path = Path(__file__).parent / "config.json"
        if not cfg_path.exists():
            print("config.json not found. Use --root to specify path.")
            sys.exit(1)
        with open(cfg_path, encoding="utf-8") as f:
            cfg = json.load(f)
        root = Path(cfg.get("dropbox_path", ""))

    if not root or not root.exists():
        print(f"Root path not found: {root}")
        sys.exit(1)

    print(f"Scanning: {root}")
    scan(root, args.top)


if __name__ == "__main__":
    main()
