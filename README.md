# Business Matrix — AI Business Research & Excel Automation

A full-stack platform for automating Indian and international business-idea research into Excel workbooks, persisting structured records in MySQL 8.x, and serving a role-based web portal and Streamlit analytics dashboard.

## Repository Structure

```text
Excel Automation/
├── business_matrix_automation/     # Python backend, automation workers, API & dashboard
│   ├── api/                        # Starlette REST API, auth, RBAC, and SSE live sync
│   ├── automation/                 # Batch, direct, discovery, retry, and task managers
│   ├── config/                     # Settings, column contracts, and international config
│   ├── dashboard/                  # Streamlit dashboards (India & Outside India)
│   ├── database/                   # MySQL/SQLAlchemy models, pool, schemas & migrations
│   │   ├── migrations/             # Incremental SQL schema migrations
│   │   └── scripts/                # Admin/maintenance SQL helper scripts
│   ├── excel/                      # Excel readers, monitors, updaters, and uploaders
│   ├── input/                      # Small sample Excel templates for local testing
│   ├── research/                   # AI research (Gemini/OpenAI) & web source verification
│   ├── taxonomy/                   # Sector, category, and subcategory normalization
│   ├── tests/                      # Unit and integration test suite
│   ├── validation/                 # Data & JSON schema validators
│   ├── .env.example                # Environment variable template (copy to .env)
│   ├── app.py                      # Main CLI / Streamlit / API entrypoint
│   ├── database.sql                # Unified MySQL 8.x bootstrap script
│   ├── requirements.txt            # Python dependencies
│   └── *.ps1                       # Windows PowerShell setup & run scripts
├── web Page/                       # Static frontend portal (HTML, JS, background assets)
├── docs/                           # Setup, database, API, Excel, and troubleshooting guides
└── README.md
```

## Quick Start

1. **Create your environment file**
   Copy `business_matrix_automation/.env.example` to `business_matrix_automation/.env` and fill in your API keys, MySQL credentials, and auth settings.

2. **Install Python dependencies** (Python 3.11+ recommended)
   ```powershell
   cd business_matrix_automation
   .\setup_project.ps1
   ```
   Or manually:
   ```powershell
   cd business_matrix_automation
   python -m pip install -r requirements.txt
   ```

3. **Initialize MySQL 8.x**
   ```powershell
   cd business_matrix_automation
   .\init_db.ps1
   ```

4. **Run the application**
   - **Web Portal & API (`127.0.0.1:8000`)**: `.\start_api.ps1`
   - **Streamlit Dashboard**: `.\start_dashboard.ps1`
   - **Excel Folder Watcher**: `.\start_watch.ps1`

5. **Run tests**
   ```powershell
   cd business_matrix_automation
   .\run_tests.ps1
   ```

## Documentation

- [Setup Manual](docs/SETUP_MANUAL.md)
- [Database Setup](docs/DATABASE_SETUP.md)
- [API Configuration](docs/API_CONFIGURATION.md)
- [Excel Automation Guide](docs/EXCEL_AUTOMATION_GUIDE.md)
- [Execution Guide](docs/EXECUTION_GUIDE.md)
- [Troubleshooting](docs/TROUBLESHOOTING.md)

## Notes on Large Excel Files

Large production workbooks (`Business Ideas.xlsx`, `OutOff_India_Business_Ideas.xlsx`) and generated `output/*.xlsx` files are excluded via `.gitignore` so the repository remains lightweight for GitHub. Small sample templates remain in `business_matrix_automation/input/`.
