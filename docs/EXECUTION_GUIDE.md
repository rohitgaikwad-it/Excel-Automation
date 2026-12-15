# EXECUTION GUIDE – Daily Operation & Batch Control

This guide explains how to activate your Python environment, start the Streamlit dashboard or CLI modes, monitor Excel, run batches, pause/resume/stop safely, inspect logs, and shut down cleanly.

---

## 1. Activate the Virtual Environment

Open Windows PowerShell in the project root:

```powershell
cd "C:\Users\gaikw\Desktop\Excel Automation\business_matrix_automation"
.\venv\Scripts\Activate.ps1
```
*(If using the system Python 3.11 installation where dependencies are already installed, you may run `python` directly without activating `venv`.)*

---

## 2. Start the Application

### Option A: Interactive Streamlit Dashboard (10 Modules)
```powershell
streamlit run app.py
```
*(Or if Windows Application Control blocks `streamlit.exe`:)*
```powershell
python -m streamlit run app.py
```
Or run the helper script:
```powershell
.\start_dashboard.ps1
```
Open http://localhost:8501 in your browser.

### Option B: Headless Automatic Watchdog Mode (CLI)
```powershell
python app.py --watch --provider gemini --batch-size 25
```
Or run:
```powershell
.\start_watch.ps1
```

### Option C: One-Shot Batch Run (CLI)
```powershell
python app.py --run-batch --provider gemini --batch-size 25 --max-records 50
```
Additional useful flags:
- `--workbook "C:\path\to\file.xlsx"` (override default workbook)
- `--provider openai` (use OpenAI instead of Gemini)
- `--model gpt-4o-mini` (override model name)
- `--no-web-search` (skip live web search grounding)

---

## 3. Start Excel Monitoring (Dashboard UI)

1. Go to **2. Excel Upload** to confirm the active workbook path and click **Sync Pre-Existing Completed Excel Rows to MySQL** (recommended on first run).
2. Go to **3. Excel Monitoring**.
3. Choose **Automatic (Detect + Auto-Run AI Research)** or **Manual (Detect Only)**.
4. Click **Start Monitor**.
5. To test without waiting for file changes, click **Scan Now**.

---

## 4. Run AI Research & Process Batches (Dashboard UI)

1. Go to **4. AI Research**.
2. Select **AI Provider** (`gemini` or `openai`), **Model Name**, **Batch Size** (`10`, `25`, `50`, or `100`), and **Max Pending Rows This Run** (`0` = all pending rows).
3. Check **"I confirm modifying empty cells in the Excel workbook..."** (a backup is created automatically before every batch write).
4. Click **Start Batch Research**.

For **200,000 records**:
- Keep `Batch Size` at `25` or `50` so Excel and MySQL flush checkpoints frequently.
- Each completed chunk saves to `backup/`, updates Excel, and commits to MySQL (`business_ideas`, `research_sources`, `research_logs`, `processing_status`) + `logs\checkpoint.json`.

---

## 5. Pause, Resume, and Stop Processing

- **Pause:** Click **Pause** on **4. AI Research** (or **Pause Monitor** on **3. Excel Monitoring**). The batch worker pauses safely between records.
- **Resume:** Click **Resume** to continue from the exact paused item.
- **Stop:** Click **Stop** (or press `Ctrl + C` in PowerShell for CLI mode). The current atomic write completes before stopping; already-completed rows remain saved in Excel, MySQL, and `logs\checkpoint.json` so a future run resumes cleanly without duplicates.

---

## 6. Check Application Logs & Processing History

- **Rotating File Log:** View `logs\business_matrix.log`:
  ```powershell
  Get-Content "logs\business_matrix.log" -Tail 50 -Wait
  ```
- **Local Checkpoint File:** Inspect `logs\checkpoint.json` for completed SHA-256 `record_hash` entries.
- **Dashboard Audit Trail:** Open **7. Processing History** (shows `SUCCESS` / `FAILED`, provider/model, duration in ms, and error details) and **8. Failed Records**.

---

## 7. Run Automated Tests

```powershell
python -m pytest tests/
```
*(Or using standard-library `unittest`:)*
```powershell
python -m unittest discover -s tests -v
```
Or run:
```powershell
.\run_tests.ps1
```

---

## 8. Stop the Application

- In PowerShell where Streamlit or `--watch` is running, press **`Ctrl + C`** once and wait 1–2 seconds for background threads and Watchdog observers to shut down cleanly.
