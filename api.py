"""
api.py — Flask API for the time tracker dashboard.

All data endpoints support query params:
  ?computer=all|<name>    filter by computer (default: all)
  ?category=all|<name>    filter by category (default: all)
  ?start=YYYY-MM-DD       filter start date
  ?end=YYYY-MM-DD         filter end date
"""
from flask import Flask, jsonify, request, send_file
from flask_cors import CORS
import csv, json, socket, time, threading
from collections import defaultdict
from datetime import datetime, date, timedelta
from pathlib import Path

# ── Row cache (avoids re-reading all CSVs on every request) ──────────────── #
_ROW_CACHE: dict = {'rows': None, 'ts': 0.0}
CACHE_TTL = 90  # seconds — invalidates after 90s so new captures appear

from paths import BUNDLE_DIR, EXE_DIR

COMPUTER_NAME  = socket.gethostname()
DASHBOARD_PATH = BUNDLE_DIR / "dashboard.html"   # bundled read-only asset
PREFS_PATH     = EXE_DIR    / "prefs.json"        # user-editable, lives next to exe

# Subfolder names inside the cloud root that are not computer names
_RESERVED_DIRS = {"prefs"}

# Categories that count toward the "focus score"
FOCUS_CATEGORIES = {
    "Development", "Coding", "Design", "Writing", "Video Editing",
    "3D / Animation", "Motion Graphics", "Music Production",
    "After Effects", "Illustration", "Photography Editing",
    "AI Text", "AI Image", "Research", "Rive", "Figma", "Blender",
}


# ── Low-level helpers ─────────────────────────────────────────────────────── #

def _read_csv(path: Path) -> list[dict]:
    try:
        with open(path, newline="", encoding="utf-8", errors="ignore") as f:
            return list(csv.DictReader(f))
    except Exception:
        return []


def _secs(val) -> int:
    try:
        return max(0, int(float(val)))
    except Exception:
        return 0


def _parse_date(s) -> date | None:
    if not s:
        return None
    try:
        return date.fromisoformat(str(s)[:10])
    except Exception:
        return None


def _row_date(r: dict) -> str:
    """Return the YYYY-MM-DD string for a row, from Day or Timestamp."""
    return (r.get("Day") or r.get("Timestamp", ""))[:10]


def _filter_rows(rows, computer="all", category="all",
                 start: date | None = None, end: date | None = None):
    out = []
    for r in rows:
        if computer != "all" and r.get("Computer", "").strip() != computer:
            continue
        if category != "all" and r.get("Category", "").strip() != category:
            continue
        if start or end:
            d = _parse_date(_row_date(r))
            if d is None:
                continue
            if start and d < start:
                continue
            if end and d > end:
                continue
        out.append(r)
    return out


def _aggregate(rows):
    """Aggregate rows into four defaultdicts:
       by_cat  {cat: secs}
       by_hour {HH: {cat: secs}}
       by_day  {YYYY-MM-DD: {cat: secs}}
       by_comp {computer: {cat: secs}}
    """
    by_cat  = defaultdict(int)
    by_hour = defaultdict(lambda: defaultdict(int))
    by_day  = defaultdict(lambda: defaultdict(int))
    by_comp = defaultdict(lambda: defaultdict(int))

    for r in rows:
        secs = _secs(r.get("Time Spent", 0))
        if secs == 0:
            continue
        cat  = r.get("Category", "Other").strip() or "Other"
        comp = r.get("Computer", "Unknown").strip() or "Unknown"
        day  = _row_date(r)
        try:
            hour = datetime.strptime(r.get("Timestamp", ""), "%Y-%m-%d %H:%M:%S").strftime("%H")
        except Exception:
            hour = "00"

        by_cat[cat]        += secs
        by_hour[hour][cat] += secs
        by_day[day][cat]   += secs
        by_comp[comp][cat] += secs

    return by_cat, by_hour, by_day, by_comp


def _comp_summary(by_comp):
    return {
        c: {
            "total_seconds": sum(cats.values()),
            "total_hours":   round(sum(cats.values()) / 3600, 1),
            "top_category":  max(cats, key=cats.get) if cats else "—",
            "by_category":   dict(cats),
        }
        for c, cats in by_comp.items()
    }


