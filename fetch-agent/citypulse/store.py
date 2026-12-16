"""SQLite store shared by the agent and the web map. One file, WAL mode."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    place TEXT,
    address TEXT,
    ward_name TEXT,
    ward_no TEXT,
    corporation TEXT,
    severity INTEGER NOT NULL,
    short_description TEXT,
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    report_count INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'open',
    recurring_count INTEGER NOT NULL DEFAULT 0,
    priority_score REAL,
    priority_level TEXT,
    department TEXT,
    complaint TEXT,
    is_demo INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_inc_cat_seen ON incidents(category, last_seen);
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id INTEGER NOT NULL REFERENCES incidents(id),
    ts REAL NOT NULL,
    text TEXT,
    image_url TEXT,
    severity INTEGER,
    reporter_hash TEXT,
    classifier TEXT
);
CREATE INDEX IF NOT EXISTS idx_rep_inc ON reports(incident_id);
CREATE TABLE IF NOT EXISTS updates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id INTEGER NOT NULL REFERENCES incidents(id),
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    note TEXT
);
CREATE INDEX IF NOT EXISTS idx_upd_inc ON updates(incident_id);
CREATE TABLE IF NOT EXISTS photos (
    key TEXT PRIMARY KEY,
    mime TEXT NOT NULL,
    data TEXT NOT NULL,
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS geocache (
    q TEXT PRIMARY KEY,
    result TEXT NOT NULL,
    ts REAL NOT NULL
);
"""

FIRST_INCIDENT_ID = 1001  # shows as CP-1001

# One shared connection, guarded by a lock: the agent loop and the web thread both use it.
# Backends:
#   - local SQLite file (default; fine on a machine with a persistent disk)
#   - Turso via libsql embedded replica when TURSO_DATABASE_URL is set: reads come from a
#     local copy, writes go to Turso, so reports survive Render free-tier restarts.
_lock = threading.RLock()
SYNC_EVERY_S = 15
_sync_state = {"t": 0.0}
_con = None
_backend = ""


def _db_path() -> str:
    return config.DB_PATH


class Row(dict):
    """dict that also allows row[0], like sqlite3.Row."""

    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


class _Cursor:
    def __init__(self, cur):
        self._cur = cur

    @property
    def lastrowid(self):
        return self._cur.lastrowid

    def _row(self, t):
        if t is None:
            return None
        cols = [d[0] for d in self._cur.description]
        return Row(zip(cols, t))

    def fetchone(self):
        return self._row(self._cur.fetchone())

    def fetchall(self):
        return [self._row(t) for t in self._cur.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())


class _Conn:
    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, params=()):
        return _Cursor(self.raw.execute(sql, params))

    def executemany(self, sql, seq):
        return self.raw.executemany(sql, seq)


def _open():
    global _backend
    _backend = ""
    Path(_db_path()).parent.mkdir(parents=True, exist_ok=True)
    raw = None
    if config.TURSO_DATABASE_URL:
        try:
            import libsql  # pip install libsql

            raw = libsql.connect(_db_path(), sync_url=config.TURSO_DATABASE_URL,
                                 auth_token=config.TURSO_AUTH_TOKEN)
            raw.sync()
            _backend = "turso"
        except Exception as exc:
            # Keep the agent online even if Turso is misconfigured; /api/health shows it.
            logging.getLogger("citypulse.store").error("Turso connect failed, using local SQLite: %s", exc)
            raw = None
            _backend = "sqlite (turso failed)"
    if raw is None:
        raw = sqlite3.connect(_db_path(), timeout=10, check_same_thread=False)
        raw.execute("PRAGMA journal_mode=WAL")
        _backend = _backend or "sqlite"
    raw.executescript(SCHEMA)
    if not raw.execute("SELECT 1 FROM sqlite_sequence WHERE name='incidents'").fetchone():
        raw.execute("INSERT INTO sqlite_sequence(name, seq) VALUES ('incidents', ?)", (FIRST_INCIDENT_ID - 1,))
    raw.commit()
    return raw


@contextmanager
def connect():
    global _con
    with _lock:
        if _con is None:
            _con = _open()
            _sync_state["t"] = time.time()
        elif _backend == "turso" and time.time() - _sync_state["t"] > SYNC_EVERY_S:
            # The Agentverse-hosted agent writes to Turso directly; pull its rows into our replica.
            _sync_state["t"] = time.time()
            try:
                _con.sync()
            except Exception as exc:
                logging.getLogger("citypulse.store").warning("turso sync failed: %s", exc)
        try:
            yield _Conn(_con)
            _con.commit()
        except Exception:
            _con.rollback()
            raise


def backend() -> str:
    return _backend


