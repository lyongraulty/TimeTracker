# Time Tracker — Setup Guide

## Quick Start (no Google Sheets)

1. Install Python 3.11+ if you haven't already.

2. Open a terminal in this folder and install dependencies:
   ```
   pip install -r requirements.txt
   ```

3. Edit `config.json`:
   - Set `dropbox_path` to your Dropbox folder (default is already set to yours).
   - Leave `sheets_sync_enabled` as `false` for now.

4. Run the app:
   ```
   python main.py
   ```

5. The clock icon will appear in your system tray.
   - **Double-click** it (or left-click → Open Dashboard) to open the dashboard.
   - **Right-click** for Pause / Resume / Quit.

---

## Multi-Computer Support

Data is automatically organized by computer name:
```
{your cloud folder}\
└── LYON-PC\
│   └── 2026_03_25\
│       └── 2026_03_25.csv
└── MACBOOK-PRO\
    └── 2026_03_25\
        └── 2026_03_25.csv
```

Install and run `main.py` on each computer. All data flows into the same
Dropbox folder. The dashboard reads across all computer subfolders automatically.

---

## Google Sheets Sync

### Step 1 — Create a Google Cloud Project

1. Go to https://console.cloud.google.com
2. Create a new project (name it anything, e.g. "TimeTracker").
3. In the left menu, go to **APIs & Services → Library**.
4. Search for **Google Sheets API** and click **Enable**.
5. Also enable **Google Drive API**.

### Step 2 — Create a Service Account

1. Go to **APIs & Services → Credentials**.
2. Click **Create Credentials → Service Account**.
3. Give it a name (e.g. "time-tracker-sync") and click **Done**.
4. Click the service account you just created.
5. Go to the **Keys** tab → **Add Key → Create new key → JSON**.
6. Download the JSON file and save it as `credentials.json` in this folder.

### Step 3 — Set Up Your Google Sheet

1. Create a new Google Sheet (or use your existing TIME TRACKING sheet).
2. Make sure it has a tab named **Data** with these column headers in row 1:
   ```
   Timestamp | Window Name | Category | Time Spent | Day | Computer
   ```
3. Copy the Sheet ID from the URL:
   `https://docs.google.com/spreadsheets/d/THIS_PART_HERE/edit`
4. Share the Sheet with the service account email address
   (found in your credentials.json as `"client_email"`).
   Give it **Editor** access.

### Step 4 — Update config.json

```json
{
  "sheets_sync_enabled": true,
  "google_sheets_id": "your-sheet-id-here",
  "google_credentials_file": "credentials.json"
}
```

The app will now push new rows to Google Sheets every 15 minutes automatically.
You can also trigger a sync immediately from the dashboard's **Sync to Sheets** button.

---

## Run on Startup (Windows)

1. Press `Win + R`, type `shell:startup`, press Enter.
2. Create a shortcut to `pythonw main.py` in that folder.
   (Use `pythonw` instead of `python` to avoid a console window.)

Or create a `.bat` file:
```bat
@echo off
cd /d "C:\path\to\time-tracker"
start pythonw main.py
```
Place the shortcut to this `.bat` in the startup folder.

---

## Customizing Categories

Edit `categories.py`. The `RULES` list is in priority order — first match wins.
Each rule is a tuple of `(category_name, [keywords], [regex_patterns])`.

Example — adding a new category for Notion:
```python
("Notion", ["notion.so", "— notion"], []),
```
Add it above the general **Web** catch-all at the bottom of the list.
