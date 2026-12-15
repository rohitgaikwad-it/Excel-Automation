# EXCEL AUTOMATION GUIDE – Business Matrix

This guide explains the exact Excel workbook format, how new rows are detected and populated, duplicate protection, failure recovery, and exporting.

---

## 1. Excel Input Format (Exact 23-Column Contract)

Your existing workbook (`C:\Users\gaikw\Desktop\Excel Automation\Business Ideas.xlsx`, `Sheet1`) uses these **exact 23 column headers**, which the system preserves without modification:

1. `Sr.No` *(manual input)*
2. `Category` *(manual input)*
3. `Subcategory` *(manual input)*
4. `Scale of business`
5. `Requirement of business`
6. `Investment required`
7. `Capital investment`
8. `Source of finance`
9. `Bank loan facilities`
10. `Government policies`
11. `Government funds`
12. `financial assistance` *(exact lowercase header preserved)*
13. `Government subsidies`
14. `Documents required`
15. `Area ` *(exact trailing space preserved)*
16. `location` *(exact lowercase header preserved)*
17. `Machinery and equipment`
18. `Raw material requirement`
19. `Employment`
20. `Skills required`
21. `Technology required`
22. `AI implementation` *(strictly `Yes` or `No`)*
23. `Robots used` *(strictly `Yes` or `No`)*

### Second Sheet: `Research Sources`
Automatically created/maintained by `excel\excel_updater.py` with 8 columns:
`Sr.No` | `Category` | `Subcategory` | `Information Field` | `Source Name` | `Source URL` | `Verification Status` | `Research Date`

---

## 2. How to Add New Business Ideas

1. Open `Business Ideas.xlsx` (or your selected workbook in `input/`).
2. Add a new row filling **only** the first 3 columns—for example:
   - `Sr.No`: `3`
   - `Category`: `Defence Manufacturing & Military Supplies`
   - `Subcategory`: `Military Armoured Vehicles Rural & Frugal Solutions`
3. Leave columns 4–23 blank.
4. **Save and close** the Excel workbook (required on Windows because Microsoft Excel holds an exclusive write lock while a file is open).

---

## 3. How New Rows Are Detected

1. **Automatic Watchdog Mode (`ExcelMonitor`):** `watchdog` monitors the folder containing your workbook. When you save changes (ignoring temporary `~$` and `.tmp` files), it waits `WATCHDOG_DEBOUNCE_SECONDS` (default `2.5`s) and triggers `scan_once()`.
2. **Manual Mode / Batch Scan (`ExcelReader`):** Streams rows using `openpyxl` (`read_only=True`) and qualifies any row where:
   - `Sr.No`, `Category`, and `Subcategory` are all non-empty, AND
   - At least one of the remaining 20 research columns is empty.

---

## 4. How AI Researches & Fills the 20 Columns

For each pending row, `BatchProcessor` runs the 11-step workflow:
1. `WebResearcher` searches Indian government, bank, and industry portals (prioritizing `India → Maharashtra → Pune → Nashik → Mumbai → Other suitable Indian locations`).
2. `AIBusinessResearcher` sends the grounded context to Gemini or OpenAI requesting strict 20-key JSON.
3. `parse_and_validate_json()` and `DataValidator` validate the JSON, enforce `Yes`/`No` on `ai_implementation` and `robots_used`, prefix research-based INR figures with `Estimated (Research-Based):`, and preserve `"Information Not Verified"` when data cannot be verified.
4. `SourceVerifier` classifies sources (`Verified` for `.gov.in`/`.nic.in`/official Indian banks, `Partially Verified` for other web sources, `Pending Verification` for financial estimates).
5. `ExcelUpdater` creates a timestamped backup in `backup/`, writes **only empty cells** (`overwrite_existing=False`) using atomic temp-file replacement, appends new entries to `Research Sources`, and saves the workbook.
6. `DatabaseManager` saves the completed record, sources, audit log, and checkpoint in MySQL.

---

## 5. How Duplicate Processing & Overwriting Are Prevented

- **Existing Cell Protection:** `ExcelUpdater.update_rows(..., overwrite_existing=False)` checks every target cell before writing; non-empty cells are skipped so verified data is never overwritten.
- **Row Identity Verification:** Before writing to row `N`, `ExcelUpdater` verifies that `Sr.No`, `Category`, and `Subcategory` at row `N` still match the researched task.
- **SHA-256 Deduplication (`record_hash`):** Computed from normalized `Category || Subcategory` (`compute_business_fingerprint`), stored in MySQL (`business_ideas.record_hash`, `processing_status.record_hash`), local `logs\checkpoint.json`, and `ExcelMonitor`'s in-memory seen set.
- **Important:** `Sr.No` is used only as an Excel row identifier, never as the permanent database primary key.

---

## 6. How to Recover Failed Records

If a row fails (e.g., temporary API outage or Excel file was open/locked):
1. Failures are recorded in MySQL (`processing_status.status = 'FAILED'` and `research_logs.status = 'FAILED'`), while remaining rows in other batches continue.
2. Close Excel if a lock error occurred, or verify your API key/quota.
3. Open the Streamlit dashboard → **8. Failed Records**.
4. Review the `Last Error` column, check the confirmation box, and click **Retry Failed Pending Rows**.

---

## 7. How to Export Completed Excel Files

1. Open the Streamlit dashboard → **10. Excel Export**.
2. Click **Generate Export in output/completed_business_ideas.xlsx** to save a clean copy to `output\completed_business_ideas.xlsx`, or click **Download Active Workbook (.xlsx)** to download directly from your browser.
3. Every pre-update automatic backup remains safely stored inside `backup\`.
