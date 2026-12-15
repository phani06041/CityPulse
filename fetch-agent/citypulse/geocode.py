"""Place extraction + OpenStreetMap Nominatim geocoding, bounded to the covered city (default Bengaluru).

Nominatim usage policy: real User-Agent, at most 1 request per second, cache results.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time

import httpx

from . import cities, config, store

LOG = logging.getLogger("citypulse.geocode")

_PREP_RE = re.compile(
    r"\b(near|at|on|in front of|in|opposite|opp\.?|behind|outside|beside|next to|around|along|off)\s+(?:the\s+)?",
    re.I,
)
_COORD_RE = re.compile(r"(-?\d{1,2}\.\d{3,})\s*,\s*(-?\d{1,3}\.\d{3,})")
# Words that help a human but often make Nominatim miss.
_LANDMARK_WORDS = re.compile(
    r"\b(bridge|flyover|signal|junction|circle|cross|main|stop|bus stop|metro station|metro|"
    r"underpass|gate|corner|area|layout|stage|phase|block|sector|\d+(?:st|nd|rd|th))\b",
    re.I,
)
_ISSUE_WORDS = re.compile(
    r"\b(pothole|potholes|hole|holes|crater|garbage|trash|waste|dump|pile|heap|streetlight|street light|"
    r"light|lights|water|logging|waterlogging|drain|footpath|huge|big|large|deep|small|dangerous|broken|"
    r"there is|there's|a|an|the|is|are|was|very|really)\b",
    re.I,
)
# Chat filler that is never a place.
_NOISE_RE = re.compile(
    r"\b(see|check|pls|please|plz|attached|photo|photos|pic|pics|picture|image|img|video|"
    r"urgent|asap|help|fix|thanks|thank you)\b",
    re.I,
)
_CLAUSE_WORDS = {"since", "for", "from", "till", "until", "today", "yesterday", "every", "when", "where",
                 "which", "and", "but", "so", "because", "causing", "with"}
_PLACE_ING = {"ring", "building", "wing", "king", "spring", "crossing", "parking", "landing", "bed"}
_NOT_PLACE = {"traffic", "night", "morning", "evening", "rain", "days", "weeks", "months", "front",
              "middle", "road", "the road", "area", "here", "there", "it", "this"}


def _clean_phrase(seg: str) -> str:
    seg = re.sub(r"<[^>]*>|[^\w\s.,'&/#-]", " ", seg)
    seg = _NOISE_RE.sub(" ", seg)
    seg = _ISSUE_WORDS.sub(" ", seg)
    seg = re.sub(r"\s+", " ", seg).strip(" ,.'\"-")
    if not seg or seg.lower() in _NOT_PLACE:
        return ""
    words = seg.split()
    for k, w in enumerate(words):
        lw = w.lower().strip(",.")
        # A lowercase verb starts a clause ("two-wheelers swerving"); keep what came before it.
        if lw in _CLAUSE_WORDS or (w.islower() and lw.endswith(("ing", "ed")) and lw not in _PLACE_ING):
            seg = " ".join(words[:k]).strip(" ,.")
            break
    if not seg or seg.lower() in _NOT_PLACE:
        return ""
    if len(seg.split()) == 1 and seg.islower() and len(seg) < 4:
        return ""
    return seg


def extract_places(text: str) -> list[str]:
    """Place phrases in reading order, e.g. 'Big hole on ORR near Bellandur flyover, see photo'
    -> ['ORR', 'Bellandur flyover']. Comma segments after a place count when they look like an area."""
    t = _COORD_RE.sub(" ", (text or "").split("\n")[0])
    # First sentence only; "St. Johns" / "Opp. Forum" are not sentence ends.
    t = re.split(r"(?<!\bSt)(?<!\bDr)(?<!\bNo)(?<!\bOpp)(?<!\bopp)\.\s+|[;!?]", t)[0]
    parts = _PREP_RE.split(t)
    phrases: list[str] = []
    if len(parts) == 1:
        # No preposition: whatever survives after removing issue words may be the place.
        segs = [_clean_phrase(x) for x in t.split(",")]
        return [x for x in segs if x][:2]
    # parts = [before, prep, after, prep, after, ...]
    for i in range(2, len(parts), 2):
        segs = parts[i].split(",")
        first = _clean_phrase(segs[0])
        if first and _PREP_RE.match(parts[i - 1] + " ") and parts[i - 1].lower() == "in" and first.lower() in _NOT_PLACE:
            first = ""
        if first:
            phrases.append(first)
        for extra in segs[1:]:
            if any(w.islower() and w.endswith(("ing", "ed")) and w not in _PLACE_ING for w in extra.split()):
                break  # trailing clause like ", two-wheelers swerving"
            c = _clean_phrase(extra)
            if c and len(c.split()) <= 4:
                phrases.append(c)
            else:
                break
    seen, out = set(), []
    for p_ in phrases:
        if p_.lower() not in seen:
            seen.add(p_.lower())
            out.append(p_[:80])
    return out[:3]


def extract_place(text: str) -> str:
    """Human-readable place for the card, e.g. 'Outer Ring Road, Bellandur flyover'."""
    return ", ".join(extract_places(text))[:120]


def extract_coords(text: str) -> tuple[float, float] | None:
    m = _COORD_RE.search(text or "")
    return (float(m.group(1)), float(m.group(2))) if m else None


def _simplify(p_: str) -> str:
    out = re.sub(r"\s+", " ", _LANDMARK_WORDS.sub(" ", p_)).strip(" ,")
    return re.sub(r"(\s+\d+)+$", "", out)


def _candidates(phrases: list[str]) -> list[str]:
    """Queries to try, most specific first: all phrases, landmark, landmark-area + road, area only."""
    if not phrases:
        return []
    last = phrases[-1]
    cands = [", ".join(phrases), last]
    area = _simplify(last)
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


async def _nominatim(query: str, client: httpx.AsyncClient, city: "cities.City" = cities.DEFAULT) -> dict | None:
    global _last_call
    async with _lock:
        wait = 1.05 - (time.monotonic() - _last_call)
        if wait > 0:
            await asyncio.sleep(wait)
        _last_call = time.monotonic()
        r = await client.get(
            config.NOMINATIM_URL,
            params={
                "q": f"{query}, {city.name}",
                "format": "jsonv2",
                "limit": 1,
                "addressdetails": 1,
                "countrycodes": "in",
                "viewbox": city.viewbox,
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
    phrases = extract_places(text)
    place = ", ".join(phrases)[:120]
    base = {"ok": False, "place": place, "lat": None, "lon": None, "display_name": "",
            "locality": "", "road": "", "source": "none"}

    coords = extract_coords(text)
    if coords:
        city = cities.for_point(*coords)
        base.update(ok=city is not None, lat=coords[0], lon=coords[1], source="coords",
                    display_name=f"{coords[0]:.5f}, {coords[1]:.5f}", city=city.key if city else "")
        if city is None:
            base["outside"] = True
        base["latency_ms"] = int((time.perf_counter() - started) * 1000)
        return base

    city = cities.mentioned(text) or cities.DEFAULT
    base["city"] = city.key
    if city is not cities.DEFAULT:
        phrases = [cities.strip_city(p_, city) for p_ in phrases]
        phrases = [p_ for p_ in phrases if p_ and cities.mentioned(p_) is None] or phrases
        place = ", ".join(phrases)[:120]
        base["place"] = place

    hit = (alias_lookup(place) or alias_lookup(text)) if city is cities.DEFAULT else None
    if hit:
        hit = dict(hit)
        # Keep the citizen's fuller wording ("Outer Ring Road, Bellandur flyover") when it names the alias.
        if place and len(place) > len(hit["place"]) and alias_lookup(place):
            hit["place"] = place
        base.update(hit, ok=True, source="alias")
        base["latency_ms"] = int((time.perf_counter() - started) * 1000)
        return base

    try:
        async with httpx.AsyncClient(timeout=config.GEOCODE_TIMEOUT / 2) as client:
            for q in _candidates(phrases):
                if time.perf_counter() - started > config.GEOCODE_TIMEOUT:
                    break
                ck = q if city is cities.DEFAULT else f"{q}|{city.key}"
                cached = store.geocache_get(ck)
                if cached is not None:
                    hit = cached or None  # {} cached = known miss
                else:
                    hit = await _nominatim(q, client, city)
                    store.geocache_put(ck, hit or {})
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
