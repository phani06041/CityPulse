"""
CityPulse, fully hosted on Agentverse: paste this whole file into a hosted agent's agent.py.

Everything runs here: photo reading (Gemini free tier), finding the place (landmarks +
OpenStreetMap Nominatim), duplicate merging (same issue within 75 m in 30 days), priority,
department routing and the ready-to-file complaint. Reports are saved to the same Turso
database as the web map, over Turso's HTTP API, so they show up on the public map too.
It does not need the Render service to answer.

Agent Secrets to add on Agentverse (Agent page -> Secrets), same values as on Render:
    TURSO_DATABASE_URL       libsql://citypulse-....turso.io
    TURSO_AUTH_TOKEN
    GEMINI_API_KEY           optional; without it, keyword rules classify the issue
    CITYPULSE_REPORTER_SALT  same as Render, so a person reporting through both agents merges
Optional: GEMINI_MODEL (default gemini-3.5-flash-lite), PUBLIC_BASE_URL (map site),
          MS_PROJECT_ID + MS_INGEST_KEY (Merry Shipmas usage telemetry).

Logic mirrors fetch-agent/citypulse/ in the CityPulse repo. Keep the two in step.
"""

import base64
import hashlib
import hmac
import json
import math
import os
import re
import time
from urllib.parse import quote
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import requests
from uagents import Context, Protocol
from uagents_core.contrib.protocols.chat import (
    ChatAcknowledgement,
    ChatMessage,
    EndSessionContent,
    MetadataContent,
    ResourceContent,
    StartSessionContent,
    TextContent,
    chat_protocol_spec,
)

AGENT_NAME = "CityPulse"
IST = timezone(timedelta(hours=5, minutes=30))
DEDUPE_RADIUS_M = 75.0
DEDUPE_WINDOW_DAYS = 30.0
FIRST_INCIDENT_ID = 1001
BLR_VIEWBOX = "77.37,13.18,77.85,12.73"

# Covered cities: key, name, words people use, south, west, north, east, map centre, body, where to file.
# Bengaluru is the default (landmarks + GBA ward map); the others route to their own corporation.
CITIES = [
    ("bengaluru", "Bengaluru", ("bengaluru", "bangalore", "blr"), 12.73, 77.37, 13.18, 77.85,
     "GBA", "the GBA grievance channel"),
    ("hyderabad", "Hyderabad", ("hyderabad", "secunderabad", "hyd", "cyberabad"), 17.20, 78.20, 17.60, 78.70,
     "GHMC", "the GHMC grievance channel (My GHMC app)"),
    ("chennai", "Chennai", ("chennai", "madras"), 12.85, 80.05, 13.25, 80.35,
     "Greater Chennai Corporation", "the Greater Chennai Corporation helpline (1913)"),
    ("mumbai", "Mumbai", ("mumbai", "bombay"), 18.88, 72.77, 19.30, 73.05, "BMC", "the BMC (MCGM) complaint portal"),
    ("delhi", "Delhi", ("delhi", "new delhi", "ncr"), 28.40, 76.83, 28.89, 77.35, "MCD", "the MCD 311 app"),
    ("pune", "Pune", ("pune", "poona", "pimpri", "chinchwad"), 18.40, 73.70, 18.70, 74.05,
     "PMC", "the PMC CARE grievance portal"),
]
CITY_NAMES = ", ".join(c[1] for c in CITIES)
CITY_LIST = ", ".join(c[1] for c in CITIES[:-1]) + " and " + CITIES[-1][1]


def city_for_point(lat, lon):
    return next((c for c in CITIES if c[3] <= lat <= c[5] and c[4] <= lon <= c[6]), None)


def city_mentioned(text):
    low = " " + re.sub(r"[^a-z0-9]+", " ", (text or "").lower()) + " "
    return next((c for c in CITIES if any(f" {w} " in low for w in c[2])), None)


def strip_city(phrase, city):
    out = phrase
    for w in sorted(city[2], key=len, reverse=True):
        out = re.sub(rf"(?i)(,\s*|\s+|^)(?:in\s+)?{re.escape(w)}\b", "", out)
    return out.strip(" ,") or phrase


def city_of(inc_or_corp):
    """City for an incident (or its stored corporation). Bengaluru zones and blanks -> Bengaluru."""
    corp = inc_or_corp.get("corporation") if isinstance(inc_or_corp, dict) else inc_or_corp
    corp = (corp or "").strip().lower()
    return next((c for c in CITIES[1:] if corp and corp == c[7].lower()), CITIES[0])


def _secret(name, default=""):
    # GUESS: Agentverse exposes secrets either as globals named like the secret or as env vars.
    value = globals().get(name)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return (os.getenv(name) or default).strip()


def _base_url():
    raw = _secret("PUBLIC_BASE_URL", "https://citypulse-hk4q.onrender.com")
    urls = re.findall(r"https?://[^\s\"']+?(?=https?://|$|\s)", raw)
    return (urls[-1] if urls else "https://citypulse-hk4q.onrender.com").rstrip("/")


