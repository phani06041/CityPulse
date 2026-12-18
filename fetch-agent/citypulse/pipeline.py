"""CityPulse run_specialist_task: one report in, one structured card out, under 15 s."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timedelta, timezone

from . import cities, config, geocode, priority, staticmap, store, wards
from .classify import classify

LOG = logging.getLogger("citypulse.pipeline")
IST = timezone(timedelta(hours=5, minutes=30))
AGENT_NAME = "CityPulse"

_ACTIONS = {
    "pothole": "repair",
    "footpath": "repair",
    "garbage": "clearance",
    "streetlight": "repair of the light",
    "waterlogging": "drain clearing",
    "other": "inspection",
}
_RISK = {
    "pothole": "Safety risk for two-wheelers, especially at night.",
    "footpath": "Pedestrians are forced onto the road.",
    "garbage": "Health and hygiene risk for residents.",
    "streetlight": "Dark stretch is a safety risk after sunset.",
    "waterlogging": "Blocks traffic and risks mosquito breeding.",
    "other": "Affects residents and road users.",
}

_HELP = (
    f"🏙️ **{AGENT_NAME}** · civic issue agent for {cities.NAMES}\n\n"
    "Send a photo and one line, like:\n\n"
    "- `Pothole near Marathahalli bridge, two-wheelers swerving`\n"
    "- `Garbage dumped opposite Forum Mall, Koramangala`\n"
    "- `Streetlight out at 12.9352, 77.6245`\n"
    "- `Overflowing drain near Charminar, Hyderabad` (name the city; Bengaluru is the default)\n\n"
    "Other commands: `status near Indiranagar` · `CP-1024` to see one incident.\n\n"
    f"🗺️ Live map: {config.PUBLIC_BASE_URL}/"
)


def _date(ts: float) -> str:
    return datetime.fromtimestamp(ts, IST).strftime("%-d %b")


def _ago(ts: float, now: float) -> str:
    days = int((now - ts) // 86400)
    if days <= 0:
        return "today"
    return "yesterday" if days == 1 else f"{days} days ago"


def _incident_url(incident_id: int) -> str:
    return f"{config.PUBLIC_BASE_URL}/incident/{store.code(incident_id)}"


def _ward_label(inc: dict) -> str:
    if inc.get("ward_no") and inc.get("ward_name"):
        return f"Ward {inc['ward_no']} ({inc['ward_name']})"
    if inc.get("ward_name"):
        return f"{inc['ward_name']} ward"
    return ""


def _complaint(inc: dict, now: float, note: str = "") -> str:
    cat = inc["category"]
    where = inc.get("place") or "the reported location"
    road = inc.get("address") or ""
    ward = _ward_label(inc)
    loc = ", ".join(x for x in (where, road if road and road.lower() not in where.lower() else "", ward) if x)
    n = inc["report_count"]
    who = "1 citizen" if n == 1 else f"{n} citizens"
    urgent = "urgent " if inc.get("priority_level") in ("HIGH", "CRITICAL") else ""
    desc = (inc.get("short_description") or priority.CATEGORY_LABEL[cat][1]).rstrip(".")
    note = re.sub(r"\bat\s+(?=1[23]\.\d)", "", note or "")
    note = re.sub(r"\s+", " ", geocode._COORD_RE.sub("", note)).strip(" ,.")
    quoted = f" Citizen's note: “{note[:160]}”." if note and not inc.get("short_description") else ""
    return (f"{desc} at {loc}.{quoted} Reported by {who} since {_date(inc['first_seen'])} "
            f"(lat {inc['lat']:.5f}, lon {inc['lon']:.5f}). {_RISK[cat]} "
            f"Request {urgent}{_ACTIONS[cat]}. Ref: {store.code(inc['id'])}.")


def _card(inc: dict, *, merged: bool, already: bool, reasons: list[str], now: float,
          footer: str, view: bool = False) -> str:
    emoji, label = priority.CATEGORY_LABEL[inc["category"]]
    lines = [f"🏙️ **{AGENT_NAME} · Incident #{store.code(inc['id'])}**"]
    lines.append(f"{emoji} {label} · Severity {inc['severity']}/5 · **{inc['priority_level']} priority**")
    where = inc.get("place") or inc.get("address") or "Pinned location"
    ward = _ward_label(inc)
    lines.append(f"📍 {where}{', ' + ward if ward else ''}")
    n = inc["report_count"]
    if view:
        lines.append(f"👥 {n} report{'s' if n > 1 else ''} · first seen {_ago(inc['first_seen'], now)} "
                     f"({_date(inc['first_seen'])}) · status: {inc['status']}")
    elif already:
        lines.append(f"👥 You already reported this one · {n} report{'s' if n > 1 else ''} so far")
    elif merged:
        lines.append(f"👥 **You're report #{n}** · first seen {_ago(inc['first_seen'], now)} "
                     f"({_date(inc['first_seen'])})")
    else:
        lines.append("👥 First report here · others who report it will be merged into this incident")
    lines.append(f"🏢 Route to: {inc['department']}")
    lines.append(f"📊 Why {inc['priority_level']}: {', '.join(reasons)}")
    lines.append(f"📝 Ready-to-file complaint:\n> {inc['complaint']}")
    if config.INLINE_MAP:
        lines.append(f"![Map of {store.code(inc['id'])}]({staticmap.image_url(inc)})")
    lines.append(f"🗺️ Live map: {_incident_url(inc['id'])}")
    city = cities.for_corporation(inc.get("corporation") or "")
    lines.append(f"_CityPulse prepares the complaint. File it on {city.portal}; "
                 f"it is not an official {city.corporation} service._")
    lines.append(footer)
    # ASI:One collapses single newlines into one paragraph, so separate every line.
    return "\n\n".join(lines)


def _footer(cls: dict | None, started: float) -> str:
    ms = int((time.perf_counter() - started) * 1000)
    # The model name stays in the logs only; users just see who answered and how fast.
    return f"_⚡ {AGENT_NAME} · answered in {ms / 1000:.1f} s_"


# ---------------- modes ----------------

async def _status_near(place_text: str, started: float) -> dict:
    geo = await geocode.geocode(f"near {place_text}")
    if not geo["ok"]:
        return {"text": f"🏙️ **{AGENT_NAME}**\n\nI couldn't find “{place_text}” in {cities.NAMES}. "
                        "Try a well-known area or landmark."}
    rows = store.nearby_open(geo["lat"], geo["lon"], radius_m=2000, limit=5)
    head = f"🏙️ **{AGENT_NAME} · Open issues within 2 km of {place_text.title()}**"
    if not rows:
        body = "Nothing reported here yet. Send a photo and a line to be the first."
    else:
        out = []
        for r in rows:
            emoji, label = priority.CATEGORY_LABEL.get(r["category"], priority.CATEGORY_LABEL["other"])
            out.append(f"- {emoji} **{store.code(r['id'])}** {label} · {r['priority_level']} · "
                       f"{r['report_count']} report{'s' if r['report_count'] > 1 else ''} · "
                       f"{int(r['distance_m'])} m · {r.get('place') or ''}")
        body = "\n".join(out)
    return {"text": f"{head}\n\n{body}\n\n🗺️ Live map: {config.PUBLIC_BASE_URL}/\n\n{_footer(None, started)}"}


def _show_incident(incident_id: int, started: float) -> dict:
    inc = store.get_incident(incident_id)
    if not inc:
        return {"text": f"🏙️ **{AGENT_NAME}**\n\nNo incident {store.code(incident_id)} yet."}
    now = time.time()
    p = priority.score(severity=inc["severity"], report_count=inc["report_count"],
                       first_seen=inc["first_seen"], last_seen=inc["last_seen"],
                       texts=[r["text"] or "" for r in store.get_reports(incident_id)],
                       recurring_count=inc["recurring_count"], now=now)
    return {"text": _card(inc, merged=inc["report_count"] > 1, already=False, reasons=p["reasons"],
                          now=now, footer=_footer(None, started), view=True)}


# ---------------- main report flow ----------------

async def _report(text: str, image_url: str | None, sender: str, started: float,
                  where: str | None = None) -> dict:
    budget = config.PIPELINE_BUDGET
    cls_task = asyncio.create_task(classify(text, image_url))
    # A separate "where" (web form) is geocoded on its own: whole sentences confuse Nominatim.
    geo_task = asyncio.create_task(geocode.geocode(f"at {where}" if where else text))
    done, pending = await asyncio.wait({cls_task, geo_task}, timeout=budget)
    for t in pending:
        t.cancel()
    cls = cls_task.result() if cls_task in done and not cls_task.exception() else None
    geo = geo_task.result() if geo_task in done and not geo_task.exception() else None
    if cls is None:
        from .classify import keyword_classify
        cls = keyword_classify(text)

    if geo and geo.get("outside"):
        return {
            "text": (f"🏙️ **{AGENT_NAME}**\n\nThose coordinates are outside the cities CityPulse covers "
                     f"({cities.NAMES}). Send a place in one of them.\n\n" + _footer(cls, started)),
            "model": cls.get("model") or "keyword-rules",
        }
    if not geo or not geo["ok"]:
        place = (geo or {}).get("place") or ""
        if sender:
            _PENDING[sender] = (text, image_url, time.time())
        tried = f"“{place}”" if place else "where this is"
        return {
            "text": (f"🏙️ **{AGENT_NAME}**\n\n📍 I understood: {priority.CATEGORY_LABEL[cls['category']][0]} "
                     f"{priority.CATEGORY_LABEL[cls['category']][1]}, but I couldn't find {tried} on the map.\n\n"
                     "**Reply with just the place**, for example:\n\n"
                     "- `near Forum Mall, Koramangala` (a landmark + the area)\n"
                     "- `Charminar, Hyderabad` (name the city if it isn't Bengaluru)\n"
                     "- `12.9352, 77.6245` (coordinates)\n\n"
                     "I'll add it to this report, so you don't need to type the issue again.\n\n"
                     + _footer(cls, started)),
            "model": cls.get("model") or "keyword-rules",
            "needs_place": True, "place_tried": place,
        }

    if cls["category"] == "other" and cls.get("source") == "vision" and not cls.get("is_civic_issue", True):
        return {"text": (f"🏙️ **{AGENT_NAME}**\n\nThis photo doesn't look like a civic issue to me. "
                         "Send a photo of the pothole, garbage, broken light or drain, with one line on where it is.\n\n"
                         + _footer(cls, started)), "model": cls.get("model")}

    lat, lon = geo["lat"], geo["lon"]
    city = cities.for_point(lat, lon) or cities.BY_KEY.get(geo.get("city") or "", cities.DEFAULT)
    ward = wards.lookup(lat, lon) if city is cities.DEFAULT else None
    ward_fields = (
        {"ward_name": ward.name, "ward_no": ward.number, "corporation": ward.corporation}
        if ward else {"ward_name": geo.get("locality") or "", "ward_no": "",
                      "corporation": "" if city is cities.DEFAULT else city.corporation}
    )
    now = time.time()
    rhash = store.hash_reporter(sender)
    place = (geo.get("place") or "").strip()
    place = place[:1].upper() + place[1:] if place else ""

    dup = store.find_duplicate(cls["category"], lat, lon, now)
    already = False
    if dup:
        inc, _dist = dup
        merged = True
        already = store.reporter_already_reported(inc["id"], rhash)
        if not already:
            inc["report_count"] += 1
        inc["severity"] = max(inc["severity"], cls["severity"])
        inc["last_seen"] = now
        if not inc.get("ward_name") and ward_fields["ward_name"]:
            inc.update(ward_fields)
    else:
        merged = False
        inc = {
            "category": cls["category"], "lat": lat, "lon": lon, "place": place,
            "address": geo.get("road") or "", **ward_fields,
            "severity": cls["severity"], "short_description": cls["short_description"],
            "first_seen": now, "last_seen": now, "report_count": 1,
        }
        inc["id"] = store.create_incident(inc)

    # Real links are kept as they are; web uploads (data: URLs) are saved in the DB and served at /photo/<key>.
    stored_url = image_url if image_url and image_url.startswith(("http://", "https://")) else None
    if image_url and image_url.startswith("data:"):
        key = store.save_photo(image_url)
        stored_url = f"{config.PUBLIC_BASE_URL}/photo/{key}" if key else None
    if already and stored_url:
        # Same person again with a photo: don't count a new report, but keep the photo on their earlier one.
        store.attach_photo(inc["id"], rhash, stored_url)
    if not already:
        store.add_report(inc["id"], ts=now, text=text, image_url=stored_url, severity=cls["severity"],
                         reporter_hash=rhash, classifier=cls.get("model") or "keywords")

    texts = [r["text"] or "" for r in store.get_reports(inc["id"])]
    p = priority.score(severity=inc["severity"], report_count=inc["report_count"],
                       first_seen=inc["first_seen"], last_seen=now, texts=texts,
                       recurring_count=inc.get("recurring_count", 0), now=now)
    inc["priority_score"], inc["priority_level"] = p["score"], p["level"]
    inc["department"] = priority.route(inc["category"], inc.get("corporation") or "")
    first_note = clean_text(next((t for t in texts if t), text))
    inc["complaint"] = _complaint(inc, now, first_note)
    store.update_incident(inc["id"], {
        k: inc[k] for k in ("report_count", "severity", "last_seen", "ward_name", "ward_no", "corporation",
                            "priority_score", "priority_level", "department", "complaint")
    })

    return {
        "text": _card(inc, merged=merged, already=already, reasons=p["reasons"], now=now,
                      footer=_footer(cls, started)),
        "model": cls.get("model") or "keyword-rules",
        "incident_id": inc["id"],
        "merged": merged,
    }


_MENTION_RE = re.compile(r"^\s*(?:@[\w.-]+[\s,:]*)+")


def clean_text(text: str) -> str:
    """Drop leading @handles that ASI:One leaves in the message (e.g. '@citypulse-blr Pothole ...')."""
    return _MENTION_RE.sub("", text or "").strip()


_STATUS_RE = re.compile(r"^\s*(?:status|what'?s|issues|show)\s+(?:near|in|around|at)\s+(.+)$", re.I)


# Reports waiting for a place, keyed by sender: (text, image_url, ts). In memory; a restart just forgets them.
_PENDING: dict[str, tuple[str, str | None, float]] = {}
PENDING_TTL = 15 * 60


def _looks_like_place_only(text: str) -> bool:
    """A short reply that names a place (or coordinates) and doesn't describe a new issue."""
    from .classify import keyword_classify
    t = (text or "").strip()
    if not t or len(t) > 120 or store.parse_code(t) or _STATUS_RE.match(t):
        return False
    if t.lower() in ("help", "hi", "hello", "start", "?", "cancel", "stop"):
        return False
    return keyword_classify(t)["category"] == "other"


