# SETUP MANUAL – Business Matrix Automation (Windows 10 / 11)

This guide walks step by step through installing and configuring **Business Matrix Automation** on Windows from scratch, separating **Development Setup** from **Production Setup**.

---

## Development vs. Production Setup

| Aspect | Development / Testing Setup | Production Setup (Up to 200,000 Rows) |
|---|---|---|
| Python Environment | Local `venv` inside project folder | Dedicated `venv` on fast SSD with pinned `requirements.txt` |
| Database | Local MySQL 8.x (`127.0.0.1`) or SQLite for unit tests | Dedicated MySQL 8.x server with InnoDB tuning & scheduled backups |
| AI Rate Limits | `BATCH_SIZE=10`–`25`, `API_RATE_LIMIT_RPM=15`–`30` | Paid-tier Gemini/OpenAI quotas, `BATCH_SIZE=50`–`100`, `API_RATE_LIMIT_RPM=60+` |
| Web Search | DuckDuckGo HTML fallback (no key) | Tavily or Serper API key configured in `.env` for reliability |
| Execution Mode | Interactive Streamlit Dashboard (`python -m streamlit run app.py`) | Headless CLI batch/watch (`python app.py --watch`) + Dashboard for monitoring |

---

## Step 1: Install Python 3.11

1. Download **Python 3.11.x (Windows installer 64-bit)** from: https://www.python.org/downloads/windows/
2. Run the installer and **CHECK** the box **"Add python.exe to PATH"** at the bottom before clicking **Install Now**.
3. Open **Windows PowerShell** and verify:
   ```powershell
   python --version
   ```
   **Expected output:**
   ```text
   Python 3.11.9
   ```
   *(If `python` is not recognized, see `TROUBLESHOOTING.md`.)*

---

## Step 2: Configure Python Environment (Virtual Environment)

1. Navigate to the project root folder:
   ```powershell
   cd "C:\Users\gaikw\Desktop\Excel Automation\business_matrix_automation"
   ```
2. Create a virtual environment named `venv`:
   ```powershell
   python -m venv venv
   ```
3. If PowerShell blocks script activation, allow local scripts for your user once:
   ```powershell
   Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
   ```
4. Activate the virtual environment:
   ```powershell
   .\venv\Scripts\Activate.ps1
   ```
   **Expected output:** Your prompt prefix changes to `(venv) PS C:\Users\gaikw\Desktop\Excel Automation\business_matrix_automation>`.

> **Alternative automated step:** You can run `.\setup_project.ps1` in this folder to automate Steps 2, 9, and 10 safely without overwriting existing files.

---

## Step 3: Install Visual Studio Code (VS Code)

1. Download **VS Code for Windows** from: https://code.visualstudio.com/
2. Install with default options and check **"Add to PATH"**.
3. Open the project folder in VS Code:
   ```powershell
   code "C:\Users\gaikw\Desktop\Excel Automation\business_matrix_automation"
   ```
4. Install the official **Python** extension (`ms-python.python`) in VS Code and select the `.\venv\Scripts\python.exe` interpreter (`Ctrl+Shift+P` → `Python: Select Interpreter`).

---

## Step 4: Install MySQL Server 8.x

1. Download **MySQL Installer for Windows** from: https://dev.mysql.com/downloads/installer/
2. Run the installer and choose **Custom** (or **Developer Default**):
   - Select **MySQL Server 8.0.x** (or 8.4 LTS).
   - Select **MySQL Workbench 8.0.x** (if doing Step 5 together).
3. During Server Configuration:
   - Keep **Port: `3306`**.
   - Set a strong **MySQL Root Password** and save it securely.
   - Check **"Configure MySQL Server as a Windows Service"** (e.g., `MySQL80`) and **"Start the MySQL Server at System Startup"**.
4. Verify MySQL is running in PowerShell:
   ```powershell
   python -c "import socket; s=socket.socket(); print('MySQL Port 3306 Open:', s.connect_ex(('127.0.0.1', 3306)) == 0)"
   ```
   **Expected output:**
   ```text
   MySQL Port 3306 Open: True
   ```

---

## Step 5: Install MySQL Workbench

