#!/usr/bin/env bash
# Run the app on this computer and share it for user testing through a Cloudflare quick tunnel.
#
#   ./scripts/test-online.sh
#
# Needs Python 3.10+ and cloudflared (https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/):
#   macOS:  brew install cloudflared
#   Linux:  see the link above (a .deb/.rpm package or a single binary)
#
# Uses its own database (instance/user-testing.db), filled with made-up sample data the first
# time. The sample logins are printed and saved to instance/demo-logins.txt. Press Ctrl+C to stop.
set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v cloudflared >/dev/null 2>&1; then
  echo "cloudflared isn't installed. macOS: brew install cloudflared"
  echo "Other systems: https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/"
  exit 1
fi

PY="${PYTHON:-python3}"
[ -d .venv ] || "$PY" -m venv .venv
.venv/bin/pip install --quiet -r requirements.txt

export TIMECLOCK_DB="${TIMECLOCK_DB:-$PWD/instance/user-testing.db}"
export TRUST_PROXY=1          # Cloudflare passes on the visitor's address and https
export SECURE_COOKIES=1       # testers reach it over https
export PORT="${PORT:-5000}"
export ADMIN_PASSWORD="${ADMIN_PASSWORD:-$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(12))')}"

if [ ! -f "$TIMECLOCK_DB" ]; then
  .venv/bin/python scripts/seed_demo.py
else
  echo "Using the existing test database $TIMECLOCK_DB (logins in instance/demo-logins.txt)."
fi
echo "Setup key, only needed if the database has no admin account: $ADMIN_PASSWORD"

.venv/bin/waitress-serve --listen="127.0.0.1:$PORT" --call timeclock:create_app &
SERVER=$!
trap 'kill $SERVER 2>/dev/null || true' EXIT INT TERM
sleep 2

echo
echo "Starting the tunnel. Share the https://....trycloudflare.com address it prints below."
echo "It changes every time you run this script. Press Ctrl+C to stop."
echo
cloudflared tunnel --no-autoupdate --url "http://127.0.0.1:$PORT"
