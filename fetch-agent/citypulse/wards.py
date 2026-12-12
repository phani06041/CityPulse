"""Ward lookup: point-in-polygon over GBA ward boundaries (KML or GeoJSON).

No shapely needed: 369 polygons with a bounding-box prefilter is fast enough.
Property names in the source file are not known in advance, so they are guessed
from common spellings (ward_name, WARD_NO, corporation ...). Check `describe()`
after loading the real file.
"""

from __future__ import annotations

import json
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

LOG = logging.getLogger("citypulse.wards")

Ring = list[tuple[float, float]]  # (lon, lat)


@dataclass
class Ward:
    name: str
    number: str
    corporation: str
    polygons: list[list[Ring]]  # each polygon: [outer, hole, hole...]
    bbox: tuple[float, float, float, float] = field(default=(0, 0, 0, 0))
    props: dict = field(default_factory=dict)


_WARDS: list[Ward] = []
_SOURCE = ""


def _pick(props: dict, *needles: str, exclude: tuple[str, ...] = ()) -> str:
    for k, v in props.items():
        kl = k.lower().replace(" ", "_")
        if any(n in kl for n in needles) and not any(x in kl for x in exclude) and str(v).strip():
            return str(v).strip()
    return ""


def _make_ward(props: dict, polygons: list[list[Ring]], fallback_name: str = "") -> Ward | None:
    polygons = [p for p in polygons if p and len(p[0]) >= 3]
    if not polygons:
        return None
    name = _pick(props, "ward_name", "wardname", "name_en", "name", exclude=("corp", "zone", "div", "ac_", "assembly")) or fallback_name
    number = _pick(props, "ward_no", "wardno", "ward_id", "ward_num", "wardnum", "ward_number", "id", exclude=("corp", "zone"))
    corp = _pick(props, "corporation", "corp", "city_corp", "zone")
    if not number:
        m = re.match(r"\s*(\d+)\s*[-.:]?\s*(.*)", name)
        if m and m.group(2):
            number, name = m.group(1), m.group(2)
    xs = [x for poly in polygons for x, _ in poly[0]]
    ys = [y for poly in polygons for _, y in poly[0]]
    return Ward(name=name or "Unknown ward", number=number, corporation=corp, polygons=polygons,
                bbox=(min(xs), min(ys), max(xs), max(ys)), props=props)


def _parse_coords(text: str) -> Ring:
    ring: Ring = []
    for tok in (text or "").split():
        parts = tok.split(",")
        if len(parts) >= 2:
            ring.append((float(parts[0]), float(parts[1])))
    return ring


def _load_kml(path: Path) -> list[Ward]:
    tree = ET.parse(path)
    wards = []
    for pm in tree.iter():
        if not pm.tag.endswith("Placemark"):
            continue
        props: dict = {}
        fallback_name = ""
        for el in pm.iter():
            tag = el.tag.split("}")[-1]
            if tag == "name" and el.text and not fallback_name:
                fallback_name = el.text.strip()
            elif tag in ("SimpleData", "Data"):
                key = el.get("name", "")
                val = el.text if tag == "SimpleData" else next(
                    (c.text for c in el if c.tag.endswith("value")), "")
                if key:
                    props[key] = (val or "").strip()
        polygons = []
        for poly in pm.iter():
            if not poly.tag.endswith("Polygon"):
                continue
            rings = []
            for boundary in poly:
                btag = boundary.tag.split("}")[-1]
                coords = next((c for c in boundary.iter() if c.tag.endswith("coordinates")), None)
                if coords is None:
                    continue
                ring = _parse_coords(coords.text)
                if btag == "outerBoundaryIs":
                    rings.insert(0, ring)
                else:
                    rings.append(ring)
            if rings:
                polygons.append(rings)
        w = _make_ward(props, polygons, fallback_name)
        if w:
            wards.append(w)
    return wards


def _load_geojson(path: Path) -> list[Ward]:
    data = json.loads(path.read_text(encoding="utf-8"))
    feats = data.get("features", []) if data.get("type") == "FeatureCollection" else [data]
    wards = []
    for f in feats:
        g = f.get("geometry") or {}
        if g.get("type") == "Polygon":
            polys = [g["coordinates"]]
        elif g.get("type") == "MultiPolygon":
            polys = g["coordinates"]
        else:
            continue
        polygons = [[[(float(p[0]), float(p[1])) for p in ring] for ring in poly] for poly in polys]
        w = _make_ward(f.get("properties") or {}, polygons)
        if w:
            wards.append(w)
    return wards


def load(path: str | Path) -> int:
    """Load ward boundaries. Returns ward count (0 if the file is missing)."""
    global _WARDS, _SOURCE
    p = Path(path)
    if not p.exists():
        LOG.warning("ward file not found at %s: ward lookup will use the OSM locality", p)
        _WARDS, _SOURCE = [], ""
        return 0
    _WARDS = _load_kml(p) if p.suffix.lower() == ".kml" else _load_geojson(p)
    _SOURCE = str(p)
    LOG.info("loaded %d wards from %s", len(_WARDS), p)
    return len(_WARDS)


def _in_ring(x: float, y: float, ring: Ring) -> bool:
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def lookup(lat: float, lon: float) -> Ward | None:
    for w in _WARDS:
        x0, y0, x1, y1 = w.bbox
        if not (x0 <= lon <= x1 and y0 <= lat <= y1):
            continue
        for poly in w.polygons:
            if _in_ring(lon, lat, poly[0]) and not any(_in_ring(lon, lat, h) for h in poly[1:]):
                return w
    return None


def describe() -> dict:
    sample = _WARDS[0] if _WARDS else None
    return {
        "source": _SOURCE,
        "count": len(_WARDS),
        "sample": {"name": sample.name, "number": sample.number, "corporation": sample.corporation,
                   "raw_keys": list(sample.props)[:15]} if sample else None,
    }