1. If not installed with MySQL Installer in Step 4, download **MySQL Workbench** from: https://dev.mysql.com/downloads/workbench/
2. Open MySQL Workbench and test the **Local instance MySQL80** connection (`127.0.0.1:3306`, user `root`, your root password).

*(Detailed connection & verification steps are in `DATABASE_SETUP.md`.)*

---

## Step 6: Create the `business_matrix` Database

After configuring `.env` (Step 10), initialize the `business_matrix` database and all 5 tables using PowerShell:

```powershell
python app.py --init-db
```
**Expected output (in console/log):**
```text
INFO | business_matrix.database | Initialized database schema successfully.
INFO | business_matrix | Database initialized successfully.
```

*(Alternatively, run `database\schema.sql` inside MySQL Workbench—see `DATABASE_SETUP.md`.)*

---

## Step 7: Configure Google Gemini API

1. Sign in to **Google AI Studio**: https://aistudio.google.com/
2. Click **Get API key** → **Create API key**.
3. Copy the key and store it in `.env` as `GEMINI_API_KEY` (never paste keys into `.py` or `.ps1` files).

*(Full instructions, rate limits, and cost controls are in `API_CONFIGURATION.md`.)*

---

## Step 8: Configure OpenAI API

1. Sign in to the **OpenAI Platform**: https://platform.openai.com/
2. Navigate to **API keys** → **Create new secret key**.
3. Copy the key and store it in `.env` as `OPENAI_API_KEY`.

---

## Step 9: Install Python Libraries

With `(venv)` activated inside `business_matrix_automation`:

```powershell
pip install -r requirements.txt
```
> **Windows Application Control Note:** If your Windows policy blocks `pip.exe` or `streamlit.exe` (`An Application Control policy has blocked this file`), always use `python -m`:
> ```powershell
> python -m pip install -r requirements.txt
> ```

Verify installed packages:
```powershell
python -c "import streamlit, pandas, openpyxl, watchdog, google.genai, openai, pymysql, plotly, pydantic, requests, bs4; print('All dependencies verified!')"
```
**Expected output:**
```text
All dependencies verified!
```

---

## Step 10: Project Configuration (`.env`)

1. If `.env` does not exist yet, copy `.env.example`:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Open `.env` in Notepad or VS Code:
   ```powershell
   notepad .env
   ```
3. Fill in your actual values:
   - `DEFAULT_AI_PROVIDER=gemini` (or `openai`)
   - `GEMINI_API_KEY=<your-gemini-key>`
   - `OPENAI_API_KEY=<your-openai-key>`
   - `MYSQL_HOST=127.0.0.1`
   - `MYSQL_PORT=3306`
   - `MYSQL_USER=root`
   - `MYSQL_PASSWORD=<your-mysql-password>`
   - `MYSQL_DATABASE=business_matrix`
   - `DEFAULT_EXCEL_PATH=C:\Users\gaikw\Desktop\Excel Automation\Business Ideas.xlsx`

---

## Step 11: Excel Input File Configuration

1. Confirm your master workbook exists at `C:\Users\gaikw\Desktop\Excel Automation\Business Ideas.xlsx` (a working sample copy is also at `input\business_ideas.xlsx`).
2. Confirm Row 1 has the exact 23 columns (do not rename `financial assistance`, `Area `, or `location`).
3. When adding new rows manually, fill **only**:
   - `Sr.No`
   - `Category`
   - `Subcategory`
4. **Save and close** the workbook in Microsoft Excel before running automated updates (Excel locks open `.xlsx` files).

---

## Step 12: Execute the Application

### Launch the Streamlit Dashboard (Recommended)
```powershell
streamlit run app.py
```
*(Or if `streamlit.exe` is blocked by Windows App Control:)*
```powershell
python -m streamlit run app.py
```
**Expected output:**
```text
  You can now view your Streamlit app in your browser.

  Local URL: http://localhost:8501
  Network URL: http://192.168.x.x:8501
```

### Run Unit & Integration Tests
```powershell
python -m pytest tests/
```
*(Or without `pytest` installed:)*
```powershell
python -m unittest discover -s tests -v
```
**Expected output:**
```text
Ran 7 tests in 0.4xxs

OK
```
