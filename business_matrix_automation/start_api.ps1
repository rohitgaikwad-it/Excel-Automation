Set-Location $PSScriptRoot
$pythonExe = if (Test-Path (Join-Path $PSScriptRoot "venv\Scripts\python.exe")) { Join-Path $PSScriptRoot "venv\Scripts\python.exe" } else { "python" }
& $pythonExe app.py --api --host 127.0.0.1 --port 8000