# ── Summary row cache ─────────────────────────────────────────────────────── #
# Primary data source for all dashboard endpoints.
# Summary files are hourly category totals (~dozens of rows/day vs thousands
# in raw), so every view loads near-instantly even on first cold start.

_SUMMARY_CACHE: dict = {'rows': None, 'ts': 0.0}
SUMMARY_CACHE_TTL = 60   # seconds — matches the summary flush interval


def _summary_to_row(r: dict, computer: str) -> dict:
    """Convert one summary CSV row to the standard internal row format.

    Summary columns:  Date, Hour, Category, TotalSeconds, TotalMinutes
    Internal format:  Timestamp, Window Name, Category, Time Spent, Day, Computer

    The Timestamp carries the hour so _aggregate() can derive peak_hour
    and hourly distributions without touching raw files.
    """
    date_val = r.get("Date", "")
    hour     = str(r.get("Hour", "0")).zfill(2)
    return {
        "Timestamp":   f"{date_val} {hour}:00:00",
        "Window Name": "",
        "Category":    r.get("Category", ""),
        "Time Spent":  r.get("TotalSeconds", "0"),
        "Day":         date_val,
        "Computer":    computer,
    }


def _get_summary_rows(csv_storage) -> list[dict]:
    """Return all rows derived from summary CSVs, cached for SUMMARY_CACHE_TTL s.

    For today specifically, reads the summary file (flushed every 60s) rather
    than the raw file — consistent with the all-summaries-only design.
    Falls back to raw only if no summary file exists for a given day.
    """
    now = time.time()
    if _SUMMARY_CACHE['rows'] is not None and (now - _SUMMARY_CACHE['ts']) < SUMMARY_CACHE_TTL:
        return _SUMMARY_CACHE['rows']

    rows: list[dict] = []

    try:
        for computer_dir in csv_storage.root.iterdir():
            if not computer_dir.is_dir() or computer_dir.name.startswith(".") or computer_dir.name in _RESERVED_DIRS:
                continue
            computer = computer_dir.name
            for date_dir in computer_dir.iterdir():
                if not date_dir.is_dir():
                    continue

                summary = date_dir / f"{date_dir.name}_summary.csv"
                if summary.exists():
                    for r in _read_csv(summary):
                        rows.append(_summary_to_row(r, computer))
                else:
                    # No summary yet — fall back to raw (handles today before first flush)
                    raw = date_dir / f"{date_dir.name}.csv"
                    if raw.exists():
                        rows.extend(_read_csv(raw))
    except Exception as e:
        print(f"[SummaryRows] Error: {e}")

    _SUMMARY_CACHE['rows'] = rows
    _SUMMARY_CACHE['ts'] = now
    return rows


# ── Legacy raw cache (kept for manual re-categorisation / debugging) ──────── #
# Not used by any dashboard endpoint in normal operation.

def _get_all_rows(csv_storage) -> list[dict]:
    """Raw rows — not used by the dashboard; kept for tooling/debugging."""
    now = time.time()
    if _ROW_CACHE['rows'] is not None and (now - _ROW_CACHE['ts']) < CACHE_TTL:
        return _ROW_CACHE['rows']
    rows: list[dict] = []
    for p in csv_storage.list_csv_files():
        rows.extend(_read_csv(p))
    _ROW_CACHE['rows'] = rows
    _ROW_CACHE['ts'] = now
    return rows


# ── Reclassify-on-save state ──────────────────────────────────────────────── #
_RECLASSIFY: dict = {"running": False, "last_run": None, "result": None}