# ============================ Turso over HTTP ============================

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS incidents (
        id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT NOT NULL, lat REAL NOT NULL,
        lon REAL NOT NULL, place TEXT, address TEXT, ward_name TEXT, ward_no TEXT, corporation TEXT,
        severity INTEGER NOT NULL, short_description TEXT, first_seen REAL NOT NULL,
        last_seen REAL NOT NULL, report_count INTEGER NOT NULL DEFAULT 1,
        status TEXT NOT NULL DEFAULT 'open', recurring_count INTEGER NOT NULL DEFAULT 0,
        priority_score REAL, priority_level TEXT, department TEXT, complaint TEXT,
        is_demo INTEGER NOT NULL DEFAULT 0)""",
    "CREATE INDEX IF NOT EXISTS idx_inc_cat_seen ON incidents(category, last_seen)",
    """CREATE TABLE IF NOT EXISTS reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id INTEGER NOT NULL REFERENCES incidents(id),
        ts REAL NOT NULL, text TEXT, image_url TEXT, severity INTEGER, reporter_hash TEXT, classifier TEXT)""",
    "CREATE INDEX IF NOT EXISTS idx_rep_inc ON reports(incident_id)",
    "CREATE TABLE IF NOT EXISTS geocache (q TEXT PRIMARY KEY, result TEXT NOT NULL, ts REAL NOT NULL)",
    # Actions people take from the reply card: filed (with ticket no), fixed (claim).
    """CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id INTEGER NOT NULL, ts REAL NOT NULL,
        kind TEXT NOT NULL, detail TEXT, reporter_hash TEXT)""",
]


def _arg(v):
    if v is None:
        return {"type": "null"}
    if isinstance(v, bool):
        return {"type": "integer", "value": str(int(v))}
    if isinstance(v, int):
        return {"type": "integer", "value": str(v)}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    return {"type": "text", "value": str(v)}


def _val(cell):
    t, v = cell.get("type"), cell.get("value")
    if t == "integer":
        return int(v)
    if t == "float":
        return float(v)
    if t == "null":
        return None
    if t == "blob":
        return base64.b64decode(cell.get("base64", ""))
    return v


def db(statements):
    """Run [(sql, args), ...] in one HTTP request. Returns [{'rows': [dict], 'lastrowid': int}]."""
    url = re.sub(r"^(libsql|turso|wss?)://", "https://", _secret("TURSO_DATABASE_URL")).rstrip("/")
    reqs = [{"type": "execute", "stmt": {"sql": sql, "args": [_arg(a) for a in args]}} for sql, args in statements]
    r = requests.post(f"{url}/v2/pipeline", timeout=8,
                      headers={"Authorization": f"Bearer {_secret('TURSO_AUTH_TOKEN')}"},
                      json={"requests": reqs + [{"type": "close"}]})
    r.raise_for_status()
    out = []
    for res in r.json().get("results", [])[: len(reqs)]:
        if res.get("type") != "ok":
            raise RuntimeError(f"turso error: {res.get('error')}")
        result = res["response"]["result"]
        cols = [c["name"] for c in result.get("cols", [])]
        rows = [dict(zip(cols, [_val(c) for c in row])) for row in result.get("rows", [])]
        rid = result.get("last_insert_rowid")
        out.append({"rows": rows, "lastrowid": int(rid) if rid not in (None, "") else None})
    return out


def q(sql, *args):
    return db([(sql, args)])[0]["rows"]


def ensure_schema():
    db([(s, ()) for s in SCHEMA])
    if not q("SELECT 1 AS x FROM sqlite_sequence WHERE name='incidents'"):
        q("INSERT INTO sqlite_sequence(name, seq) VALUES ('incidents', ?)", FIRST_INCIDENT_ID - 1)


def code(incident_id):
    return f"CP-{incident_id}"


def hash_reporter(sender):
    salt = _secret("CITYPULSE_REPORTER_SALT", "citypulse-dev-salt")
    return "r_" + hmac.new(salt.encode(), sender.encode(), hashlib.sha256).hexdigest()[:16] if sender else ""


def haversine_m(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371000.0 * math.asin(math.sqrt(a))


# ============================ classification ============================

CATEGORY_LABEL = {
    "pothole": ("🕳️", "Pothole"), "garbage": ("🗑️", "Garbage"), "streetlight": ("💡", "Streetlight out"),
    "waterlogging": ("🌊", "Waterlogging / drain"), "footpath": ("🚶", "Broken footpath"),
    "other": ("⚠️", "Civic issue"),
}
_KEYWORDS = [
    ("pothole", ("pothole", "potholes", "big hole", "huge hole", "deep hole", "hole in the road", "crater",
                 "road damage", "broken road", "road caved", "gundi")),
    ("garbage", ("garbage", "trash", "waste", "dump", "litter", "kasa", "debris", "rubbish", "black spot")),
    ("streetlight", ("streetlight", "street light", "lamp post", "no light", "dark stretch", "light not working",
                     "lights off")),
    ("waterlogging", ("waterlog", "flooded", "flooding", "drain", "overflow", "stagnant water", "sewage", "manhole")),
    ("footpath", ("footpath", "pavement", "sidewalk", "slab missing", "broken slab")),
]
_SEV_UP = ("huge", "large", "deep", "dangerous", "accident", "fell", "injur", "swerv", "massive", "school",
           "hospital", "children", "days", "weeks", "stink", "blocking", "entire")
_SEV_DOWN = ("small", "minor", "slight")
PROMPT = (
    "You are triaging a citizen photo of a civic problem in an Indian city. Reply with ONLY a JSON object, no prose: "
    '{"category": one of ["pothole","garbage","streetlight","waterlogging","footpath","other"], '
    '"severity": integer 1-5 (5 = immediate safety risk), '
    '"short_description": one factual sentence under 20 words about what is visible, '
    '"is_civic_issue": true/false}. Citizen\'s note: '
)


def keyword_classify(text):
    t = (text or "").lower()
    cat = next((c for c, words in _KEYWORDS if any(w in t for w in words)), "other")
    sev = 3 + min(2, sum(1 for w in _SEV_UP if w in t)) - (1 if any(w in t for w in _SEV_DOWN) else 0)
    return {"category": cat, "severity": max(1, min(5, sev)), "short_description": "", "model": None}


def classify(text, image_url, budget=9.0):
    fallback = keyword_classify(text)
    key = _secret("GEMINI_API_KEY")
    if not key or not (image_url or fallback["category"] == "other"):
        return fallback
    model = _secret("GEMINI_MODEL", "gemini-3.5-flash-lite")
    started = time.monotonic()
    try:
        parts = [{"text": (PROMPT if image_url else PROMPT.replace("citizen photo", "citizen message"))
                  + (text or "(none)")}]
        if image_url:
            img = requests.get(image_url, timeout=4)
            img.raise_for_status()
            if len(img.content) > 6 * 1024 * 1024:
                raise ValueError("image too large")
            mime = img.headers.get("content-type", "image/jpeg").split(";")[0]
            parts.append({"inline_data": {"mime_type": mime if mime.startswith("image/") else "image/jpeg",
                                          "data": base64.b64encode(img.content).decode()}})
        left = max(1.0, budget - (time.monotonic() - started))
        r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                          headers={"x-goog-api-key": key}, timeout=left,
                          json={"contents": [{"role": "user", "parts": parts}],
                                "generationConfig": {"temperature": 0, "maxOutputTokens": 256,
                                                     "responseMimeType": "application/json"}})
        r.raise_for_status()
        cand = (r.json().get("candidates") or [{}])[0]
        raw_text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []))
        m = re.search(r"\{.*\}", raw_text, re.S)
        raw = json.loads(m.group(0)) if m else None
    except Exception:
        return fallback
    if not raw:
        return fallback
    cat = str(raw.get("category", "")).lower().strip()
    try:
        sev = int(round(float(raw.get("severity", fallback["severity"]))))
    except (TypeError, ValueError):
        sev = fallback["severity"]
    return {"category": cat if cat in CATEGORY_LABEL else fallback["category"], "severity": max(1, min(5, sev)),
            "short_description": str(raw.get("short_description") or "").strip()[:200],
            "is_civic_issue": bool(raw.get("is_civic_issue", True)),
            "source": "vision" if image_url else "text-llm", "model": f"gemini-flash ({model})"}


# ============================ places ============================

_PREP_RE = re.compile(r"\b(near|at|on|in front of|in|opposite|opp\.?|behind|outside|beside|next to|around|along|off)"
                      r"\s+(?:the\s+)?", re.I)
_COORD_RE = re.compile(r"(-?\d{1,2}\.\d{3,})\s*,\s*(-?\d{1,3}\.\d{3,})")
_LANDMARK_WORDS = re.compile(r"\b(bridge|flyover|signal|junction|circle|cross|main|stop|bus stop|metro station|metro|"
                             r"underpass|gate|corner|area|layout|stage|phase|block|sector|\d+(?:st|nd|rd|th))\b", re.I)
_ISSUE_WORDS = re.compile(r"\b(pothole|potholes|hole|holes|crater|garbage|trash|waste|dump|pile|heap|streetlight|"
                          r"street light|light|lights|water|logging|waterlogging|drain|footpath|huge|big|large|deep|"
                          r"small|dangerous|broken|there is|there's|a|an|the|is|are|was|very|really)\b", re.I)
_NOISE_RE = re.compile(r"\b(see|check|pls|please|plz|attached|photo|photos|pic|pics|picture|image|img|video|urgent|"
                       r"asap|help|fix|thanks|thank you)\b", re.I)
_CLAUSE_WORDS = {"since", "for", "from", "till", "until", "today", "yesterday", "every", "when", "where", "which",
                 "and", "but", "so", "because", "causing", "with"}
_PLACE_ING = {"ring", "building", "wing", "king", "spring", "crossing", "parking", "landing", "bed"}
_NOT_PLACE = {"traffic", "night", "morning", "evening", "rain", "days", "weeks", "months", "front", "middle", "road",
              "the road", "area", "here", "there", "it", "this"}
_ALIASES = [
    (("silk board",), "Central Silk Board Junction", 12.9177, 77.6238, "HSR Layout"),
    (("marathahalli bridge", "marathahalli flyover"), "Marathahalli Bridge", 12.9569, 77.7011, "Marathahalli"),
    (("tin factory",), "Tin Factory", 12.9969, 77.6710, "KR Puram"),
    (("kr puram", "k r puram", "krishnarajapuram"), "KR Puram", 13.0010, 77.6780, "KR Puram"),
    (("hebbal flyover", "hebbal"), "Hebbal Flyover", 13.0358, 77.5970, "Hebbal"),
    (("majestic", "kempegowda bus"), "Majestic (Kempegowda Bus Station)", 12.9767, 77.5713, "Gandhi Nagar"),
    (("bellandur",), "Bellandur", 12.9260, 77.6762, "Bellandur"),
    (("sony world",), "Sony World Signal, Koramangala", 12.9367, 77.6267, "Koramangala"),
    (("forum mall",), "Forum Mall, Koramangala", 12.9346, 77.6113, "Koramangala"),
    (("domlur flyover", "domlur"), "Domlur", 12.9610, 77.6387, "Domlur"),
    (("electronic city", "e-city", "ecity"), "Electronic City", 12.8452, 77.6602, "Electronic City"),
    (("bda complex", "hsr bda"), "BDA Complex, HSR Layout", 12.9116, 77.6389, "HSR Layout"),
]


def _clean_phrase(seg):
    seg = re.sub(r"<[^>]*>|[^\w\s.,'&/#-]", " ", seg)
    seg = re.sub(r"\s+", " ", _ISSUE_WORDS.sub(" ", _NOISE_RE.sub(" ", seg))).strip(" ,.'\"-")
    if not seg or seg.lower() in _NOT_PLACE:
        return ""
    words = seg.split()
    for k, w in enumerate(words):
        lw = w.lower().strip(",.")
        if lw in _CLAUSE_WORDS or (w.islower() and lw.endswith(("ing", "ed")) and lw not in _PLACE_ING):
            seg = " ".join(words[:k]).strip(" ,.")
            break
    if not seg or seg.lower() in _NOT_PLACE or (len(seg.split()) == 1 and seg.islower() and len(seg) < 4):
        return ""
    return seg


def extract_places(text):
    t = _COORD_RE.sub(" ", (text or "").split("\n")[0])
    t = re.split(r"(?<!\bSt)(?<!\bDr)(?<!\bNo)(?<!\bOpp)(?<!\bopp)\.\s+|[;!?]", t)[0]
    parts = _PREP_RE.split(t)
    if len(parts) == 1:
        return [x for x in (_clean_phrase(s) for s in t.split(",")) if x][:2]
    phrases = []
    for i in range(2, len(parts), 2):
        segs = parts[i].split(",")
        first = _clean_phrase(segs[0])
        if first:
            phrases.append(first)
        for extra in segs[1:]:
            if any(w.islower() and w.endswith(("ing", "ed")) and w not in _PLACE_ING for w in extra.split()):
                break
            c = _clean_phrase(extra)
            if c and len(c.split()) <= 4:
                phrases.append(c)
            else:
                break
    seen, out = set(), []
    for p in phrases:
        if p.lower() not in seen:
            seen.add(p.lower())
            out.append(p[:80])
    return out[:3]


def _simplify(p):
    return re.sub(r"(\s+\d+)+$", "", re.sub(r"\s+", " ", _LANDMARK_WORDS.sub(" ", p)).strip(" ,"))


def _candidates(phrases):
    if not phrases:
        return []
    last, area = phrases[-1], _simplify(phrases[-1])
    cands = [", ".join(phrases), last]
    if len(phrases) > 1 and area:
        cands.append(f"{phrases[0]}, {area}")
    if area:
        cands.append(area)
    if len(phrases) > 1:
        cands.append(_simplify(phrases[0]) or phrases[0])
    seen, out = set(), []
    for c in cands:
        if c and c.lower() not in seen:
            seen.add(c.lower())
            out.append(c)
    return out[:4]


def alias_lookup(text):
    low = " " + re.sub(r"[^a-z0-9]+", " ", (text or "").lower()) + " "
    for words, name, lat, lon, loc in _ALIASES:
        if any(f" {w} " in low for w in words):
            return {"lat": lat, "lon": lon, "locality": loc, "road": "", "place": name}
    return None


def _nominatim(query, city=None):
    city = city or CITIES[0]
    r = requests.get("https://nominatim.openstreetmap.org/search", timeout=4,
                     params={"q": f"{query}, {city[1]}", "format": "jsonv2", "limit": 1, "addressdetails": 1,
                             "countrycodes": "in", "viewbox": f"{city[4]},{city[5]},{city[6]},{city[3]}",
                             "bounded": 1},
                     headers={"User-Agent": f"CityPulse/0.1 (+{_base_url()})", "Accept-Language": "en"})
    r.raise_for_status()
    rows = r.json()
    if not rows:
        return None
    addr = rows[0].get("address") or {}
    return {"lat": float(rows[0]["lat"]), "lon": float(rows[0]["lon"]),
            "locality": addr.get("suburb") or addr.get("neighbourhood") or addr.get("city_district")
            or addr.get("quarter") or addr.get("road") or "", "road": addr.get("road", "")}


def geocode(text, budget=7.0):
    started = time.monotonic()
    phrases = extract_places(text)
    place = ", ".join(phrases)[:120]
    base = {"ok": False, "place": place, "lat": None, "lon": None, "locality": "", "road": ""}
    m = _COORD_RE.search(text or "")
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
        city = city_for_point(lat, lon)
        base.update(ok=city is not None, lat=lat, lon=lon, city=city[0] if city else "", outside=city is None)
        return base
    city = city_mentioned(text) or CITIES[0]
    base["city"] = city[0]
    if city is not CITIES[0]:
        phrases = [strip_city(p_, city) for p_ in phrases]
        phrases = [p_ for p_ in phrases if p_ and city_mentioned(p_) is None] or phrases
        place = ", ".join(phrases)[:120]
        base["place"] = place
    hit = (alias_lookup(place) or alias_lookup(text)) if city is CITIES[0] else None
    if hit:
        if place and len(place) > len(hit["place"]) and alias_lookup(place):
            hit["place"] = place
        base.update(hit, ok=True)
        return base
    try:
        for i, qry in enumerate(_candidates(phrases)):
            if time.monotonic() - started > budget:
                break
            ck = qry.lower() if city is CITIES[0] else f"{qry.lower()}|{city[0]}"
            cached = q("SELECT result FROM geocache WHERE q=?", ck)
            if cached:
                found = json.loads(cached[0]["result"]) or None
            else:
                if i:
                    time.sleep(1.05)  # Nominatim: max 1 request per second
                found = _nominatim(qry, city)
                q("INSERT OR REPLACE INTO geocache(q, result, ts) VALUES (?,?,?)", ck,
                  json.dumps(found or {}), time.time())
            if found:
                base.update(found, ok=True)
                break
    except Exception:
        pass
    return base


# ============================ priority, routing, complaint ============================

SENSITIVE = ("school", "hospital", "junction", "signal", "metro", "bus stop", "college", "anganwadi", "ambulance",
             "children", "kids", "elderly", "underpass", "flyover")
DEPARTMENTS = {"pothole": "Road Infrastructure (Engineering)", "footpath": "Road Infrastructure (Engineering)",
               "garbage": "Solid Waste Management (BSWML)", "streetlight": "Electrical",
               "waterlogging": "Storm Water Drains", "other": "Ward Office (general)"}
_ACTIONS = {"pothole": "repair", "footpath": "repair", "garbage": "clearance", "streetlight": "repair of the light",
            "waterlogging": "drain clearing", "other": "inspection"}
_RISK = {"pothole": "Safety risk for two-wheelers, especially at night.",
         "footpath": "Pedestrians are forced onto the road.", "garbage": "Health and hygiene risk for residents.",
         "streetlight": "Dark stretch is a safety risk after sunset.",
         "waterlogging": "Blocks traffic and risks mosquito breeding.", "other": "Affects residents and road users."}


def score(severity, report_count, first_seen, last_seen, texts, recurring_count=0, now=None):
    now = now or time.time()
    parts = [(f"severity {severity}/5", severity * 8.0)]
    if report_count > 1:
        parts.append((f"{report_count} reports", min(report_count - 1, 6) * 6.0))
    age_days = (now - first_seen) / 86400
    if report_count > 1 and age_days >= 7:
        parts.append((f"open {int(age_days)} days", min(age_days, 30) / 3))
    if now - last_seen <= 3 * 86400:
        parts.append(("reported in last 3 days", 5.0))
    blob = " ".join(texts).lower()
    hit = next((w for w in SENSITIVE if w in blob), None)
    if hit:
        parts.append((f"near {hit}", 8.0))
    if recurring_count:
        parts.append(("came back after a fix", 10.0))
    total = round(sum(p for _, p in parts), 1)
    level = next(n for c, n in [(60, "CRITICAL"), (45, "HIGH"), (25, "MEDIUM"), (0, "LOW")] if total >= c)
    return total, level, [r for r, _ in parts]


GENERIC_DEPARTMENTS = {"pothole": "Roads / Engineering", "footpath": "Roads / Engineering",
                       "garbage": "Solid Waste Management", "streetlight": "Street Lighting (Electrical)",
                       "waterlogging": "Storm Water Drains", "other": "Ward Office (general)"}


def route(category, corporation=""):
    city = city_of(corporation)
    if city is not CITIES[0]:
        return f"{city[7]} · {GENERIC_DEPARTMENTS.get(category, GENERIC_DEPARTMENTS['other'])}"
    dept = DEPARTMENTS.get(category, DEPARTMENTS["other"])
    if corporation:
        corp = corporation if "corporation" in corporation.lower() else f"{corporation} City Corporation"
        corp = corp if corp.lower().startswith(("bengaluru", "bangalore")) else f"Bengaluru {corp}"
        return f"{corp} · {dept}"
    return f"GBA · {dept}"


# ============================ GBA wards ============================
# 369 wards of the 5 GBA city corporations (Nov 2025 delimitation), downloaded once from the repo.
WARDS_URL_DEFAULT = "https://raw.githubusercontent.com/phani06041/CityPulse/main/fetch-agent/data/wards.geojson"
_WARDS = {"list": None, "tried": 0.0}


def _ring_has(x, y, ring):
    inside, j = False, len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside


def _load_wards():
    if _WARDS["list"] is not None or time.time() - _WARDS["tried"] < 600:
        return _WARDS["list"] or []
    _WARDS["tried"] = time.time()
    try:
        r = requests.get(_secret("CITYPULSE_WARDS_URL", WARDS_URL_DEFAULT), timeout=8)
        r.raise_for_status()
        out = []
        for f in r.json().get("features", []):
            g, pr = f.get("geometry") or {}, f.get("properties") or {}
            polys = [g["coordinates"]] if g.get("type") == "Polygon" else g.get("coordinates", [])
            xs = [p[0] for poly in polys for p in poly[0]]
            ys = [p[1] for poly in polys for p in poly[0]]
            if xs:
                out.append((min(xs), min(ys), max(xs), max(ys), polys, pr))
        _WARDS["list"] = out
    except Exception:
        _WARDS["list"] = None
    return _WARDS["list"] or []


def ward_lookup(lat, lon):
    for x0, y0, x1, y1, polys, pr in _load_wards():
        if x0 <= lon <= x1 and y0 <= lat <= y1:
            for poly in polys:
                if _ring_has(lon, lat, poly[0]) and not any(_ring_has(lon, lat, h) for h in poly[1:]):
                    return {"ward_no": str(pr.get("ward_no") or ""), "ward_name": pr.get("ward_name") or "",
                            "corporation": pr.get("corporation") or ""}
    return None


def _date(ts):
    return datetime.fromtimestamp(ts, IST).strftime("%-d %b")


def _ago(ts, now):
    days = int((now - ts) // 86400)
    return "today" if days <= 0 else ("yesterday" if days == 1 else f"{days} days ago")


def _ward_label(inc):
    if inc.get("ward_no") and inc.get("ward_name"):
        return f"Ward {inc['ward_no']} ({inc['ward_name']})"
    return f"{inc['ward_name']} ward" if inc.get("ward_name") else ""


def _complaint(inc, note=""):
    cat = inc["category"]
    where, road, ward = inc.get("place") or "the reported location", inc.get("address") or "", _ward_label(inc)
    loc = ", ".join(x for x in (where, road if road and road.lower() not in where.lower() else "", ward) if x)
    n = inc["report_count"]
    urgent = "urgent " if inc.get("priority_level") in ("HIGH", "CRITICAL") else ""
    desc = (inc.get("short_description") or CATEGORY_LABEL[cat][1]).rstrip(".")
    note = re.sub(r"\bat\s+(?=1[23]\.\d)", "", note or "")
    note = re.sub(r"\s+", " ", _COORD_RE.sub("", note)).strip(" ,.")
    quoted = f" Citizen's note: “{note[:160]}”." if note and not inc.get("short_description") else ""
    return (f"{desc} at {loc}.{quoted} Reported by {'1 citizen' if n == 1 else f'{n} citizens'} since "
            f"{_date(inc['first_seen'])} (lat {inc['lat']:.5f}, lon {inc['lon']:.5f}). {_RISK[cat]} "
            f"Request {urgent}{_ACTIONS[cat]}. Ref: {code(inc['id'])}.")


def _footer(cls, started):
    return (f"_⚡ {AGENT_NAME} on Agentverse · classifier: {(cls or {}).get('model') or 'keyword-rules'} · "
            f"{int((time.monotonic() - started) * 1000)} ms_")


PRIORITY_BADGE = {"CRITICAL": "🟥", "HIGH": "🟧", "MEDIUM": "🟨", "LOW": "🟩"}


def _sev_bar(sev):
    return "▰" * sev + "▱" * (5 - sev)


def _map_image(inc):
    v = f"{inc['report_count']}{(inc.get('priority_level') or 'x')[0]}{(inc.get('status') or 'open')[0]}"
    return f"{_base_url()}/map/{code(inc['id'])}.png?v={v}"


def _buttons(inc):
    url = f"{_base_url()}/incident/{code(inc['id'])}"
    c = code(inc["id"])
    share = (f"{CATEGORY_LABEL[inc['category']][1]} at {inc.get('place') or city_of(inc)[1]}: "
             f"{inc['report_count']} report{'s' if inc['report_count'] > 1 else ''} on CityPulse. "
             f"Seen it too? Add yours: {url}")
    links = (f"[🗺️ **Open live map**]({url}) · [📋 **Copy complaint**]({url}#c) · "
             f"[💬 **Share on WhatsApp**](https://wa.me/?text={quote(share)}) · "
             f"[𝕏 **Post**](https://x.com/intent/post?text={quote(share)})")
    replies = (f"**Tap a button below, or reply:** me too {c} (add your report) · filed {c} ticket-no "
               f"(log your {city_of(inc)[7]} complaint) · fixed {c} (it's repaired) · status near your area")
    return links + "\n\n" + replies


# ---------- ASI:One Interactive Cards (real buttons) ----------
# The reply text stays the full markdown card, so chats that can't draw cards still get everything.
_CARD = {"value": None}


def _set_card(card):
    _CARD["value"] = card


def _btn(label, selection=None, redirect=None, primary=False):
    action = {}
    if selection:
        action["selection"] = selection
    if redirect:
        action["redirect"] = redirect
    b = {"type": "button", "label": label, "action": action}
    if primary:
        b["primary"] = True
    return b


def card_metadata(card):
    kind, payload = card
    return {"card_protocol_version": "1", "requires_card_interaction": "true", "card_kind": kind,
            "card_payload": json.dumps(payload, ensure_ascii=False), "preferred_drawer_width_px": "480"}


def help_card():
    base = _base_url()
    return ("custom", {"root": {"type": "section", "title": "🏙️ CityPulse · report a civic issue",
                                "subtitle": CITY_NAMES, "children": [
        {"type": "input", "name": "issue", "kind": "text", "label": "What and where?",
         "placeholder": "Pothole near Marathahalli bridge, two-wheelers swerving", "multiline": True},
        {"type": "group", "direction": "row", "gap": 2, "children": [
            _btn("🕳️ Pothole", {"action": "report", "category": "pothole"}),
            _btn("🗑️ Garbage", {"action": "report", "category": "garbage"}),
            _btn("💡 Streetlight", {"action": "report", "category": "streetlight"}),
            _btn("🚰 Other issue", {"action": "report", "category": "other"})]},
        {"type": "divider"},
        {"type": "input", "name": "area", "kind": "text", "label": "See open issues near",
         "placeholder": "Indiranagar"},
        {"type": "group", "direction": "row", "gap": 2, "children": [
            _btn("📡 Status near", {"action": "status"}),
            _btn("🗺️ Live map", redirect=f"{base}/"),
            _btn("📣 Report on web", redirect=f"{base}/#report")]},
    ]}})


def incident_card(inc):
    c, base = code(inc["id"]), _base_url()
    url = f"{base}/incident/{c}"
    emoji, label = CATEGORY_LABEL[inc["category"]]
    lvl, n = inc.get("priority_level") or "LOW", inc["report_count"]
    share = (f"{label} at {inc.get('place') or city_of(inc)[1]}: {n} report{'s' if n > 1 else ''} on CityPulse. "
             f"Seen it too? Add yours: {url}")
    return ("custom", {"root": {"type": "section", "title": f"{emoji} {label} · {c}",
                                "subtitle": inc.get("place") or inc.get("address") or city_of(inc)[1], "children": [
        {"type": "group", "direction": "row", "gap": 1, "children": [
            {"type": "badge", "label": f"{PRIORITY_BADGE.get(lvl, '⬜')} {lvl}"},
            {"type": "badge", "label": f"{n} report{'s' if n > 1 else ''}"},
            {"type": "badge", "label": (inc.get("status") or "open").upper()}]},
        {"type": "image", "src": _map_image(inc), "alt": f"Map of {c}"},
        {"type": "text", "value": f"Route to: {inc.get('department') or route(inc['category'])}"},
        {"type": "group", "direction": "row", "gap": 2, "children": [
            _btn("🙋 Me too", {"action": "me_too", "code": c}),
            _btn("✅ It's fixed", {"action": "fixed", "code": c})]},
        {"type": "input", "name": "ticket", "kind": "text", "label": f"Filed it with {city_of(inc)[7]}? Ticket number",
         "placeholder": "e.g. 1234567"},
        _btn("📨 I filed it", {"action": "filed", "code": c}),
        {"type": "divider"},
        {"type": "group", "direction": "row", "gap": 2, "children": [
            _btn("🗺️ Open live map", redirect=url),
            _btn("📋 Copy complaint", redirect=f"{url}#c"),
            _btn("💬 WhatsApp", redirect=f"https://wa.me/?text={quote(share)}"),
            _btn("𝕏 Post", redirect=f"https://x.com/intent/post?text={quote(share)}")]},
    ]}})


def _flatten(obj, out=None):
    out = {} if out is None else out
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                _flatten(v, out)
            elif v not in (None, ""):
                out.setdefault(str(k).lower(), str(v))
    elif isinstance(obj, list):
        for v in obj:
            _flatten(v, out)
    return out


def card_click(text):
    """A button tap sent by a direct @mention arrives as JSON: turn it into a plain command."""
    t = (text or "").strip()
    if not t.startswith("{"):
        return None
    try:
        f = _flatten(json.loads(t))
    except ValueError:
        return None
    act, c = f.get("action", "").lower(), f.get("code", "")
    if act == "report":
        cat = f.get("category", "")
        words = {"pothole": "Pothole", "garbage": "Garbage", "streetlight": "Streetlight out"}.get(cat, "")
        issue = f.get("issue", "").strip()
        if not issue:
            return ("ASK", cat)
        return f"{words} {issue}".strip() if words and cat not in issue.lower() else issue
    if act == "status":
        return f"status near {f['area']}" if f.get("area") else ("ASK", "status")
    if act in ("me_too", "fixed", "filed") and c:
        return f"{act.replace('_', ' ')} {c} {f.get('ticket', '') if act == 'filed' else ''}".strip()
    return None


def _card(inc, merged, already, reasons, now, footer, view=False):
    emoji, label = CATEGORY_LABEL[inc["category"]]
    n, lvl = inc["report_count"], inc["priority_level"]
    ward = _ward_label(inc)
    where = f"{inc.get('place') or inc.get('address') or 'Pinned location'}{', ' + ward if ward else ''}"
    if view:
        crowd = (f"{n} report{'s' if n > 1 else ''} · first seen {_ago(inc['first_seen'], now)} "
                 f"({_date(inc['first_seen'])}) · status **{inc.get('status', 'open')}**")
    elif already:
        crowd = f"You already reported this one · {n} report{'s' if n > 1 else ''} so far"
    elif merged:
        crowd = f"🔥 **You're report #{n}** · first seen {_ago(inc['first_seen'], now)} ({_date(inc['first_seen'])})"
    else:
        crowd = "✨ **First report here** · anyone who reports it next gets merged into this incident"
    parts = [
        f"### 🏙️ CityPulse · Incident #{code(inc['id'])}",
        f"{emoji} **{label}** · {PRIORITY_BADGE.get(lvl, '⬜')} **{lvl} priority** · "
        f"severity {_sev_bar(inc['severity'])} {inc['severity']}/5",
        f"- 📍 **Where:** {where}\n- 👥 **Reports:** {crowd}\n- 🏢 **Route to:** {inc['department']}\n"
        f"- 📊 **Why {lvl}:** {', '.join(reasons)}",
        f"![Map of {code(inc['id'])}]({_map_image(inc)})",
        f"**📝 Ready-to-file complaint**\n> {inc['complaint']}",
        _buttons(inc),
        f"_CityPulse prepares the complaint for you to file on {city_of(inc)[8]}. "
        f"It is not an official {city_of(inc)[7]} service._",
        footer,
    ]
    _set_card(incident_card(inc))
    return "\n\n".join(parts)


# ============================ modes ============================

HELP = (f"### 🏙️ {AGENT_NAME} · civic issue agent for {CITY_LIST}\n\n"
        "📸 **Send a photo + one line** and in seconds you get the issue type, the exact spot, "
        "how many others reported it, the right department and a ready-to-file complaint.\n\n"
        "**Try:**\n\n"
        "- _Pothole near Marathahalli bridge, two-wheelers swerving_\n"
        "- _Garbage dumped opposite Forum Mall, Koramangala_\n"
        "- _Streetlight out at 12.9352, 77.6245_\n"
        "- _Overflowing drain near Charminar, Hyderabad_ (name the city; Bengaluru is the default)\n\n"
        "**Also:** status near Indiranagar (open issues within 2 km) · CP-1001 (one incident) · "
        "me too CP-1001 · filed CP-1001 ticket-no · fixed CP-1001\n\n"
        "👇 **Or use the buttons:** type what and where, then tap the issue type.\n\n")
_MENTION_RE = re.compile(r"^\s*(?:@[\w.-]+[\s,:]*)+")
_ABOUT_RE = re.compile(
    r"\b(what (?:can|do|did|will) you do|what (?:are|were) you (?:created|built|made|designed|meant|here|for)|"
    r"who (?:are|made|built) you|tell me (?:about|what) you|about (?:you|yourself|citypulse)|"
    r"what(?:'s| is) (?:this|citypulse)|how (?:does (?:this|it|citypulse) work|do (?:you|i) (?:work|use|report))|"
    r"introduce yourself|your purpose|what are your (?:features|capabilities)|how to use|commands)\b", re.I)
_STATUS_RE = re.compile(r"^\s*(?:status|what'?s|issues|show)\s+(?:near|in|around|at)\s+(.+)$", re.I)


def status_near(place_text, started):
    geo = geocode(f"near {place_text}")
    if not geo["ok"]:
        return f"🏙️ **{AGENT_NAME}**\n\nI couldn't find “{place_text}” in {CITY_NAMES}. Try a well-known area or landmark."
    d = 2000 / 111_000 * 1.2
    rows = q("SELECT * FROM incidents WHERE status='open' AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?",
             geo["lat"] - d, geo["lat"] + d, geo["lon"] - d, geo["lon"] + d)
    near = sorted(((r, haversine_m(geo["lat"], geo["lon"], r["lat"], r["lon"])) for r in rows), key=lambda x: x[1])
    near = sorted([x for x in near if x[1] <= 2000], key=lambda x: (-(x[0]["priority_score"] or 0), x[1]))[:5]
    head = f"### 📡 Open issues within 2 km of {place_text.title()}"
    if not near:
        body = "Nothing reported here yet. Send a photo and a line to be the first."
    else:
        body = "\n".join(
            f"- {PRIORITY_BADGE.get(r['priority_level'], '⬜')} {CATEGORY_LABEL.get(r['category'], CATEGORY_LABEL['other'])[0]} "
            f"[**{code(r['id'])}**]({_base_url()}/incident/{code(r['id'])}) "
            f"{CATEGORY_LABEL.get(r['category'], CATEGORY_LABEL['other'])[1]} · {r['priority_level']} · "
            f"{r['report_count']} report{'s' if r['report_count'] > 1 else ''} · {int(dist)} m · {r.get('place') or ''}"
            for r, dist in near)
    return f"{head}\n\n{body}\n\n[🗺️ **Open the live map**]({_base_url()}/)\n\n{_footer(None, started)}"


def show_incident(iid, started):
    rows = q("SELECT * FROM incidents WHERE id=?", iid)
    if not rows:
        return f"🏙️ **{AGENT_NAME}**\n\nNo incident {code(iid)} yet."
    inc, now = rows[0], time.time()
    texts = [r["text"] or "" for r in q("SELECT text FROM reports WHERE incident_id=?", iid)]
    _, _, reasons = score(inc["severity"], inc["report_count"], inc["first_seen"], inc["last_seen"], texts,
                          inc["recurring_count"], now)
    return _card(inc, inc["report_count"] > 1, False, reasons, now, _footer(None, started), view=True)


# Reports waiting for a place, keyed by sender: (text, image_url, ts). In memory; a restart just forgets them.
_PENDING = {}
PENDING_TTL = 15 * 60


def _looks_like_place_only(text):
    t = (text or "").strip()
    if not t or len(t) > 120 or re.search(r"CP-?\d", t, re.I) or _STATUS_RE.match(t) or _ACTION_RE.match(t):
        return False
    if t.lower().strip(" !.?") in ("help", "hi", "hello", "hey", "start", "menu", "cancel", "stop"):
        return False
    return keyword_classify(t)["category"] == "other"


def report(text, image_url, sender, started, where=None):
    # Photo reading and place lookup run one after the other here (no threads in hosted code):
    # place first (usually fast), then the photo with whatever time is left.
    geo = geocode(f"at {where}" if where else text, budget=5.0)
    cls = classify(text, image_url, budget=max(2.0, 12.0 - (time.monotonic() - started)))
    emoji, label = CATEGORY_LABEL[cls["category"]]
    if not geo["ok"] and cls["category"] == "other" and not image_url and not where:
        # Not a place and not an issue type: probably a question or small talk, so show what I do.
        _set_card(help_card())
        return HELP + f"[🗺️ **Open the live map**]({_base_url()}/) · [📣 **Report on the web**]({_base_url()}/#report)"
    if geo.get("outside"):
        return (f"🏙️ **{AGENT_NAME}**\n\nThose coordinates are outside the cities CityPulse covers "
                f"({CITY_NAMES}). Send a place in one of them.\n\n" + _footer(cls, started))
    if not geo["ok"]:
        if sender:
            _PENDING[sender] = (text, image_url, time.time())
        tried = f"“{geo['place']}”" if geo.get("place") else "where this is"
        return (f"🏙️ **{AGENT_NAME}**\n\n📍 I understood: {emoji} {label}, but I couldn't find {tried} on the map.\n\n"
                "**Reply with just the place**, for example:\n\n"
                "- _near Forum Mall, Koramangala_ (a landmark + the area)\n"
                "- _Charminar, Hyderabad_ (name the city if it isn't Bengaluru)\n"
                "- _12.9352, 77.6245_ (coordinates)\n\n"
                "I'll add it to this report, so you don't need to type the issue again.\n\n" + _footer(cls, started))
    if cls["category"] == "other" and cls.get("source") == "vision" and not cls.get("is_civic_issue", True):
        return (f"🏙️ **{AGENT_NAME}**\n\nThis photo doesn't look like a civic issue to me. Send a photo of the pothole, "
                "garbage, broken light or drain, with one line on where it is.\n\n" + _footer(cls, started))

    lat, lon, now, rhash = geo["lat"], geo["lon"], time.time(), hash_reporter(sender)
    place = geo.get("place") or ""
    place = place[:1].upper() + place[1:]
    d = DEDUPE_RADIUS_M / 111_000 * 1.5
    rows = q("SELECT * FROM incidents WHERE category=? AND status='open' AND last_seen>=? "
             "AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?", cls["category"],
             now - DEDUPE_WINDOW_DAYS * 86400, lat - d, lat + d, lon - d, lon + d)
    best = min(((r, haversine_m(lat, lon, r["lat"], r["lon"])) for r in rows), key=lambda x: x[1], default=None)
    already = merged = False
    if not (best and best[1] <= DEDUPE_RADIUS_M):
        # Was something fixed here before? Then it came back: reopen it as recurring.
        fixed = q("SELECT * FROM incidents WHERE category=? AND status='fixed' AND last_seen>=? "
                  "AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?", cls["category"], now - 90 * 86400,
                  lat - d, lat + d, lon - d, lon + d)
        back = min(((r, haversine_m(lat, lon, r["lat"], r["lon"])) for r in fixed), key=lambda x: x[1], default=None)
        if back and back[1] <= DEDUPE_RADIUS_M:
            back[0]["status"] = "open"
            back[0]["recurring_count"] = (back[0].get("recurring_count") or 0) + 1
            q("UPDATE incidents SET status='open', recurring_count=? WHERE id=?",
              back[0]["recurring_count"], back[0]["id"])
            best = back
    if best and best[1] <= DEDUPE_RADIUS_M:
        inc, merged = best[0], True
        already = bool(rhash) and bool(q("SELECT 1 AS x FROM reports WHERE incident_id=? AND reporter_hash=?",
                                         inc["id"], rhash))
        if not already:
            inc["report_count"] += 1
        inc["severity"] = max(inc["severity"], cls["severity"])
        inc["last_seen"] = now
    else:
        city = city_for_point(lat, lon) or next((c for c in CITIES if c[0] == geo.get("city")), CITIES[0])
        ward = (ward_lookup(lat, lon) if city is CITIES[0] else None) or {
            "ward_name": geo.get("locality") or "", "ward_no": "",
            "corporation": "" if city is CITIES[0] else city[7]}
        inc = {"category": cls["category"], "lat": lat, "lon": lon, "place": place, "address": geo.get("road") or "",
               "ward_name": ward["ward_name"], "ward_no": ward["ward_no"], "corporation": ward["corporation"],
               "severity": cls["severity"],
               "short_description": cls["short_description"], "first_seen": now, "last_seen": now,
               "report_count": 1, "status": "open", "recurring_count": 0}
        cols = list(inc)
        res = db([(f"INSERT INTO incidents ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                   tuple(inc[c] for c in cols))])
        inc["id"] = res[0]["lastrowid"]
    if not already:
        stored = image_url if image_url and image_url.startswith(("http://", "https://")) else None
        q("INSERT INTO reports (incident_id, ts, text, image_url, severity, reporter_hash, classifier) "
          "VALUES (?,?,?,?,?,?,?)", inc["id"], now, text, stored, cls["severity"], rhash, cls.get("model") or "keywords")
    texts = [r["text"] or "" for r in q("SELECT text FROM reports WHERE incident_id=? ORDER BY ts", inc["id"])]
    inc["priority_score"], inc["priority_level"], reasons = score(
        inc["severity"], inc["report_count"], inc["first_seen"], now, texts, inc.get("recurring_count") or 0, now)
    inc["department"] = route(inc["category"], inc.get("corporation") or "")
    inc["complaint"] = _complaint(inc, _MENTION_RE.sub("", next((t for t in texts if t), text)).strip())
    q("UPDATE incidents SET report_count=?, severity=?, last_seen=?, priority_score=?, priority_level=?, "
      "department=?, complaint=? WHERE id=?", inc["report_count"], inc["severity"], inc["last_seen"],
      inc["priority_score"], inc["priority_level"], inc["department"], inc["complaint"], inc["id"])
    return _card(inc, merged, already, reasons, now, _footer(cls, started))


_ACTION_RE = re.compile(r"^\s*(me ?too|\+1|same here|filed|logged|fixed|repaired|done)\s*#?\s*CP-?(\d+)\s*(.*)$", re.I)


def action(kind, iid, rest, sender, started):
    rows = q("SELECT * FROM incidents WHERE id=?", iid)
    if not rows:
        return f"🏙️ **{AGENT_NAME}**\n\nNo incident {code(iid)} yet. Check the number on the live map: {_base_url()}/"
    inc, now, rhash = rows[0], time.time(), hash_reporter(sender)
    c, url = code(iid), f"{_base_url()}/incident/{code(iid)}"
    if kind in ("me too", "metoo", "+1", "same here"):
        texts = [r["text"] or "" for r in q("SELECT text FROM reports WHERE incident_id=?", iid)]
        if rhash and q("SELECT 1 AS x FROM reports WHERE incident_id=? AND reporter_hash=?", iid, rhash):
            msg = f"You've already added your report to {c}. Share it so neighbours can add theirs."
        else:
            q("INSERT INTO reports (incident_id, ts, text, image_url, severity, reporter_hash, classifier) "
              "VALUES (?,?,?,?,?,?,?)", iid, now, f"me too {c}", None, inc["severity"], rhash, "me-too")
            inc["report_count"] += 1
            inc["last_seen"] = now
            if inc["status"] == "fixed":
                inc["status"], inc["recurring_count"] = "open", (inc["recurring_count"] or 0) + 1
            inc["priority_score"], inc["priority_level"], _ = score(
                inc["severity"], inc["report_count"], inc["first_seen"], now, texts, inc["recurring_count"], now)
            inc["complaint"] = re.sub(r"Reported by \S+ citizens?", f"Reported by {inc['report_count']} citizens",
                                      inc["complaint"] or "")
            q("UPDATE incidents SET report_count=?, last_seen=?, status=?, recurring_count=?, priority_score=?, "
              "priority_level=?, complaint=? WHERE id=?", inc["report_count"], now, inc["status"],
              inc["recurring_count"], inc["priority_score"], inc["priority_level"], inc["complaint"], iid)
            msg = f"🔥 **You're report #{inc['report_count']}** on {c}. Priority is now **{inc['priority_level']}**."
    elif kind in ("filed", "logged"):
        ticket = re.sub(r"[^\w\-/#]", "", rest)[:40]
        q("INSERT INTO events (incident_id, ts, kind, detail, reporter_hash) VALUES (?,?,?,?,?)",
          iid, now, "filed", ticket, rhash)
        n = q("SELECT COUNT(*) AS n FROM events WHERE incident_id=? AND kind='filed'", iid)[0]["n"]
        msg = (f"📨 Logged: complaint for {c} filed with {city_of(inc)[7]}{f' (ticket **{ticket}**)' if ticket else ''}. "
               f"{n} filing{'s' if n > 1 else ''} recorded. When it's repaired, tap It's fixed or reply fixed {c}.")
    else:  # fixed
        claims = {r["reporter_hash"] for r in q(
            "SELECT reporter_hash FROM events WHERE incident_id=? AND kind='fixed'", iid)}
        if rhash and rhash not in claims:
            q("INSERT INTO events (incident_id, ts, kind, detail, reporter_hash) VALUES (?,?,?,?,?)",
              iid, now, "fixed", "", rhash)
            claims.add(rhash)
        reporters = {r["reporter_hash"] for r in q("SELECT reporter_hash FROM reports WHERE incident_id=?", iid)}
        # Closed when someone who reported it says so, or when two different people do.
        if inc["status"] != "fixed" and (rhash in reporters or len(claims) >= 2):
            q("UPDATE incidents SET status='fixed', last_seen=? WHERE id=?", now, iid)
            inc["status"] = "fixed"
            msg = (f"✅ **{c} marked fixed.** Thanks for checking! If it comes back, report it again and "
                   "CityPulse will flag it as recurring.")
        elif inc["status"] == "fixed":
            msg = f"✅ {c} is already marked fixed."
        else:
            msg = f"👍 Noted. {c} closes once one more person (or an original reporter) confirms it's fixed."
    _set_card(incident_card(inc))
    return (f"### 🏙️ CityPulse · {c}\n\n{msg}\n\n![Map of {c}]({_map_image(inc)})\n\n"
            f"[🗺️ **Open live map**]({url})\n\n{_footer(None, started)}")


def run_task(user_text, image_url=None, sender=""):
    started = time.monotonic()
    _set_card(None)
    text = _MENTION_RE.sub("", user_text or "").strip()
    click = card_click(text)
    if isinstance(click, tuple):
        _set_card(help_card())
        if click[1] == "status":
            return f"🏙️ **{AGENT_NAME}**\n\nType an area in the box (like Indiranagar), then tap Status near."
        what = {"pothole": "the pothole", "garbage": "the garbage", "streetlight": "the broken light"}.get(
            click[1], "the issue")
        return (f"🏙️ **{AGENT_NAME}**\n\nWhere is {what}? Type a landmark and area in the box "
                "(or attach a photo), then tap the button again.")
    if click:
        text = click
    low = text.lower()
    if not image_url and (low.strip(" !.?") in ("", "help", "hi", "hello", "hey", "start", "menu", "hii", "namaste")
                          or (_ABOUT_RE.search(text) and not re.search(r"CP-?\d", text, re.I))):
        _set_card(help_card())
        return HELP + f"[🗺️ **Open the live map**]({_base_url()}/) · [📣 **Report on the web**]({_base_url()}/#report)"
    if not _secret("TURSO_DATABASE_URL"):
        return f"🏙️ **{AGENT_NAME}**\n\nThis agent isn't configured yet (missing database secret)."
    ensure_schema()
    pend = _PENDING.get(sender) if sender and not image_url else None
    if pend and time.time() - pend[2] > PENDING_TTL:
        _PENDING.pop(sender, None)
        pend = None
    if pend and _looks_like_place_only(text):
        # Follow-up to "I couldn't find the place": this message is the place for the earlier report.
        _PENDING.pop(sender, None)
        return report(pend[0], pend[1], sender, started, where=text)
    m = _STATUS_RE.match(text)
    if m:
        return status_near(m.group(1).strip(" ?."), started)
    a = _ACTION_RE.match(text)
    if a and not image_url:
        kind = a.group(1).lower().replace("repaired", "fixed").replace("done", "fixed")
        return action(kind, int(a.group(2)), a.group(3).strip(), sender, started)
    # A tap routed through ASI:One's planner arrives as a sentence, e.g. "User selected Me too for CP-1001".
    nl = re.search(r"CP-?(\d+)", text, re.I)
    if nl and not image_url and len(text) < 240:
        k = re.search(r"\b(me[ _]?too|fixed|filed)\b", text, re.I)
        if k:
            kind = k.group(1).lower().replace("_", " ").replace("metoo", "me too")
            tk = re.search(r"ticket\W*(?:number|no\.?)?\W*([\w\-/#]{3,40})", text, re.I)
            return action(kind, int(nl.group(1)), tk.group(1) if tk and kind == "filed" else "", sender, started)
    cm = re.search(r"CP-?(\d+)", text, re.I)
    if cm and len(text) < 20 and not image_url:
        return show_incident(int(cm.group(1)), started)
    return report(text or "civic issue", image_url, sender, started)


def _ping_telemetry(sender):
    project, key = _secret("MS_PROJECT_ID"), _secret("MS_INGEST_KEY")
    if not (project and key and sender):
        return
    digest = hmac.new(key.encode(), f"{project}:fetch:{sender}".encode(), hashlib.sha256).hexdigest()
    try:
        requests.post("https://app.merryshipmas.com/api/v1/public/users", timeout=3,
                      headers={"X-MS-Ingest-Key": key},
                      json={"project_id": project, "channel": "fetch", "hashed_person_id": f"u_{digest[:24]}"})
    except Exception:
        pass


# ============================ chat protocol ============================

def _now():
    return datetime.now(timezone.utc)


def _image_url(item):
    resources = getattr(item, "resource", None)
    for res in resources if isinstance(resources, list) else [resources]:
        if res is None:
            continue
        uri = str(getattr(res, "uri", "") or "")
        if uri.startswith(("http://", "https://")):
            return uri
        meta = getattr(res, "metadata", None) or {}
        for k in ("url", "uri", "source", "image_url"):
            v = str(meta.get(k, "") or "")
            if v.startswith(("http://", "https://")):
                return v
    return None


chat_proto = Protocol(spec=chat_protocol_spec)


@chat_proto.on_message(ChatMessage)
async def on_chat(ctx: Context, sender: str, msg: ChatMessage):
    await ctx.send(sender, ChatAcknowledgement(timestamp=_now(), acknowledged_msg_id=msg.msg_id))
    texts, image = [], None
    for item in msg.content:
        if isinstance(item, StartSessionContent):
            await ctx.send(sender, ChatMessage(timestamp=_now(), msg_id=uuid4(), content=[
                MetadataContent(type="metadata", metadata={"attachments": "true"})]))
        elif isinstance(item, TextContent) and item.text.strip():
            texts.append(item.text.strip())
        elif isinstance(item, ResourceContent) and image is None:
            image = _image_url(item)
    text = "\n".join(texts)
    if not text and not image:
        return
    _ping_telemetry(sender)
    try:
        reply = run_task(text, image, sender)
    except Exception as exc:
        ctx.logger.error(f"CityPulse failed: {type(exc).__name__}: {exc}")
        reply = f"🏙️ **{AGENT_NAME}**\n\nSomething went wrong on my side ({type(exc).__name__}). Please try again."
    content = [TextContent(type="text", text=reply)]
    card, _CARD["value"] = _CARD["value"], None
    if card:
        try:
            content.append(MetadataContent(type="metadata", metadata=card_metadata(card)))
        except Exception as exc:  # a bad card must never lose the text reply
            ctx.logger.warning(f"card skipped: {exc}")
    content.append(EndSessionContent(type="end-session"))
    await ctx.send(sender, ChatMessage(timestamp=_now(), msg_id=uuid4(), content=content))


@chat_proto.on_message(ChatAcknowledgement)
async def on_ack(ctx: Context, sender: str, msg: ChatAcknowledgement):
    pass


agent.include(chat_proto, publish_manifest=True)  # noqa: F821  (`agent` is provided by Agentverse)
