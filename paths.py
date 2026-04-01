"""
paths.py — Centralised path resolution for dev and PyInstaller builds.

When frozen (PyInstaller):
  BUNDLE_DIR  → sys._MEIPASS  (temp dir with bundled read-only assets)
  EXE_DIR     → directory containing the .exe  (user-editable files live here)

When running from source:
  Both point to the directory containing this file.
"""
import sys
from pathlib import Path

if getattr(sys, "frozen", False):
    BUNDLE_DIR = Path(sys._MEIPASS)           # bundled assets  (dashboard.html)
    EXE_DIR    = Path(sys.executable).parent  # next to the exe (config, data)
else:
    BUNDLE_DIR = Path(__file__).parent
    EXE_DIR    = Path(__file__).parent
