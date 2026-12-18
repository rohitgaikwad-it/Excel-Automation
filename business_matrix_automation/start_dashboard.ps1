Set-Location $PSScriptRoot
$pythonExe = if (Test-Path (Join-Path $PSScriptRoot "venv\Scripts\python.exe")) { Join-Path $PSScriptRoot "venv\Scripts\python.exe" } else { "python" }
& $pythonExe -m streamlit run app.py
