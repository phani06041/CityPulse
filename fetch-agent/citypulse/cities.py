"""Cities CityPulse covers. Bengaluru is the default; the others use the same pipeline.

Each city has a bounding box (for Nominatim and for coordinates), a map centre, the words
people use for it, and the municipal body that complaints are routed to.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class City:
    key: str
    name: str
    words: tuple[str, ...]          # how people name the city in a message
    south: float
    west: float
    north: float
    east: float
    lat: float                      # map centre
    lon: float
    corporation: str                # who the complaint goes to
    portal: str                     # where citizens file it

    @property
    def viewbox(self) -> str:       # Nominatim: left, top, right, bottom
        return f"{self.west},{self.north},{self.east},{self.south}"

    def contains(self, lat: float, lon: float) -> bool:
        return self.south <= lat <= self.north and self.west <= lon <= self.east


CITIES: tuple[City, ...] = (
    City("bengaluru", "Bengaluru", ("bengaluru", "bangalore", "blr"),
         12.73, 77.37, 13.18, 77.85, 12.9716, 77.5946, "GBA", "the GBA grievance channel"),
    City("hyderabad", "Hyderabad", ("hyderabad", "secunderabad", "hyd", "cyberabad"),
         17.20, 78.20, 17.60, 78.70, 17.3850, 78.4867, "GHMC", "the GHMC grievance channel (My GHMC app)"),
    City("chennai", "Chennai", ("chennai", "madras"),
         12.85, 80.05, 13.25, 80.35, 13.0827, 80.2707, "Greater Chennai Corporation",
         "the Greater Chennai Corporation helpline (1913)"),
    City("mumbai", "Mumbai", ("mumbai", "bombay"),
         18.88, 72.77, 19.30, 73.05, 19.0760, 72.8777, "BMC", "the BMC (MCGM) complaint portal"),
    City("delhi", "Delhi", ("delhi", "new delhi", "ncr"),
         28.40, 76.83, 28.89, 77.35, 28.6139, 77.2090, "MCD", "the MCD 311 app"),
    City("pune", "Pune", ("pune", "poona", "pimpri", "chinchwad"),
         18.40, 73.70, 18.70, 74.05, 18.5204, 73.8567, "PMC", "the PMC CARE grievance portal"),
)
BY_KEY = {c.key: c for c in CITIES}
DEFAULT = BY_KEY["bengaluru"]
NAMES = ", ".join(c.name for c in CITIES)


def for_point(lat: float, lon: float) -> City | None:
    """The covered city containing these coordinates, if any."""
    return next((c for c in CITIES if c.contains(lat, lon)), None)


def mentioned(text: str) -> City | None:
    """A covered city named in the message ('pothole near Charminar, Hyderabad')."""
    low = " " + re.sub(r"[^a-z0-9]+", " ", (text or "").lower()) + " "
    for c in CITIES:
        if any(f" {w} " in low for w in c.words):
            return c
    return None


def strip_city(phrase: str, city: City) -> str:
    """'Charminar, Hyderabad' -> 'Charminar' (the city is added to the query separately)."""
    out = phrase
    for w in sorted(city.words, key=len, reverse=True):
        out = re.sub(rf"(?i)(,\s*|\s+|^)(?:in\s+)?{re.escape(w)}\b", "", out)
    return out.strip(" ,") or phrase


def for_corporation(corporation: str) -> City:
    """The city an incident's stored corporation belongs to (Bengaluru zones -> Bengaluru)."""
    c = (corporation or "").strip().lower()
    for city in CITIES:
        if city is not DEFAULT and c and c == city.corporation.lower():
            return city
    return DEFAULT