def reset_for_tests() -> None:
    global _con
    with _lock:
        if _con is not None:
            try:
                _con.close()
            except Exception:
                pass
        _con = None


def code(incident_id: int) -> str:
    return f"CP-{incident_id}"


def parse_code(text: str) -> int | None:
    import re

    m = re.search(r"CP-?(\d+)", text or "", re.I)
    return int(m.group(1)) if m else None


def hash_reporter(sender: str) -> str:
    if not sender:
        return ""
    return "r_" + hmac.new(config.REPORTER_SALT.encode(), sender.encode(), hashlib.sha256).hexdigest()[:16]


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


# ---------- geocode cache ----------

def geocache_get(q: str) -> dict | None:
    with connect() as con:
        row = con.execute("SELECT result FROM geocache WHERE q=?", (q.lower(),)).fetchone()
    return json.loads(row["result"]) if row else None


def geocache_put(q: str, result: dict) -> None:
    with connect() as con:
        con.execute("INSERT OR REPLACE INTO geocache(q, result, ts) VALUES (?,?,?)",
                    (q.lower(), json.dumps(result), time.time()))


# ---------- incidents ----------

def find_duplicate(category: str, lat: float, lon: float, now: float | None = None) -> tuple[dict, float] | None:
    """Nearest open incident of the same category within the radius and time window."""
    now = now or time.time()
    since = now - config.DEDUPE_WINDOW_DAYS * 86400
    d = config.DEDUPE_RADIUS_M / 111_000 * 1.5  # generous degree box prefilter
    with connect() as con:
        rows = con.execute(
            """SELECT * FROM incidents WHERE category=? AND status='open' AND last_seen>=?
               AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?""",
            (category, since, lat - d, lat + d, lon - d, lon + d),
        ).fetchall()
    best = None
    for r in rows:
        dist = haversine_m(lat, lon, r["lat"], r["lon"])
        if dist <= config.DEDUPE_RADIUS_M and (best is None or dist < best[1]):
            best = (dict(r), dist)
    return best


def create_incident(fields: dict) -> int:
    cols = ", ".join(fields)
    marks = ", ".join("?" for _ in fields)
    with connect() as con:
        cur = con.execute(f"INSERT INTO incidents ({cols}) VALUES ({marks})", tuple(fields.values()))
        return int(cur.lastrowid)


def update_incident(incident_id: int, fields: dict) -> None:
    sets = ", ".join(f"{k}=?" for k in fields)
    with connect() as con:
        con.execute(f"UPDATE incidents SET {sets} WHERE id=?", (*fields.values(), incident_id))


def add_report(incident_id: int, *, ts: float, text: str, image_url: str | None, severity: int,
               reporter_hash: str, classifier: str) -> int:
    with connect() as con:
        cur = con.execute(
            "INSERT INTO reports (incident_id, ts, text, image_url, severity, reporter_hash, classifier)"
            " VALUES (?,?,?,?,?,?,?)",
            (incident_id, ts, text, image_url, severity, reporter_hash, classifier),
        )
        return int(cur.lastrowid)


def reporter_already_reported(incident_id: int, reporter_hash: str) -> bool:
    if not reporter_hash:
        return False
    with connect() as con:
        return con.execute("SELECT 1 FROM reports WHERE incident_id=? AND reporter_hash=?",
                           (incident_id, reporter_hash)).fetchone() is not None


def attach_photo(incident_id: int, reporter_hash: str, image_url: str) -> None:
    """Put a photo on this reporter's latest report for the incident if it has none yet."""
    with connect() as con:
        con.execute(
            """UPDATE reports SET image_url=? WHERE id=(SELECT id FROM reports WHERE incident_id=? AND reporter_hash=?
               AND (image_url IS NULL OR image_url='') ORDER BY ts DESC LIMIT 1)""",
            (image_url, incident_id, reporter_hash))


def get_incident(incident_id: int) -> dict | None:
    with connect() as con:
        row = con.execute("SELECT * FROM incidents WHERE id=?", (incident_id,)).fetchone()
    return dict(row) if row else None


def get_reports(incident_id: int) -> list[dict]:
    with connect() as con:
        rows = con.execute(
            "SELECT id, ts, text, image_url, severity, classifier FROM reports WHERE incident_id=? ORDER BY ts",
            (incident_id,),
        ).fetchall()
    return [dict(r) for r in rows]


MAX_PHOTO_B64 = 900_000  # ~650 KB image; the web form already resizes to 1024 px


