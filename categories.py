"""
Category matching engine.
Rules are loaded from categories.json — edit that file (or use the dashboard
editor) to add/change categories and keywords.  The file is hot-reloaded
automatically whenever it changes, so the running tracker picks up edits
without a restart.
"""
import re
import json
from pathlib import Path
from paths import EXE_DIR

# Default path — next to the exe (bundled seed).
# Call configure() early at startup to point at the cloud prefs copy instead.
RULES_PATH = EXE_DIR / "categories.json"

_cache_mtime: float = 0.0
_cache_rules: list  = []
_cache_colors: dict = {}


def configure(rules_path: Path) -> None:
    """
    Override the default rules file location.
    Call once at app startup after the cloud path is known.
    Forces a cache miss so the next categorize() call reloads from the new path.
    """
    global RULES_PATH, _cache_mtime
    RULES_PATH   = Path(rules_path)
    _cache_mtime = 0.0


def _load() -> None:
    """Reload rules from disk if the file has changed."""
    global _cache_mtime, _cache_rules, _cache_colors
    try:
        mtime = RULES_PATH.stat().st_mtime
    except FileNotFoundError:
        return
    if mtime <= _cache_mtime:
        return
    data = json.loads(RULES_PATH.read_text(encoding="utf-8"))
    _cache_rules  = data.get("rules", [])
    _cache_colors = {r["category"]: r.get("color", "#6b7280") for r in _cache_rules}
    _cache_mtime  = mtime


# ── Public API ───────────────────────────────────────────────────────────── #

def categorize(window_title: str, process_name: str | None = None) -> str:
    """
    Return the category for a given window title and optional process name.

    Matching order (first match wins):
      1. process_names  — exact exe filename match (case-insensitive)
      2. keywords       — substring match against window title
      3. patterns       — regex match against window title
    """
    _load()
    if not window_title or not window_title.strip():
        return "Uncategorized"

    proc_lower  = process_name.lower() if process_name else ""
    title_lower = window_title.lower()

    for rule in _cache_rules:
        # ── 1. Process name match (most reliable) ───────────────────────── #
        if proc_lower:
            for pn in rule.get("process_names", []):
                if pn.lower() == proc_lower:
                    return rule["category"]

        # ── 2. Keyword match ─────────────────────────────────────────────── #
        for kw in rule.get("keywords", []):
            if kw.lower() in title_lower:
                return rule["category"]

        # ── 3. Pattern match ─────────────────────────────────────────────── #
        for pat in rule.get("patterns", []):
            if re.search(pat, window_title, re.IGNORECASE):
                return rule["category"]

    return "Uncategorized"


def get_color(category: str) -> str:
    _load()
    return _cache_colors.get(category, "#6b7280")


def get_rules() -> list:
    """Return the raw rule list (for API use)."""
    _load()
    return list(_cache_rules)


def get_colors() -> dict:
    """Return the category→color map (for API use)."""
    _load()
    return dict(_cache_colors)
