# TROUBLESHOOTING GUIDE – Business Matrix Automation

Solutions for the most common Windows, Python, MySQL, API, and Excel issues.

---

## 1. `python` Is Not Recognized

**Symptom:** `'python' is not recognized as an internal or external command`.

**Fix:**
1. Re-run the Python 3.11 installer → **Modify** → check **Add Python to environment variables**, OR add manually to User `PATH`:
   - `C:\Users\gaikw\AppData\Local\Programs\Python\Python311\`
   - `C:\Users\gaikw\AppData\Local\Programs\Python\Python311\Scripts\`
2. Close and reopen PowerShell, then verify `python --version`.

---

## 2. `pip.exe` / `streamlit.exe` Blocked by Windows Application Control

**Symptom:**
```text
Program 'pip.exe' failed to run: An Application Control policy has blocked this file
```

**Fix:**
Always invoke Python modules via `python -m` instead of standalone `.exe` launchers:
```powershell
python -m pip install -r requirements.txt
python -m streamlit run app.py
python -m unittest discover -s tests -v
```

---

## 3. SQLAlchemy `_collections_cy` DLL Blocked by Windows Application Control

**Symptom:**
```text
SQLAlchemy unavailable (DLL load failed while importing _collections_cy: An Application Control policy has blocked this file.); using pure-Python DBAPI backend.
```

**Explanation & Fix:**
- This warning is handled automatically. `database\connection.py` detects the blocked SQLAlchemy Cython `.pyd` and switches seamlessly to its built-in pure-Python `PyMySQL` / `sqlite3` backend.
- All 5 MySQL tables, transactions, and dashboard queries work normally without any action required.
- In a clean `venv`, `requirements.txt` pins `SQLAlchemy>=2.0.30,<2.1.0` to avoid 2.1.x's mandatory Cython `_collections_cy` extension.

---

## 4. `pip` Installation Errors

**Symptom:** SSL errors, timeout, or build tools missing during `python -m pip install -r requirements.txt`.

**Fix:**
1. Upgrade `pip`:
   ```powershell
   python -m pip install --upgrade pip
   ```
2. Install pre-built wheels only:
   ```powershell
   python -m pip install --only-binary=:all: -r requirements.txt
   ```
3. Check internet/proxy access or corporate firewall rules.

---

## 5. MySQL Connection Errors

**Symptom A:** `(1045, "Access denied for user 'root'@'localhost'")`
- **Fix:** Set the correct `MYSQL_PASSWORD` in `.env`, save the file, and run `python app.py --init-db` (or click **Reload .env Configuration** in **9. API Settings**).

**Symptom B:** `(2003, "Can't connect to MySQL server on '127.0.0.1'")`
- **Fix:** Start the `MySQL80` Windows Service via `services.msc` or Admin PowerShell (`Start-Service MySQL80`), and confirm port `3306` is listening.

**Symptom C:** `(1049, "Unknown database 'business_matrix'")`
- **Fix:** Run `python app.py --init-db` or execute `database\schema.sql` in MySQL Workbench.

---

## 6. API Authentication Errors (Gemini & OpenAI)

**Symptom:** `GEMINI_API_KEY is not configured in environment/.env` or `401 Unauthorized` / `API_KEY_INVALID`.

**Fix:**
1. Open `.env` and confirm there are no extra quotes or spaces around the key (`GEMINI_API_KEY=AIza...` or `OPENAI_API_KEY=sk-...`).
2. Confirm `DEFAULT_AI_PROVIDER` matches the key you configured (`gemini` or `openai`).
3. Verify in **9. API Settings** that the masked key shows `...` instead of `Not Configured` (click **Reload .env Configuration** after editing `.env`).
4. For OpenAI, confirm billing/credits are active in your OpenAI account.

---

## 7. Gemini API / OpenAI API Errors & Rate Limits (`429`)

**Symptom:** `429 Resource Exhausted`, `RateLimitError`, or `Timeout`.

**Fix:**
1. `RetryManager` automatically retries transient API errors up to `MAX_RETRIES` (default `3`) with exponential backoff + jitter.
2. Lower `API_RATE_LIMIT_RPM` in `.env` (e.g., from `30` to `15`) and set `BATCH_SIZE=25`.
3. Inspect failed items in **8. Failed Records** and click **Retry Failed Pending Rows** once quota resets.

---

## 8. Excel Permission Errors & File Locked Errors

**Symptom:**
- `WorkbookLockedError: Workbook '...' is currently locked (likely open in Excel).`
- `PermissionError: [Errno 13] Permission denied`
- Lock file `~$Business Ideas.xlsx` visible in folder.

**Fix:**
1. Save your changes and **completely close Microsoft Excel** (including any hidden preview pane in Windows File Explorer).
2. Confirm `~$Business Ideas.xlsx` disappears from `C:\Users\gaikw\Desktop\Excel Automation`.
3. Re-run the batch or retry failed rows from **8. Failed Records**.

---

## 9. Duplicate Records

**Symptom:** Same Category + Subcategory appearing multiple times or re-processing worries.

**Fix:**
- `BatchProcessor` deduplicates by SHA-256 `record_hash` (`Category || Subcategory`) across:
  1. `processing_status` table in MySQL
  2. `logs\checkpoint.json`
  3. Current batch run set
- If you intentionally want to re-research a failed row, use **8. Failed Records** → **Retry Failed Pending Rows** (which passes `skip_already_completed=False` only for failed items with empty cells).

---

## 10. Invalid JSON or Missing Information

**Symptom:** `Invalid JSON returned by AI` or `"Information Not Verified"` in some fields.

**Fix:**
- `parse_and_validate_json()` strips markdown fences and validates all 20 required fields + strict `Yes`/`No` for `ai_implementation` and `robots_used`.
- If an LLM returns malformed JSON, `RetryManager` retries automatically; persistent failures appear in **8. Failed Records** and `logs\business_matrix.log`.
- `"Information Not Verified"` is intentional when reliable real-world data (such as government subsidies for a niche subcategory) cannot be verified—never fabricate government schemes. Enable live web search or add a `TAVILY_API_KEY` / `SERPER_API_KEY` in `.env` to improve recall.

---

## 11. Application Crashes or Interrupted Runs

**Symptom:** PowerShell closed or PC rebooted during a large 200k batch.

**Fix:**
1. Check `logs\business_matrix.log` for the last stack trace.
2. Notice that every completed batch chunk is already saved in Excel (with a pre-update backup in `backup\`), MySQL, and `logs\checkpoint.json`.
3. Simply restart `python -m streamlit run app.py` or `python app.py --run-batch`—completed rows are skipped automatically and processing resumes from remaining pending rows.
