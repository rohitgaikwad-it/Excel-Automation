Set-Location $PSScriptRoot
$pythonExe = if (Test-Path (Join-Path $PSScriptRoot "venv\Scripts\python.exe")) { Join-Path $PSScriptRoot "venv\Scripts\python.exe" } else { "python" }
& $pythonExe app.py --init-db
