"""Settings, read from the environment (.env). Every value has a safe default."""

from __future__ import annotations

import os
import re
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


def _f(name: str, default: float) -> float:
    try:
        v = float(os.getenv(name, "").strip() or default)
        return v if v > 0 else default
    except ValueError:
        return default


ROOT = Path(__file__).resolve().parent.parent

# Turso (free hosted SQLite). When set, DB_PATH is only a local replica.
TURSO_DATABASE_URL = os.getenv("TURSO_DATABASE_URL", "").strip()
TURSO_AUTH_TOKEN = os.getenv("TURSO_AUTH_TOKEN", "").strip()

DB_PATH = os.getenv("CITYPULSE_DB", str(ROOT / "data" / "citypulse.db"))
# GBA ward boundaries. KML or GeoJSON, both work. See README "Ward boundaries".
WARDS_PATH = os.getenv("CITYPULSE_WARDS") or next(
    (str(p) for p in (ROOT / "data" / "wards.geojson", ROOT / "data" / "wards.kml") if p.exists()),
    str(ROOT / "data" / "wards.geojson"))
def _base_url(raw: str) -> str:
    """Guard against pasted-twice values like 'https://a.comhttps://b.com/'. Keeps the last URL."""
    urls = re.findall(r"https?://[^\s\"']+?(?=https?://|$|\s)", (raw or "").strip())
    url = urls[-1] if urls else "http://localhost:8000"
    return url.rstrip("/")


PUBLIC_BASE_URL = _base_url(os.getenv("PUBLIC_BASE_URL", ""))

# Google Gemini free tier (key from aistudio.google.com). Blank = keyword rules only.
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
# GUESS: fast free-tier vision model as of Dec 2026; switch with GEMINI_MODEL if it changes.
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
MAX_IMAGE_BYTES = 6 * 1024 * 1024

VISION_TIMEOUT = _f("GEMINI_TIMEOUT_SECONDS", 10.0)  # image download + Gemini, total
GEOCODE_TIMEOUT = _f("GEOCODE_TIMEOUT_SECONDS", 8.0)
PIPELINE_BUDGET = _f("CITYPULSE_BUDGET_SECONDS", 13.0)  # must stay under AGENT_SLA_SECONDS

# Duplicate rule from the plan: same category, within 75 m, last 30 days.
DEDUPE_RADIUS_M = _f("DEDUPE_RADIUS_M", 75.0)
DEDUPE_WINDOW_DAYS = _f("DEDUPE_WINDOW_DAYS", 30.0)

# Nominatim policy: identify the app, max 1 request/second.
NOMINATIM_URL = os.getenv("NOMINATIM_URL", "https://nominatim.openstreetmap.org/search")
NOMINATIM_UA = os.getenv("NOMINATIM_USER_AGENT", f"CityPulse/0.1 (+{PUBLIC_BASE_URL})")
# Greater Bengaluru bounding box: left, top, right, bottom (lon, lat, lon, lat).
BLR_VIEWBOX = "77.37,13.18,77.85,12.73"

# Show a map picture inside the ASI:One reply (markdown image of /map/CP-xxxx.png).
INLINE_MAP = os.getenv("CITYPULSE_INLINE_MAP", "true").lower() != "false"

# Shared secret for the Agentverse-hosted agent calling POST /api/agent-chat. Blank = endpoint off.
AGENT_CHAT_KEY = os.getenv("CITYPULSE_AGENT_KEY", "").strip()

# Admin actions (delete a stray incident, mark demo/fixed) need this token. Blank = disabled.
ADMIN_TOKEN = os.getenv("CITYPULSE_ADMIN_TOKEN", "").strip()

# Salt for hashing reporter ids before storage. Set a private value in production.
REPORTER_SALT = os.getenv("CITYPULSE_REPORTER_SALT", "citypulse-dev-salt")
