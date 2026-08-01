"""
Central logging → one file you can `tail -f` to see everything live.

Log file:  web/data/threads.log   (override with LOG_FILE env var)
Rotates at 2 MB, keeps 3 backups. Also mirrors to stdout.

Usage:
    from .logger import get_logger
    log = get_logger("ai")
    log.info("gemini %s -> %s in %.1fs", model, status, dt)
"""
import os
import sys
import logging
from pathlib import Path
from logging.handlers import RotatingFileHandler

_LOG_DIR = Path(os.getenv("DB_DIR", str(Path(__file__).parent / "data")))
try:
    _LOG_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    _LOG_DIR = Path("/tmp")

LOG_PATH = Path(os.getenv("LOG_FILE", str(_LOG_DIR / "threads.log")))

_configured = False


def _configure_once():
    global _configured
    if _configured:
        return
    root = logging.getLogger()
    root.setLevel(logging.INFO)

    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-5s [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    try:
        fh = RotatingFileHandler(LOG_PATH, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        pass  # read-only fs (serverless) — stdout only

    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(fmt)
    root.addHandler(ch)

    # Werkzeug logs every HTTP request; the UI polls /api/bot/status every 3s,
    # which would flood the file. httpx logs every outbound call (redundant with
    # our own [ai] lines). Keep only warnings/errors from both.
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    _configured = True
    logging.getLogger("boot").info("── logging started → %s ──", LOG_PATH)


def get_logger(name: str = "threads") -> logging.Logger:
    _configure_once()
    return logging.getLogger(name)