def save_photo(data_url: str) -> str | None:
    """Keep a web-uploaded photo (data: URL) and return its key, or None if it isn't a usable image."""
    head, sep, data = (data_url or "").partition(",")
    if not sep or not head.startswith("data:image/") or ";base64" not in head or len(data) > MAX_PHOTO_B64:
        return None
    mime = head[5:].split(";")[0]
    if mime not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
        return None
    key = hashlib.sha256(data.encode()).hexdigest()[:24]
    with connect() as con:
        con.execute("INSERT OR IGNORE INTO photos (key, mime, data, ts) VALUES (?,?,?,?)",
                    (key, mime, data, time.time()))
    return key


def get_photo(key: str) -> tuple[str, bytes] | None:
    import base64
    with connect() as con:
        r = con.execute("SELECT mime, data FROM photos WHERE key=?", (key,)).fetchone()
    return (r["mime"], base64.b64decode(r["data"])) if r else None


def list_incidents(limit: int = 2000) -> list[dict]:
    with connect() as con:
        rows = con.execute(
            """SELECT id, category, lat, lon, place, ward_name, ward_no, corporation, severity,
                      first_seen, last_seen, report_count, status, recurring_count,
                      priority_score, priority_level, department, short_description, is_demo
               FROM incidents ORDER BY priority_score DESC, last_seen DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def nearby_open(lat: float, lon: float, radius_m: float = 2000, limit: int = 5) -> list[dict]:
    d = radius_m / 111_000 * 1.2
    with connect() as con:
        rows = con.execute(
            """SELECT * FROM incidents WHERE status='open' AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?""",
            (lat - d, lat + d, lon - d, lon + d),
        ).fetchall()
    out = []
    for r in rows:
        dist = haversine_m(lat, lon, r["lat"], r["lon"])
        if dist <= radius_m:
            out.append({**dict(r), "distance_m": dist})
    out.sort(key=lambda r: (-(r["priority_score"] or 0), r["distance_m"]))
    return out[:limit]


def stats() -> dict:
    with connect() as con:
        row = con.execute(
            """SELECT COUNT(*) AS total,
                      SUM(CASE WHEN priority_level IN ('HIGH','CRITICAL') AND status='open' THEN 1 ELSE 0 END) AS high,
                      SUM(CASE WHEN report_count>1 THEN report_count-1 ELSE 0 END) AS merged,
                      SUM(CASE WHEN recurring_count>0 THEN 1 ELSE 0 END) AS recurring,
                      COALESCE(SUM(report_count),0) AS reports,
                      SUM(is_demo) AS demo
               FROM incidents"""
        ).fetchone()
    return {k: int(row[k] or 0) for k in row.keys()}


def add_update(incident_id: int, kind: str, note: str = "", ts: float | None = None) -> None:
    """A verified status change (fixed / reopened) for the public timeline."""
    with connect() as con:
        con.execute("INSERT INTO updates (incident_id, ts, kind, note) VALUES (?,?,?,?)",
                    (incident_id, ts or time.time(), kind, note[:300]))


def get_updates(incident_id: int) -> list[dict]:
    with connect() as con:
        rows = con.execute("SELECT ts, kind, note FROM updates WHERE incident_id=? ORDER BY ts",
                           (incident_id,)).fetchall()
    return [dict(r) for r in rows]


def same_spot_history(inc: dict) -> list[dict]:
    """Other incidents of the same kind at the same spot (any status), oldest first: shows recurrence."""
    d = config.DEDUPE_RADIUS_M / 111_000 * 1.5
    with connect() as con:
        rows = con.execute(
            """SELECT id, category, lat, lon, place, first_seen, last_seen, report_count, status FROM incidents
               WHERE category=? AND id<>? AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?""",
            (inc["category"], inc["id"], inc["lat"] - d, inc["lat"] + d, inc["lon"] - d, inc["lon"] + d),
        ).fetchall()
    out = [dict(r) for r in rows if haversine_m(inc["lat"], inc["lon"], r["lat"], r["lon"]) <= config.DEDUPE_RADIUS_M]
    if not out:
        return []
    with connect() as con:
        ids = [r["id"] for r in out]
        fixed = con.execute(
            f"SELECT incident_id, MAX(ts) AS ts FROM updates WHERE kind='fixed' AND incident_id IN ({','.join('?' * len(ids))})"
            " GROUP BY incident_id", ids).fetchall()
    fixed_at = {r["incident_id"]: r["ts"] for r in fixed}
    for r in out:
        r["fixed_at"] = fixed_at.get(r["id"])
    return sorted(out, key=lambda r: r["first_seen"])


def delete_incident(incident_id: int) -> bool:
    with connect() as con:
        con.execute("DELETE FROM reports WHERE incident_id=?", (incident_id,))
        con.execute("DELETE FROM updates WHERE incident_id=?", (incident_id,))
        cur = con.execute("DELETE FROM incidents WHERE id=?", (incident_id,))
        return cur is not None
