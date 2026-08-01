"""
Shared config read from the environment.

Kept dependency-free so any module can import it without circular imports.
"""
import os

from dotenv import load_dotenv

load_dotenv()
_here_env = os.path.join(os.path.dirname(__file__), ".env")
if os.path.exists(_here_env):
    load_dotenv(_here_env, override=False)


def _clean(name: str, default: str = "") -> str:
    """Env values pasted from a shell often keep quotes or trailing spaces."""
    val = (os.getenv(name) or default).strip().strip('"').strip("'")
    return val


# The Threads account this instance posts as — used as the default `handle`
# on every "my account" route and in the generator prompt.
MY_HANDLE = _clean("MY_HANDLE", "your_handle").lstrip("@")

# Shown in the web UI header next to the handle.
BRAND_NAME = _clean("BRAND_NAME", "Threads Lab")
