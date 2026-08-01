"""
Vercel entrypoint. Vercel's @vercel/python runtime looks for a top-level `app`
WSGI object in this file.
"""
import os
import sys
from pathlib import Path

# Make web/ importable
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from web import db
from web.server import app  # the Flask app

# Initialize DB tables on cold start (idempotent — CREATE TABLE IF NOT EXISTS)
try:
    db.init_db()
except Exception as e:
    print(f"[boot] init_db warning: {e}")

# Vercel needs `app` exposed at module level
__all__ = ["app"]
