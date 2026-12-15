"""Deterministic, explainable priority score and department routing."""

from __future__ import annotations

import time

# Points are additive so the reply can say exactly why something is HIGH.
SENSITIVE_WORDS = ("school", "hospital", "junction", "signal", "metro", "bus stop", "college",
                   "anganwadi", "ambulance", "children", "kids", "elderly", "underpass", "flyover")

LEVELS = [(60, "CRITICAL"), (45, "HIGH"), (25, "MEDIUM"), (0, "LOW")]


def score(*, severity: int, report_count: int, first_seen: float, last_seen: float,
          texts: list[str], recurring_count: int = 0, now: float | None = None) -> dict:
    now = now or time.time()
    parts: list[tuple[str, float]] = [(f"severity {severity}/5", severity * 8.0)]
    if report_count > 1:
        parts.append((f"{report_count} reports", min(report_count - 1, 6) * 6.0))
    age_days = (now - first_seen) / 86400
    if report_count > 1 and age_days >= 7:
        parts.append((f"open {int(age_days)} days", min(age_days, 30) / 3))
    if now - last_seen <= 3 * 86400:
        parts.append(("reported in last 3 days", 5.0))
    blob = " ".join(texts).lower()
    hit = next((w for w in SENSITIVE_WORDS if w in blob), None)
    if hit:
        parts.append((f"near {hit}", 8.0))
    if recurring_count:
        parts.append(("came back after a fix", 10.0))
    total = round(sum(p for _, p in parts), 1)
    level = next(name for cutoff, name in LEVELS if total >= cutoff)
    return {"score": total, "level": level, "reasons": [r for r, _ in parts]}


# GUESS (verify before the demo): department names under the Greater Bengaluru Authority
# (five city corporations since Sept 2025). Keep wording citizen-side: we prepare the
# complaint, we do not file it.
DEPARTMENTS = {
    "pothole": "Road Infrastructure (Engineering)",
    "footpath": "Road Infrastructure (Engineering)",
    "garbage": "Solid Waste Management (BSWML)",
    "streetlight": "Electrical",
    "waterlogging": "Storm Water Drains",
    "other": "Ward Office (general)",
}

CATEGORY_LABEL = {
    "pothole": ("🕳️", "Pothole"),
    "garbage": ("🗑️", "Garbage"),
    "streetlight": ("💡", "Streetlight out"),
    "waterlogging": ("🌊", "Waterlogging / drain"),
    "footpath": ("🚶", "Broken footpath"),
    "other": ("⚠️", "Civic issue"),
}


GENERIC_DEPARTMENTS = {
    "pothole": "Roads / Engineering",
    "footpath": "Roads / Engineering",
    "garbage": "Solid Waste Management",
    "streetlight": "Street Lighting (Electrical)",
    "waterlogging": "Storm Water Drains",
    "other": "Ward Office (general)",
}


def route(category: str, corporation: str = "") -> str:
    from . import cities
    city = cities.for_corporation(corporation)
    if city is not cities.DEFAULT:
        return f"{city.corporation} · {GENERIC_DEPARTMENTS.get(category, GENERIC_DEPARTMENTS['other'])}"
    dept = DEPARTMENTS.get(category, DEPARTMENTS["other"])
    if corporation:
        corp = corporation if "corporation" in corporation.lower() else f"{corporation} City Corporation"
        corp = corp if corp.lower().startswith(("bengaluru", "bangalore")) else f"Bengaluru {corp}"
        return f"{corp} · {dept}"
    return f"GBA · {dept}"
