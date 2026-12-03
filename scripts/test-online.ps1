# Run the app on this computer and share it for user testing through a Cloudflare quick tunnel.
#
#   powershell -ExecutionPolicy Bypass -File scripts\test-online.ps1
#
# Needs Python 3.10+ (python.org) and cloudflared:
#   winget install --id Cloudflare.cloudflared
#
# Uses its own database (instance\user-testing.db), filled with made-up sample data the first
# time. The sample logins are printed and saved to instance\demo-logins.txt. Press Ctrl+C to stop.
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

if (-not (Get-Command cloudflared -ErrorAction SilentlyContinue)) {
    Write-Host "cloudflared isn't installed. Run: winget install --id Cloudflare.cloudflared  (then open a new window)"
    exit 1
}

if (-not (Test-Path .venv)) { python -m venv .venv }
& .venv\Scripts\python.exe -m pip install --quiet -r requirements.txt

if (-not $env:TIMECLOCK_DB) { $env:TIMECLOCK_DB = Join-Path (Get-Location) "instance\user-testing.db" }
$env:TRUST_PROXY = "1"
$env:SECURE_COOKIES = "1"
if (-not $env:PORT) { $env:PORT = "5000" }
if (-not $env:ADMIN_PASSWORD) { $env:ADMIN_PASSWORD = & .venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(12))" }

if (-not (Test-Path $env:TIMECLOCK_DB)) {
    & .venv\Scripts\python.exe scripts\seed_demo.py
} else {
    Write-Host "Using the existing test database $env:TIMECLOCK_DB (logins in instance\demo-logins.txt)."
}
Write-Host "Setup key, only needed if the database has no admin account: $env:ADMIN_PASSWORD"

$server = Start-Process -FilePath .venv\Scripts\waitress-serve.exe -NoNewWindow -PassThru `
    -ArgumentList "--listen=127.0.0.1:$env:PORT", "--call", "timeclock:create_app"
try {
    Start-Sleep -Seconds 2
    Write-Host ""
    Write-Host "Starting the tunnel. Share the https://....trycloudflare.com address it prints below."
    Write-Host "It changes every time you run this script. Press Ctrl+C to stop."
    Write-Host ""
    cloudflared tunnel --no-autoupdate --url "http://127.0.0.1:$env:PORT"
} finally {
    Stop-Process -Id $server.Id -ErrorAction SilentlyContinue
}
