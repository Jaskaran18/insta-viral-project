# MusicIntel setup for Windows (PowerShell). Run from the musicintel folder:
#   powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
$ErrorActionPreference = "Stop"
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
  Write-Host "FFmpeg not found. Install with:  winget install Gyan.FFmpeg   (then reopen the terminal)" -ForegroundColor Yellow
}
if (-not (Test-Path .env)) { Copy-Item .env.example .env; Write-Host "Created .env - add your keys." }
.\.venv\Scripts\python.exe main.py init-db
.\.venv\Scripts\python.exe -m pytest
Write-Host "Start the dashboard with:  .\.venv\Scripts\python.exe main.py serve   ->  http://127.0.0.1:8000"
