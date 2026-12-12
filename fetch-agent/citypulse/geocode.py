"""Place extraction + OpenStreetMap Nominatim geocoding, biased to Bengaluru.

Nominatim usage policy: real User-Agent, at most 1 request per second, cache results.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time

import httpx

from . import config, store

LOG = logging.getLogger("citypulse.geocode")

_PLACE_RE = re.compile(
    r"\b(?:near|at|in|on|opposite|opp\.?|behind|outside|beside|next to|in front of|around|by)\s+"
    r"(?:the\s+)?(.+?)(?=[.;!?\n]| - | and | where | which |$)",
    re.I,
)
_COORD_RE = re.compile(r"(1[23]\.\d{3,})\s*,\s*(77\.\d{3,})")
# Words that help a human but often make Nominatim miss.
_LANDMARK_WORDS = re.compile(
    r"\b(bridge|flyover|signal|junction|circle|cross|main|stop|bus stop|metro station|metro|"
    r"underpass|gate|corner|area|layout|stage|phase|block)\b",
    re.I,
)
_ISSUE_WORDS = re.compile(
    r"\b(pothole|potholes|garbage|trash|waste|streetlight|street light|light|water|logging|"
    r"footpath|huge|big|large|deep|dangerous|there is|there's|a|an|the|is|are|see|photo|pic|picture|image|attached)\b",
    re.I,
)

# Famous Bengaluru landmarks that Nominatim gets wrong or misses. Checked first.
# (match words, canonical name, lat, lon, locality)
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


def alias_lookup(text: str) -> dict | None:
    low = " " + re.sub(r"[^a-z0-9]+", " ", (text or "").lower()) + " "
    for words, name, lat, lon, loc in _ALIASES:
        if any(f" {w} " in low for w in words):
            return {"lat": lat, "lon": lon, "display_name": name, "locality": loc, "road": "", "place": name}
    return None


_lock = asyncio.Lock()
_last_call = 0.0


def extract_place(text: str) -> str:
    """Best guess at the place part of a one-line report."""
    t = (text or "").strip()
    m = _PLACE_RE.search(t)
    if m:
        found = m.group(1)
        # "on Outer Ring Road near Bellandur flyover" → the landmark after the last near/at.
        inner = list(_PLACE_RE.finditer(found))
        if inner:
            found = inner[-1].group(1)
        segs = [x.strip(" .'\"") for x in found.split(",") if x.strip()]
        place = segs[0] if segs else ""
        # Keep a short area name after the comma ("Forum Mall, Koramangala"),
        # drop a trailing clause ("..., two-wheelers swerving").
        if len(segs) > 1 and _looks_like_area(segs[1]):
            place = f"{place}, {segs[1]}"
        return place[:120]
    # No preposition: strip issue words and hope the rest is a place.
    rest = _ISSUE_WORDS.sub(" ", t.split(",")[0])
    return re.sub(r"\s+", " ", rest).strip()[:120]


def _looks_like_area(seg: str) -> bool:
    words = seg.split()
    if not words or len(words) > 3:
        return False
    if any(w.lower().endswith(("ing", "ed")) for w in words):
        return False
    return not _ISSUE_WORDS.search(seg)


def extract_coords(text: str) -> tuple[float, float] | None:
    m = _COORD_RE.search(text or "")
    return (float(m.group(1)), float(m.group(2))) if m else None


def _candidates(place: str) -> list[str]:
    out: list[str] = []
    p = re.sub(r"\s+", " ", place).strip()
    if p:
        out.append(p)
        simpler = re.sub(r"\s+", " ", _LANDMARK_WORDS.sub(" ", p)).strip()
        if simpler and simpler.lower() != p.lower():
            out.append(simpler)
        if "," in p:
            out.append(p.split(",")[-1].strip())  # the area, e.g. "Koramangala"
        else:
            words = simpler.split() if simpler else []
            if len(words) > 1:
                out.append(words[0])  # e.g. "Marathahalli"
    seen, uniq = set(), []
    for c in out:
        if c.lower() not in seen:
            seen.add(c.lower())
            uniq.append(c)
    return uniq[:3]


async def _nominatim(query: str, client: httpx.AsyncClient) -> dict | None:
    global _last_call
    async with _lock:
        wait = 1.05 - (time.monotonic() - _last_call)
        if wait > 0:
            await asyncio.sleep(wait)
        _last_call = time.monotonic()
        r = await client.get(
            config.NOMINATIM_URL,
            params={
                "q": f"{query}, Bengaluru",
                "format": "jsonv2",
                "limit": 1,
                "addressdetails": 1,
                "countrycodes": "in",
                "viewbox": config.BLR_VIEWBOX,
                "bounded": 1,
            },
            headers={"User-Agent": config.NOMINATIM_UA, "Accept-Language": "en"},
        )
    r.raise_for_status()
    rows = r.json()
    if not rows:
        return None
    row = rows[0]
    addr = row.get("address") or {}
    return {
        "lat": float(row["lat"]),
        "lon": float(row["lon"]),
        "display_name": row.get("display_name", ""),
        "locality": addr.get("suburb") or addr.get("neighbourhood") or addr.get("city_district")
        or addr.get("quarter") or addr.get("road") or "",
        "road": addr.get("road", ""),
    }


async def geocode(text: str) -> dict:
    """Return {ok, lat, lon, place, display_name, locality, source, latency_ms}. Never raises."""
    started = time.perf_counter()
    place = extract_place(text)
    base = {"ok": False, "place": place, "lat": None, "lon": None, "display_name": "",
            "locality": "", "road": "", "source": "none"}

    coords = extract_coords(text)
    if coords:
        base["place"] = extract_place(_COORD_RE.sub(" ", text).replace(" at  ", " ").strip())
        if base["place"].replace(",", "").strip() == "":
            base["place"] = ""
        base.update(ok=True, lat=coords[0], lon=coords[1], source="coords",
                    display_name=f"{coords[0]:.5f}, {coords[1]:.5f}")
        base["latency_ms"] = int((time.perf_counter() - started) * 1000)
        return base

    hit = alias_lookup(place) or alias_lookup(text)
    if hit:
        base.update(hit, ok=True, source="alias")
        base["latency_ms"] = int((time.perf_counter() - started) * 1000)
        return base

    try:
        async with httpx.AsyncClient(timeout=config.GEOCODE_TIMEOUT / 2) as client:
            for q in _candidates(place):
                if time.perf_counter() - started > config.GEOCODE_TIMEOUT:
                    break
                cached = store.geocache_get(q)
                if cached is not None:
                    hit = cached or None  # {} cached = known miss
                else:
                    hit = await _nominatim(q, client)
                    store.geocache_put(q, hit or {})
                if hit:
                    base.update(hit, ok=True, source="nominatim", matched_query=q)
                    break
    except Exception as exc:
        LOG.warning("geocode failed: %s: %s", type(exc).__name__, exc)
    base["latency_ms"] = int((time.perf_counter() - started) * 1000)
    return base


def _short_label(addr: dict) -> str:
    """'Hosur Road, HSR Layout' style label from a Nominatim address block."""
    road = addr.get("road") or addr.get("pedestrian") or addr.get("highway") or ""
    area = (addr.get("neighbourhood") or addr.get("suburb") or addr.get("quarter")
            or addr.get("city_district") or addr.get("village") or "")
    parts = [x for x in (road, area) if x]
    if not parts:
        parts = [addr.get("city") or addr.get("town") or ""]
    return ", ".join(dict.fromkeys(p for p in parts if p))


async def reverse(lat: float, lon: float) -> str:
    """Readable place for coordinates ('' on failure). Never raises."""
    url = config.NOMINATIM_URL.rsplit("/", 1)[0] + "/reverse"
    try:
        async with httpx.AsyncClient(timeout=config.GEOCODE_TIMEOUT / 2) as client:
            r = await client.get(url, params={"lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "format": "jsonv2",
                                              "zoom": 17, "addressdetails": 1},
                                 headers={"User-Agent": config.NOMINATIM_UA, "Accept-Language": "en"})
            if r.status_code != 200:
                return ""
            return _short_label(r.json().get("address") or {})
    except Exception:
        return ""
