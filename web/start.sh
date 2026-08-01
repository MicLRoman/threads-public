#!/usr/bin/env bash
# Double-click to launch the Threads Lab web service.
# (On macOS: right-click → Open → "Open" the first time so Gatekeeper allows it.)

set -e
cd "$(dirname "$0")"

# Create venv if it doesn't exist
if [ ! -d "venv" ]; then
  echo "📦 first-run setup, creating virtual env..."
  python3 -m venv venv
fi

# Activate venv
source venv/bin/activate

# Install deps (idempotent)
pip install -q --upgrade pip
pip install -q -r requirements.txt

# Initialize DB if needed
python -c "from db import init_db; init_db()" 2>/dev/null || \
  python -c "import sys; sys.path.insert(0, '..'); from web.db import init_db; init_db()"

# Launch the server (auto-opens browser)
echo ""
echo "🚀 starting Threads Lab on http://127.0.0.1:5077"
echo "   close this window to stop the server"
echo ""
python server.py