def _run_reclassification(dropbox_root: str, smooth_gap_secs: int = 120) -> None:
    """Background thread: force-regenerate all summary CSVs with current rules."""
    from generate_summaries import generate_summary as _gen_summary
    _RECLASSIFY["running"] = True
    _RECLASSIFY["result"] = None
    counts: dict[str, int] = {"written": 0, "skipped": 0, "empty": 0}
    try:
        root = Path(dropbox_root)
        for computer_dir in root.iterdir():
            if not computer_dir.is_dir() or computer_dir.name.startswith(".") or computer_dir.name in _RESERVED_DIRS:
                continue
            for date_dir in computer_dir.iterdir():
                if not date_dir.is_dir():
                    continue
                for raw in date_dir.glob("*.csv"):
                    if "_summary" not in raw.name:
                        res = _gen_summary(raw, force=True,
                                           smooth_gap_secs=smooth_gap_secs)
                        counts[res] = counts.get(res, 0) + 1
        # Bust the summary cache so the next API call re-reads
        _SUMMARY_CACHE["rows"] = None
        _SUMMARY_CACHE["ts"]   = 0.0
        _RECLASSIFY["result"] = f"ok:{counts['written']} files updated"
    except Exception as exc:
        _RECLASSIFY["result"] = f"error:{exc}"
    finally:
        _RECLASSIFY["running"]  = False
        _RECLASSIFY["last_run"] = time.time()


# ── Dropbox prefs path helper ─────────────────────────────────────────────── #

def _dropbox_prefs_path(config: dict) -> Path | None:
    """Returns {dropbox_path}/prefs/prefs.json or None if not configured."""
    dp = config.get("dropbox_path", "")
    if not dp:
        return None
    return Path(dp) / "prefs" / "prefs.json"


def _dropbox_categories_path(config: dict) -> Path | None:
    """Returns {dropbox_path}/prefs/categories.json or None if not configured."""
    dp = config.get("dropbox_path", "")
    if not dp:
        return None
    return Path(dp) / "prefs" / "categories.json"


# ── App factory ───────────────────────────────────────────────────────────── #

def _sheets_sync_loop(config: dict, dropbox_root: str) -> None:
    """Periodic background thread: syncs to Google Sheets every N minutes."""
    interval = config.get("sheets_sync_interval_minutes", 15) * 60
    # Wait one interval before first auto-sync so startup is fast
    time.sleep(interval)
    while True:
        if config.get("sheets_sync_enabled"):
            try:
                from sheets_sync import sync_to_sheets
                result = sync_to_sheets(config, Path(dropbox_root))
                print(f"[SheetsSync] {result}")
            except Exception as exc:
                print(f"[SheetsSync] Error: {exc}")
        time.sleep(interval)