async def run_specialist_task(user_text: str, *, image_url: str | None = None, sender: str = "",
                              history: list | None = None, where: str | None = None) -> dict:
    """Entry point used by the uAgent. Returns {"text", "model", "latency_ms", ...}."""
    started = time.perf_counter()
    text = clean_text(user_text)
    low = text.lower()

    pend = _PENDING.get(sender) if sender and not where and not image_url else None
    if pend and time.time() - pend[2] > PENDING_TTL:
        _PENDING.pop(sender, None)
        pend = None
    if pend and _looks_like_place_only(text):
        # Follow-up to "I couldn't find the place": this message is the place for the earlier report.
        _PENDING.pop(sender, None)
        result = await _report(pend[0], pend[1], sender, started, where=text)
    elif low in ("", "help", "hi", "hello", "start", "?") and not image_url and not where:
        result = {"text": _HELP}
    elif not where and (m := _STATUS_RE.match(text)):
        result = await _status_near(m.group(1).strip(" ?."), started)
    elif (cid := store.parse_code(text)) and len(text) < 20 and not image_url:
        result = _show_incident(cid, started)
    else:
        result = await _report(text or "civic issue", image_url, sender, started, where=where)

    result.setdefault("model", "keyword-rules")
    result["latency_ms"] = int((time.perf_counter() - started) * 1000)
    return result


def init() -> None:
    """Call once at startup: creates the DB and loads ward boundaries."""
    with store.connect():
        pass
    wards.load(config.WARDS_PATH)
    _clean_old_mentions()


def _clean_old_mentions() -> None:
    """One-off repair for reports stored before @handles were stripped (e.g. CP-1001). Idempotent."""
    with store.connect() as con:
        reps = con.execute("SELECT id, text FROM reports WHERE text LIKE '@%' OR text LIKE ' @%'").fetchall()
        for r in reps:
            con.execute("UPDATE reports SET text=? WHERE id=?", (clean_text(r["text"]), r["id"]))
        incs = con.execute("SELECT id FROM incidents WHERE complaint LIKE '%@%'").fetchall()
    for row in incs:
        inc = store.get_incident(row["id"])
        texts = [t["text"] or "" for t in store.get_reports(inc["id"])]
        if not inc.get("short_description"):
            inc["short_description"] = ""
        store.update_incident(inc["id"], {"complaint": _complaint(inc, time.time(), next((t for t in texts if t), ""))})
    if reps or incs:
        LOG.info("cleaned @mentions in %d reports, %d complaints", len(reps), len(incs))
