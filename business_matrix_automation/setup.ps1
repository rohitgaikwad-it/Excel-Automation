<#
.SYNOPSIS
    Complete Windows PowerShell setup script for Business Matrix (Indian + Outside India Business Ideas).
.DESCRIPTION
    1. Runs existing setup_project.ps1 checks (Python, venv, pip packages, folders, .env preservation).
    2. Initializes Indian + Outside India MySQL tables and shared taxonomy safely.
    3. Runs the full unit and integration test suite.
#>

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "Running Business Matrix setup..." -ForegroundColor Cyan
& (Join-Path $PSScriptRoot "setup_project.ps1")

Write-Host "`n[Extra 1/2] Initializing Indian, International & Integrated MySQL schema..." -ForegroundColor Yellow
try {
    & python app.py --init-international-db
    & python app.py --init-integrated-db
    Write-Host "Business Matrix MySQL schema verified." -ForegroundColor Green
} catch {
    Write-Host "WARNING: MySQL initialization failed ($($_.Exception.Message)). Check MYSQL_PASSWORD in .env." -ForegroundColor DarkYellow
}

Write-Host "`n[Extra 2/2] Running automated verification tests..." -ForegroundColor Yellow
& python -m unittest discover -s tests -v
