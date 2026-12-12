"""Settings, read from the environment (.env). Every value has a safe default."""

from __future__ import annotations

import os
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
WARDS_PATH = os.getenv("CITYPULSE_WARDS", str(ROOT / "data" / "wards.kml"))
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")

# Nebius Token Factory (OpenAI-compatible).
NEBIUS_API_KEY = os.getenv("NEBIUS_API_KEY", "").strip()
NEBIUS_BASE_URL = os.getenv("NEBIUS_BASE_URL", "https://api.tokenfactory.nebius.com/v1").rstrip("/")
# GUESS: check the Token Factory catalog for the current vision model id before Day 1 demo.
NEBIUS_VISION_MODEL = os.getenv("NEBIUS_VISION_MODEL", "Qwen/Qwen2.5-VL-72B-Instruct").strip()
# Used only when there is no photo and keywords can't tell the category.
NEBIUS_TEXT_MODEL = os.getenv("NEBIUS_TEXT_MODEL", os.getenv("NEBIUS_MODEL_ID", "")).strip()

VISION_TIMEOUT = _f("LLM_TIMEOUT_SECONDS", 12.0)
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

# Salt for hashing reporter ids before storage. Set a private value in production.
REPORTER_SALT = os.getenv("CITYPULSE_REPORTER_SALT", "citypulse-dev-salt")
