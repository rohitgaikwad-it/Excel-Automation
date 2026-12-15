<#
.SYNOPSIS
    Safe Windows PowerShell setup script for Business Matrix Automation.
.DESCRIPTION
    1. Checks Python 3.11+ installation.
    2. Creates virtual environment (venv) if missing.
    3. Activates the virtual environment.
    4. Installs dependencies from requirements.txt using python -m pip.
    5. Ensures required project folders exist without overwriting existing files.
    6. Creates .env.example if missing (never overwrites existing files or stores API keys).
    7. Checks project configuration and displays setup status.
#>

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host " Business Matrix Automation - Windows PowerShell Setup" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

# 1. Check Python installation
Write-Host "`n[1/7] Checking Python installation..." -ForegroundColor Yellow
$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pythonCmd) {
    Write-Host "ERROR: 'python' is not recognized in PATH. Install Python 3.11 and check 'Add python.exe to PATH'." -ForegroundColor Red
    exit 1
}
$pyVersion = & python --version 2>&1
Write-Host "Found: $pyVersion ($($pythonCmd.Source))" -ForegroundColor Green

# 2. Create virtual environment if missing (never overwrite existing)
Write-Host "`n[2/7] Checking virtual environment (.\venv)..." -ForegroundColor Yellow
$venvPath = Join-Path $PSScriptRoot "venv"
$venvActivate = Join-Path $venvPath "Scripts\Activate.ps1"
if (-not (Test-Path $venvActivate)) {
    Write-Host "Creating virtual environment in .\venv ..."
    try {
        & python -m venv $venvPath
        Write-Host "Virtual environment created." -ForegroundColor Green
    } catch {
        Write-Host "WARNING: Could not create venv ($($_.Exception.Message)). Continuing with current Python." -ForegroundColor DarkYellow
    }
} else {
    Write-Host "Existing .\venv found (preserved)." -ForegroundColor Green
}

# 3. Activate virtual environment if available
Write-Host "`n[3/7] Activating Python environment..." -ForegroundColor Yellow
$activated = $false
if (Test-Path $venvActivate) {
    try {
        . $venvActivate
        $activated = $true
        Write-Host "Activated virtual environment: $venvPath" -ForegroundColor Green
    } catch {
        Write-Host "WARNING: PowerShell execution policy or App Control prevented activating venv. Using system Python via 'python -m'." -ForegroundColor DarkYellow
    }
} else {
    Write-Host "Using system Python interpreter." -ForegroundColor DarkYellow
}

# 4. Install Python dependencies (via python -m pip to stay App-Control safe)
Write-Host "`n[4/7] Checking / installing Python dependencies from requirements.txt..." -ForegroundColor Yellow
if (Test-Path (Join-Path $PSScriptRoot "requirements.txt")) {
    try {
        & python -m pip install -r (Join-Path $PSScriptRoot "requirements.txt")
        Write-Host "Dependencies installed/verified." -ForegroundColor Green
    } catch {
        Write-Host "WARNING: pip install encountered an issue ($($_.Exception.Message)). Verifying pre-installed packages..." -ForegroundColor DarkYellow
        & python -c "import importlib.util; req=['streamlit','pandas','openpyxl','watchdog','google.genai','openai','pymysql','plotly','pydantic','dotenv','requests','bs4']; missing=[p for p in req if not importlib.util.find_spec(p)]; print('Missing runtime packages:', missing)"
    }
} else {
    Write-Host "WARNING: requirements.txt not found." -ForegroundColor DarkYellow
}

# 5. Create required project folders (non-destructive)
Write-Host "`n[5/7] Ensuring required project directories exist..." -ForegroundColor Yellow
$requiredFolders = @(
    "config", "database", "input", "output", "backup", "logs",
    "research", "excel", "automation", "validation", "dashboard", "tests"
)
foreach ($folder in $requiredFolders) {
    $fullPath = Join-Path $PSScriptRoot $folder
    if (-not (Test-Path $fullPath)) {
        New-Item -ItemType Directory -Path $fullPath -Force | Out-Null
        Write-Host "Created folder: $folder" -ForegroundColor Green
    }
}
Write-Host "All required project directories verified." -ForegroundColor Green

# 6. Create .env.example ONLY if missing (never overwrite existing files; no real keys)
Write-Host "`n[6/7] Checking .env.example and .env..." -ForegroundColor Yellow
$envExamplePath = Join-Path $PSScriptRoot ".env.example"
if (-not (Test-Path $envExamplePath)) {
    @'
DEFAULT_AI_PROVIDER=gemini
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-2.5-flash
OPENAI_API_KEY=your_openai_api_key_here
OPENAI_MODEL=gpt-4o-mini
TAVILY_API_KEY=
SERPER_API_KEY=
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=root
MYSQL_PASSWORD=your_mysql_password_here
MYSQL_DATABASE=business_matrix
DEFAULT_EXCEL_PATH=C:\Users\gaikw\Desktop\Excel Automation\Business Ideas.xlsx
DEFAULT_OUTPUT_PATH=output/completed_business_ideas.xlsx
BACKUP_DIR=backup
LOG_DIR=logs
BATCH_SIZE=25
MAX_RETRIES=3
RETRY_BASE_DELAY=2.0
API_RATE_LIMIT_RPM=30
WATCHDOG_DEBOUNCE_SECONDS=2.5
LOG_LEVEL=INFO
'@ | Set-Content -Path $envExamplePath -Encoding UTF8
    Write-Host "Created .env.example." -ForegroundColor Green
} else {
    Write-Host ".env.example already exists (preserved)." -ForegroundColor Green
}

$envPath = Join-Path $PSScriptRoot ".env"
if (-not (Test-Path $envPath)) {
    Copy-Item -Path $envExamplePath -Destination $envPath
    Write-Host "Created .env from .env.example. Fill in your API keys and MySQL password before running." -ForegroundColor DarkYellow
} else {
    Write-Host ".env already exists (preserved)." -ForegroundColor Green
}

# 7. Check project configuration & display completion status
Write-Host "`n[7/7] Checking project configuration..." -ForegroundColor Yellow
& python -c "from config.settings import get_settings, mask_secret; s=get_settings(); print('  Workbook Path :', s.default_excel_path, '(Exists:' , s.default_excel_path.exists(), ')'); print('  AI Provider   :', s.default_ai_provider); print('  Gemini Key    :', mask_secret(s.gemini_api_key)); print('  OpenAI Key    :', mask_secret(s.openai_api_key)); print('  MySQL Target  :', f'{s.mysql_user}@{s.mysql_host}:{s.mysql_port}/{s.mysql_database}')"

Write-Host "`n============================================================" -ForegroundColor Cyan
Write-Host " Setup Check Complete!" -ForegroundColor Green
Write-Host " Next Steps:" -ForegroundColor Cyan
Write-Host "  1. Edit .env with your GEMINI_API_KEY / OPENAI_API_KEY and MYSQL_PASSWORD"
Write-Host "  2. Initialize MySQL : python app.py --init-db"
Write-Host "  3. Run Tests        : python -m unittest discover -s tests -v"
Write-Host "  4. Launch Dashboard : python -m streamlit run app.py"
Write-Host "============================================================" -ForegroundColor Cyan