def create_app(config, tracker, csv_storage):
    app = Flask(__name__)
    CORS(app)

    # ── Wire up categories.json cloud path ────────────────────────────────── #
    # On first run: if the cloud prefs folder doesn't have categories.json yet,
    # seed it from the bundled copy next to the exe.
    # On all runs: point the categories module at the cloud copy so hot-reload
    # and saves operate there, keeping all machines in sync.
    import categories as _cat_module
    _dbx_cat_path = _dropbox_categories_path(config)
    _local_cat    = EXE_DIR / "categories.json"
    if _dbx_cat_path:
        try:
            _dbx_cat_path.parent.mkdir(parents=True, exist_ok=True)
            if not _dbx_cat_path.exists() and _local_cat.exists():
                _dbx_cat_path.write_text(_local_cat.read_text(encoding="utf-8"), encoding="utf-8")
                print(f"[Categories] Seeded cloud copy: {_dbx_cat_path}")
        except Exception as _e:
            print(f"[Categories] Could not seed cloud copy: {_e}")
        # Point the module at the cloud file (falls back to local on error)
        if _dbx_cat_path.exists():
            _cat_module.configure(_dbx_cat_path)
            print(f"[Categories] Using cloud path: {_dbx_cat_path}")

    # Start background sheets sync thread if enabled
    dropbox_root = config.get("dropbox_path", "")
    if config.get("sheets_sync_enabled") and dropbox_root:
        threading.Thread(
            target=_sheets_sync_loop,
            args=(config, dropbox_root),
            daemon=True,
            name="SheetsSync",
        ).start()

    # ── / ────────────────────────────────────────────────────────────────── #
    @app.route("/")
    def index():
        return send_file(DASHBOARD_PATH)

    # ── /api/status ───────────────────────────────────────────────────────── #
    @app.route("/api/status")
    def api_status():
        return jsonify({
            "running":  not getattr(tracker, "_paused", False),
            "paused":   getattr(tracker, "_paused", False),
            "computer": COMPUTER_NAME,
        })

    # ── /api/computers ────────────────────────────────────────────────────── #
    @app.route("/api/computers")
    def api_computers():
        # Read subfolder names — fast, no CSV parsing needed
        names = {COMPUTER_NAME}
        try:
            for d in csv_storage.root.iterdir():
                if d.is_dir() and not d.name.startswith(".") and d.name not in _RESERVED_DIRS:
                    names.add(d.name)
        except Exception:
            pass
        return jsonify(sorted(names))

    # ── /api/debug ────────────────────────────────────────────────────────── #
    @app.route("/api/debug")
    def api_debug():
        """Diagnostic: shows exactly what summary/raw files are found and their date ranges."""
        found = []
        missing_summary = []
        root = csv_storage.root
        try:
            for computer_dir in sorted(root.iterdir()):
                if not computer_dir.is_dir() or computer_dir.name.startswith(".") or computer_dir.name in _RESERVED_DIRS:
                    continue
                for date_dir in sorted(computer_dir.iterdir()):
                    if not date_dir.is_dir():
                        continue
                    summary = date_dir / f"{date_dir.name}_summary.csv"
                    raw     = date_dir / f"{date_dir.name}.csv"
                    if summary.exists():
                        rows = list(csv.DictReader(open(summary, encoding="utf-8", errors="ignore")))
                        found.append({
                            "computer": computer_dir.name,
                            "date_dir": date_dir.name,
                            "summary_rows": len(rows),
                            "source": "summary",
                        })
                    elif raw.exists():
                        missing_summary.append({
                            "computer": computer_dir.name,
                            "date_dir": date_dir.name,
                            "source": "raw_fallback",
                        })
        except Exception as e:
            return jsonify({"error": str(e)})

        dates = [f["date_dir"] for f in found]
        return jsonify({
            "summary_files_found": len(found),
            "raw_fallback_files":  len(missing_summary),
            "date_range": {
                "earliest": min(dates) if dates else None,
                "latest":   max(dates) if dates else None,
            },
            "computers": sorted({f["computer"] for f in found}),
            "sample_files": found[:5],
            "missing_summary_sample": missing_summary[:5],
        })

    # ── /api/config ───────────────────────────────────────────────────────── #
    CONFIG_FILE_PATH = EXE_DIR / "config.json"

    @app.route("/api/config")
    def api_get_config():
        dp    = config.get("dropbox_path", "")
        valid = bool(dp) and Path(dp).exists()
        return jsonify({"dropbox_path": dp, "valid": valid})

    @app.route("/api/config", methods=["POST"])
    def api_save_config():
        data     = request.get_json(force=True) or {}
        new_path = data.get("dropbox_path", "").strip()
        if not new_path:
            return jsonify({"error": "dropbox_path is required"}), 400
        # Update the live config dict so all in-process code sees it immediately
        config["dropbox_path"] = new_path
        # Persist to config.json
        try:
            try:
                full = json.loads(CONFIG_FILE_PATH.read_text(encoding="utf-8"))
            except Exception:
                full = dict(config)
            full["dropbox_path"] = new_path
            CONFIG_FILE_PATH.write_text(json.dumps(full, indent=2), encoding="utf-8")
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500
        # Bust summary cache so dashboard reads from the new path immediately
        _SUMMARY_CACHE["rows"] = None
        _SUMMARY_CACHE["ts"]   = 0.0
        # Re-wire categories module to the new cloud path
        import categories as _cat
        _new_dbx_cat = _dropbox_categories_path(config)
        if _new_dbx_cat:
            try:
                _new_dbx_cat.parent.mkdir(parents=True, exist_ok=True)
                _local_cat = EXE_DIR / "categories.json"
                if not _new_dbx_cat.exists() and _local_cat.exists():
                    _new_dbx_cat.write_text(_local_cat.read_text(encoding="utf-8"), encoding="utf-8")
                if _new_dbx_cat.exists():
                    _cat.configure(_new_dbx_cat)
            except Exception:
                pass
        valid = Path(new_path).exists()
        return jsonify({"ok": True, "dropbox_path": new_path, "valid": valid})

    # ── /api/sync/sheets ──────────────────────────────────────────────────── #
    @app.route("/api/sync/sheets", methods=["POST"])
    def api_sync_sheets():
        try:
            from sheets_sync import sync_to_sheets
            result = sync_to_sheets(config, Path(config.get("dropbox_path", "")))
            return jsonify({"result": result})
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500

    # ── /api/categories ───────────────────────────────────────────────────── #
    @app.route("/api/categories")
    def api_categories():
        from categories import get_rules, get_colors
        skip = {"SAVE YOUR FILES!", "Uncategorized"}
        rules = get_rules()
        cats = sorted(r["category"] for r in rules if r["category"] not in skip)
        return jsonify({"categories": cats, "colors": get_colors()})

    def _get_categories_path() -> Path:
        """Return cloud categories.json if configured, else local exe-dir copy."""
        cp = _dropbox_categories_path(config)
        if cp and cp.exists():
            return cp
        return EXE_DIR / "categories.json"

    @app.route("/api/categories/rules")
    def api_get_category_rules():
        try:
            return jsonify(json.loads(_get_categories_path().read_text(encoding="utf-8")))
        except Exception as e:
            return jsonify({"error": str(e), "rules": []}), 500

    @app.route("/api/categories/rules", methods=["POST"])
    def api_save_category_rules():
        try:
            data = request.get_json(force=True) or {}
            text = json.dumps(data, indent=2)
            # Write to cloud copy (primary)
            dbx_cat = _dropbox_categories_path(config)
            if dbx_cat:
                try:
                    dbx_cat.parent.mkdir(parents=True, exist_ok=True)
                    dbx_cat.write_text(text, encoding="utf-8")
                except Exception as _e:
                    print(f"[Categories] Cloud write failed: {_e}")
            # Always write local copy so there's always a fallback on disk
            (EXE_DIR / "categories.json").write_text(text, encoding="utf-8")
            # Force hot-reload on next categorize() call
            import categories as _cat
            _cat._cache_mtime = 0.0
            # Kick off background reclassification of historical summaries
            dropbox_root    = config.get("dropbox_path", "")
            smooth_gap_secs = config.get("smoothing_gap_seconds", 120)
            if dropbox_root and not _RECLASSIFY["running"]:
                threading.Thread(
                    target=_run_reclassification,
                    args=(dropbox_root, smooth_gap_secs),
                    daemon=True,
                    name="Reclassify",
                ).start()
            return jsonify({"ok": True, "reclassifying": bool(dropbox_root)})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @app.route("/api/reclassify/status")
    def api_reclassify_status():
        return jsonify(_RECLASSIFY)

    # ── /api/prefs ────────────────────────────────────────────────────────── #
    @app.route("/api/prefs")
    def api_get_prefs():
        dbx_path = _dropbox_prefs_path(config)
        try:
            # If Dropbox prefs is newer than local, pull it in
            if dbx_path and dbx_path.exists():
                if not PREFS_PATH.exists() or dbx_path.stat().st_mtime > PREFS_PATH.stat().st_mtime:
                    PREFS_PATH.write_text(dbx_path.read_text(encoding="utf-8"), encoding="utf-8")
        except Exception:
            pass
        try:
            if PREFS_PATH.exists():
                return jsonify(json.loads(PREFS_PATH.read_text(encoding="utf-8")))
        except Exception:
            pass
        return jsonify({"colors": {}, "focus_categories": []})

    @app.route("/api/prefs", methods=["POST"])
    def api_save_prefs():
        try:
            data = request.get_json(force=True) or {}
            text = json.dumps(data, indent=2)
            PREFS_PATH.write_text(text, encoding="utf-8")
            # Mirror to Dropbox prefs folder so other machines pick it up
            dbx_path = _dropbox_prefs_path(config)
            if dbx_path:
                try:
                    dbx_path.parent.mkdir(parents=True, exist_ok=True)
                    dbx_path.write_text(text, encoding="utf-8")
                except Exception:
                    pass
            return jsonify({"ok": True})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # ── /api/today ────────────────────────────────────────────────────────── #
    @app.route("/api/today")
    def api_today():
        computer   = request.args.get("computer", "all")
        # Optional ?date=YYYY-MM-DD to fetch any day (used by Snapshot prev/next)
        target     = _parse_date(request.args.get("date")) or date.today()
        all_rows   = _get_summary_rows(csv_storage)
        rows       = _filter_rows(all_rows, computer=computer, start=target, end=target)
        by_cat, by_hour, _, by_comp = _aggregate(rows)

        return jsonify({
            "date":          target.isoformat(),
            "total_seconds": sum(by_cat.values()),
            "by_category":   dict(by_cat),
            "by_hour":       {h: dict(c) for h, c in sorted(by_hour.items())},
            "by_computer":   _comp_summary(by_comp),
        })

    # ── /api/toggle ───────────────────────────────────────────────────────── #
    @app.route("/api/toggle", methods=["POST"])
    def api_toggle():
        if getattr(tracker, "_paused", False):
            tracker.resume()
        else:
            tracker.pause()
        return jsonify({"paused": getattr(tracker, "_paused", False)})

    # ── /api/week ─────────────────────────────────────────────────────────── #
    @app.route("/api/week")
    def api_week():
        computer = request.args.get("computer", "all")
        start_p  = _parse_date(request.args.get("start"))
        end_p    = _parse_date(request.args.get("end"))

        if start_p is None:
            today   = date.today()
            start_p = today - timedelta(days=today.weekday())
        if end_p is None:
            end_p = start_p + timedelta(days=6)

        all_rows = _get_summary_rows(csv_storage)

        rows = _filter_rows(all_rows, computer=computer, start=start_p, end=end_p)
        by_cat, _, by_day, by_comp = _aggregate(rows)

        days_out = []
        d = start_p
        while d <= end_p:
            ds = d.isoformat()
            day_cats = dict(by_day.get(ds, {}))
            days_out.append({
                "date":          ds,
                "day_name":      d.strftime("%A"),
                "day_short":     d.strftime("%a"),
                "month_day":     f"{d.strftime('%b')} {d.day}",
                "by_category":   day_cats,
                "total_seconds": sum(day_cats.values()),
            })
            d += timedelta(days=1)

        return jsonify({
            "start":             start_p.isoformat(),
            "end":               end_p.isoformat(),
            "days":              days_out,
            "total_by_category": dict(by_cat),
            "by_computer":       _comp_summary(by_comp),
        })

    # ── /api/history ──────────────────────────────────────────────────────── #
    @app.route("/api/history")
    def api_history():
        computer = request.args.get("computer", "all")
        category = request.args.get("category", "all")
        start_p  = _parse_date(request.args.get("start"))
        end_p    = _parse_date(request.args.get("end"))

        # Use summary rows — near-instant even on first load
        all_rows = _get_summary_rows(csv_storage)

        # Compute global date range before filtering
        all_dates = [_row_date(r) for r in all_rows if _row_date(r)]
        date_min  = min(all_dates) if all_dates else ""
        date_max  = max(all_dates) if all_dates else ""

        rows = _filter_rows(all_rows, computer=computer, category=category,
                            start=start_p, end=end_p)
        _, _, by_day, _ = _aggregate(rows)

        days_out = sorted([
            {"date": ds, "total_seconds": sum(cats.values()), "by_category": dict(cats)}
            for ds, cats in by_day.items()
        ], key=lambda x: x["date"])

        return jsonify({
            "days":       days_out,
            "date_range": {"min": date_min, "max": date_max},
        })

    # ── /api/trends ───────────────────────────────────────────────────────── #
    @app.route("/api/trends")
    def api_trends():
        computer = request.args.get("computer", "all")
        n_weeks  = int(request.args.get("weeks", 12))
        start_p  = _parse_date(request.args.get("start"))
        end_p    = _parse_date(request.args.get("end"))

        today   = date.today()
        if start_p is None:
            monday  = today - timedelta(days=today.weekday())
            start_p = monday - timedelta(weeks=n_weeks - 1)
        if end_p is None:
            end_p = today

        # Use summary rows — near-instant even on first load
        all_rows = _get_summary_rows(csv_storage)

        rows = _filter_rows(all_rows, computer=computer, start=start_p, end=end_p)
        _, _, by_day, _ = _aggregate(rows)

        by_week     = defaultdict(lambda: defaultdict(int))
        week_starts: dict[str, date] = {}

        for ds, cats in by_day.items():
            try:
                d          = date.fromisoformat(ds)
                ws         = d - timedelta(days=d.weekday())
                wk         = ws.isoformat()
                week_starts[wk] = ws
                for cat, secs in cats.items():
                    by_week[wk][cat] += secs
            except Exception:
                continue

        weeks_out = []
        for wk in sorted(by_week):
            ws = week_starts[wk]
            weeks_out.append({
                "start":         wk,
                "label":         f"{ws.strftime('%b')} {ws.day}",
                "by_category":   dict(by_week[wk]),
                "total_seconds": sum(by_week[wk].values()),
            })

        all_cats = sorted({cat for w in weeks_out for cat in w["by_category"]})
        return jsonify({"weeks": weeks_out, "categories": all_cats})

    # ── /api/insights ─────────────────────────────────────────────────────── #
    @app.route("/api/insights")
    def api_insights():
        computer = request.args.get("computer", "all")
        start    = _parse_date(request.args.get("start"))
        end      = _parse_date(request.args.get("end"))

        all_rows = _get_summary_rows(csv_storage)

        rows    = _filter_rows(all_rows, computer=computer, start=start, end=end)
        _, _, by_day, by_comp = _aggregate(rows)

        active = sorted(ds for ds, cats in by_day.items() if sum(cats.values()) > 300)

        # Streaks
        longest = run = 0
        prev = None
        for ds in active:
            d   = date.fromisoformat(ds)
            run = (run + 1) if (prev and (d - prev).days == 1) else 1
            longest = max(longest, run)
            prev = d

        current = 0
        check   = date.today()
        for ds in reversed(active):
            d = date.fromisoformat(ds)
            if d > check:
                continue
            if (check - d).days <= 1:
                current += 1
                check = d - timedelta(days=1)
            else:
                break

        # Peak hour
        hour_secs: dict[int, int] = defaultdict(int)
        for r in rows:
            try:
                h = datetime.strptime(r["Timestamp"], "%Y-%m-%d %H:%M:%S").hour
                hour_secs[h] += _secs(r.get("Time Spent", 0))
            except Exception:
                pass
        peak_hour = max(hour_secs, key=hour_secs.get) if hour_secs else 9

        # Focus score
        total_s = sum(hour_secs.values())
        focus_s = sum(_secs(r.get("Time Spent", 0)) for r in rows
                      if r.get("Category", "").strip() in FOCUS_CATEGORIES)
        focus   = round(focus_s / total_s, 2) if total_s else 0

        # Category totals
        cat_tot: dict[str, int] = defaultdict(int)
        for r in rows:
            cat_tot[r.get("Category", "Other")] += _secs(r.get("Time Spent", 0))
        top_cat = max(cat_tot, key=cat_tot.get) if cat_tot else "—"

        # Day-of-week
        dow_lists: dict[str, list] = defaultdict(list)
        for ds, cats in by_day.items():
            try:
                dow_lists[date.fromisoformat(ds).strftime("%A")].append(sum(cats.values()))
            except Exception:
                pass
        dow_avg  = {d: round(sum(v) / len(v) / 3600, 2) for d, v in dow_lists.items() if v}
        best_dow = max(dow_avg, key=dow_avg.get) if dow_avg else "—"

        avg_secs = (sum(sum(c.values()) for c in by_day.values()) / max(len(by_day), 1))

        return jsonify({
            "current_streak":      current,
            "longest_streak":      longest,
            "total_days":          len(active),
            "peak_hour":           peak_hour,
            "focus_score":         focus,
            "top_category":        top_cat,
            "avg_daily_hours":     round(avg_secs / 3600, 1),
            "most_productive_day": best_dow,
            "by_computer":         _comp_summary(by_comp),
            "dow_averages":        dow_avg,
            "top_categories":      dict(sorted(cat_tot.items(), key=lambda x: -x[1])[:10]),
            "hour_distribution":   {str(h): s for h, s in sorted(hour_secs.items())},
        })

    return app
