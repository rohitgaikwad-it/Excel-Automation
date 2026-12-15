# DATABASE SETUP GUIDE – MySQL (`business_matrix`)

This guide covers installing MySQL 8.x, connecting with MySQL Workbench, creating the `business_matrix` database and its 5 tables, configuring Python connectivity, and verifying database operations.

---

## 1. MySQL Server 8.x Installation

1. Download **MySQL Installer for Windows** from https://dev.mysql.com/downloads/installer/.
2. Install **MySQL Server 8.0.x** (or 8.4) and **MySQL Workbench 8.0.x**.
3. Use TCP/IP Port **`3306`**, enable **InnoDB** (default), and run as a Windows Service (`MySQL80`).
4. On this system, `mysql.exe` is typically located at:
   `C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe`

---

## 2. Connecting via MySQL Workbench

1. Launch **MySQL Workbench**.
2. Click the **`+`** icon next to **MySQL Connections** (or open **Local instance MySQL80**).
3. Enter:
   - **Connection Name:** `Business Matrix Local`
   - **Hostname:** `127.0.0.1`
   - **Port:** `3306`
   - **Username:** `root`
4. Click **Test Connection**, enter your MySQL root password, and verify **"Successfully made the MySQL connection"**.

---

## 3. Database Creation (`business_matrix`)

You have **three equivalent ways** to create the database and all 5 tables:

### Option A: Automated Python CLI (Recommended)
Ensure `MYSQL_PASSWORD` is set in `.env`, then run:
```powershell
cd "C:\Users\gaikw\Desktop\Excel Automation\business_matrix_automation"
python app.py --init-db
```

### Option B: MySQL Workbench SQL Script
1. Open `database\schema.sql` in MySQL Workbench (`File` → `Open SQL Script`).
2. Click the **Execute (Lightning Bolt)** button.

### Option C: PowerShell + `mysql.exe`
```powershell
& "C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe" -u root -p -e "SOURCE C:/Users/gaikw/Desktop/Excel Automation/business_matrix_automation/database/schema.sql;"
```

---

## 4. Database Schema & Tables

The schema (`database\schema.sql`) creates the **`business_matrix`** database (`utf8mb4` / `utf8mb4_unicode_ci`) with 5 tables:

| # | Table Name | Purpose | Key Design Notes |
|---|---|---|---|
| 1 | `business_ideas` | Master table of researched business ideas (20 researched fields + metadata) | Uses surrogate `id BIGINT AUTO_INCREMENT PRIMARY KEY` (NOT `Sr.No`), `excel_sr_no` for Excel mapping, and `UNIQUE KEY (record_hash)` (SHA-256 of `Category \|\| Subcategory`) for duplicate prevention. |
| 2 | `research_sources` | Stores source URLs, names, dates & verification statuses per business idea | Linked via `FOREIGN KEY (business_idea_id) REFERENCES business_ideas(id) ON DELETE CASCADE`. |
| 3 | `research_logs` | Audit trail of every AI research attempt, duration (`duration_ms`), status & errors | Linked via `FOREIGN KEY (business_idea_id) REFERENCES business_ideas(id) ON DELETE SET NULL`. |
| 4 | `processing_status` | Tracks `PENDING`, `IN_PROGRESS`, `COMPLETED`, `FAILED`, `PAUSED`, retry counts & checkpoints | Uses `UNIQUE KEY (record_hash)` for resumable 200,000-row batch execution. |
| 5 | `api_settings` | Stores non-secret runtime preferences (`default_ai_provider`, `batch_size`, `api_rate_limit_rpm`) | **Never stores raw API keys.** |

Verify tables in MySQL Workbench:
```sql
USE business_matrix;
SHOW TABLES;
```
**Expected output:**
```text
api_settings
business_ideas
processing_status
research_logs
research_sources
```

---

## 5. Database Credentials & Production Hardening

For **Development**, `root` with a local password in `.env` is convenient:
```dotenv
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=root
MYSQL_PASSWORD=your_mysql_password_here
MYSQL_DATABASE=business_matrix
```

For **Production** (recommended for 200,000 records), create a dedicated least-privilege MySQL user in MySQL Workbench:
```sql
CREATE USER IF NOT EXISTS 'bm_app'@'localhost' IDENTIFIED BY 'STRONG_UNIQUE_PASSWORD';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, INDEX, ALTER
ON business_matrix.* TO 'bm_app'@'localhost';
FLUSH PRIVILEGES;
```
Then set `MYSQL_USER=bm_app` in `.env`. Never commit `.env` to Git.

---

## 6. Python-to-MySQL Connection Architecture

`database\connection.py` (`DatabaseManager`) supports two connection layers automatically:
1. **SQLAlchemy ORM (`database\models.py`)** using `mysql+pymysql://...` with connection pooling (`MYSQL_POOL_SIZE=10`, `MYSQL_MAX_OVERFLOW=20`, `pool_pre_ping=True`).
2. **Automatic Pure-Python `PyMySQL` DBAPI Fallback:** If Windows Application Control blocks SQLAlchemy's compiled `_collections_cy` `.pyd` binary, `DatabaseManager` automatically switches to parameterized `PyMySQL` transactions without code changes or user intervention.

---

## 7. Database Testing

### Test via PowerShell
```powershell
python -c "from database.connection import DatabaseManager; db=DatabaseManager(); print(db.test_connection()); print(db.get_kpis())"
```
**Expected output:**
```text
(True, 'Database connection successful.')
{'total_ideas': 0, 'completed_research': 0, 'pending_research': 0, 'failed_research': 0, ...}
```

### Test via Streamlit UI
1. Open the dashboard (`python -m streamlit run app.py`).
2. Go to **9. API Settings**.
3. Click **Test MySQL Connection** and **Initialize / Verify MySQL Schema**.

---

## 8. Database Troubleshooting

| Error | Cause | Fix |
|---|---|---|
| `(1045, "Access denied for user 'root'@'localhost'")` | Wrong or empty `MYSQL_PASSWORD` in `.env` | Update `MYSQL_PASSWORD` in `.env`, then restart app or click **Reload .env Configuration** in **9. API Settings**. |
| `(2003, "Can't connect to MySQL server on '127.0.0.1'")` | MySQL Windows service (`MySQL80`) is stopped | Open `services.msc`, start **MySQL80**, and retry. |
| `(1049, "Unknown database 'business_matrix'")` | Schema not created yet | Run `python app.py --init-db` or execute `database\schema.sql`. |
| `Packet sequence number wrong` / `cryptography` error | Missing `cryptography` for MySQL 8 `caching_sha2_password` | Run `python -m pip install cryptography>=42.0.0`. |
