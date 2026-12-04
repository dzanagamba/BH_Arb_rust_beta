#!/usr/bin/env bash
# Start the Surebet scanner and open the dashboard (Linux, macOS).
# Stop it with Ctrl+C here, or from the dashboard: Settings > Server > Stop server.
set -euo pipefail
cd "$(dirname "$0")"

PY=".venv/bin/python"
if [ ! -x "$PY" ]; then
    echo "No virtual environment found. Create it once with:"
    echo "  uv venv -p 3.11 .venv && uv pip install -p .venv/bin/python -r requirements.lock"
    echo "  .venv/bin/python -m playwright install chromium"
    exit 1
fi

# Scans need no browser; only the link checks (Check links, link sweeps) use
# Chromium. Check once, locally (no page is opened, no request is made).
if ! "$PY" -c 'from dotenv import load_dotenv
load_dotenv()
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    p.chromium.launch().close()' >/dev/null 2>&1; then
    echo "Note: Chromium could not start. Scans work without it; the link checks need it."
    echo "  Fix: .venv/bin/python -m playwright install chromium"
    echo "  (or set PLAYWRIGHT_BROWSERS_PATH in .env to the existing install)"
fi

# Same PORT as config/settings.py: .env override, else 8000.
PORT=8000
if [ -f .env ]; then
    value="$(grep -E '^PORT=' .env | tail -n 1 | cut -d= -f2- || true)"
    if [ -n "$value" ]; then PORT="$value"; fi
fi
URL="http://localhost:${PORT}"

open_page() {
    if command -v xdg-open >/dev/null 2>&1; then xdg-open "$URL" >/dev/null 2>&1 || true
    elif command -v open >/dev/null 2>&1; then open "$URL" || true
    else echo "Open $URL in your browser."
    fi
}

# Already running? Just open the page.
if curl -fsS -o /dev/null -m 2 "$URL/api/health" 2>/dev/null; then open_page; exit 0; fi

# Open the page when the server answers (up to 60 s), then run the server in
# the foreground so errors stay visible and Ctrl+C stops it.
(
    for _ in $(seq 1 60); do
        if curl -fsS -o /dev/null -m 1 "$URL/api/health" 2>/dev/null; then open_page; exit 0; fi
        sleep 1
    done
    echo "The server did not answer on $URL within 60 s."
) &
exec "$PY" main.py
