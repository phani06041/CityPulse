"""Static PNG map of one incident, so ASI:One can show the map inline (markdown image).

OpenStreetMap tiles are fetched with a real User-Agent, at most 2 at a time, and cached
in memory, per the OSM tile usage policy. If tiles can't be fetched, a plain background
is drawn instead, so the endpoint always returns an image.
"""

from __future__ import annotations

import asyncio
import io
import logging
import math
from collections import OrderedDict

import httpx
from PIL import Image, ImageDraw, ImageFont

from . import config, priority, store

LOG = logging.getLogger("citypulse.staticmap")

TILE = 256
W, H = 640, 360
ZOOM = 16
TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
COLORS = {"CRITICAL": (179, 38, 30), "HIGH": (232, 89, 12), "MEDIUM": (217, 164, 0), "LOW": (47, 158, 68)}

_tiles: OrderedDict[tuple[int, int, int], bytes] = OrderedDict()
_pngs: OrderedDict[str, bytes] = OrderedDict()
_sem = asyncio.Semaphore(2)


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


def _world_px(lat: float, lon: float, z: int) -> tuple[float, float]:
    n = TILE * (2 ** z)
    x = (lon + 180.0) / 360.0 * n
    s = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n
    return x, y


def meters_per_px(lat: float, z: int) -> float:
    return 156543.03392 * math.cos(math.radians(lat)) / (2 ** z)


async def _tile(client: httpx.AsyncClient, z: int, x: int, y: int) -> bytes | None:
    key = (z, x, y)
    if key in _tiles:
        _tiles.move_to_end(key)
        return _tiles[key]
    async with _sem:
        r = await client.get(TILE_URL.format(z=z, x=x, y=y))
    if r.status_code != 200:
        return None
    _tiles[key] = r.content
    while len(_tiles) > 400:
        _tiles.popitem(last=False)
    return r.content


async def _base(lat: float, lon: float, z: int) -> Image.Image:
    cx, cy = _world_px(lat, lon, z)
    left, top = cx - W / 2, cy - H / 2
    img = Image.new("RGB", (W, H), (236, 238, 241))
    tx0, ty0 = int(left // TILE), int(top // TILE)
    tx1, ty1 = int((left + W) // TILE), int((top + H) // TILE)
    coords = [(x, y) for x in range(tx0, tx1 + 1) for y in range(ty0, ty1 + 1)]
    try:
        async with httpx.AsyncClient(timeout=6, headers={"User-Agent": config.NOMINATIM_UA}) as client:
            tiles = await asyncio.gather(*(_tile(client, z, x, y) for x, y in coords), return_exceptions=True)
    except Exception as exc:
        LOG.warning("tile fetch failed: %s", exc)
        tiles = [None] * len(coords)
    for (x, y), data in zip(coords, tiles):
        if isinstance(data, (bytes, bytearray)):
            try:
                img.paste(Image.open(io.BytesIO(data)).convert("RGB"), (int(x * TILE - left), int(y * TILE - top)))
            except Exception:
                pass
    return img


async def render(incident_id: int) -> bytes | None:
    inc = store.get_incident(incident_id)
    if not inc:
        return None
    key = f"{incident_id}:{inc['report_count']}:{inc['status']}:{inc.get('priority_level')}"
    if key in _pngs:
        return _pngs[key]

    lat, lon, z = inc["lat"], inc["lon"], ZOOM
    img = await _base(lat, lon, z)
    d = ImageDraw.Draw(img, "RGBA")
    cx, cy = _world_px(lat, lon, z)

    def to_img(la: float, lo: float) -> tuple[float, float]:
        x, y = _world_px(la, lo, z)
        return x - cx + W / 2, y - cy + H / 2

    # Other open issues in view, as small dots.
    radius_view = meters_per_px(lat, z) * W / 2
    for other in store.nearby_open(lat, lon, radius_m=radius_view, limit=25):
        if other["id"] == incident_id:
            continue
        ox, oy = to_img(other["lat"], other["lon"])
        col = COLORS.get(other.get("priority_level") or "", (90, 90, 90))
        d.ellipse([ox - 5, oy - 5, ox + 5, oy + 5], fill=col + (200,), outline=(255, 255, 255, 255), width=2)

    col = COLORS.get(inc.get("priority_level") or "", (90, 90, 90))
    r = config.DEDUPE_RADIUS_M / meters_per_px(lat, z)
    mx, my = W / 2, H / 2
    d.ellipse([mx - r, my - r, mx + r, my + r], fill=col + (45,), outline=col + (200,), width=2)
    # Pin: circle head + point.
    d.ellipse([mx - 4, my - 4, mx + 4, my + 4], fill=(0, 0, 0, 60))
    d.polygon([(mx - 13, my - 24), (mx + 13, my - 24), (mx, my)], fill=col + (255,))
    d.ellipse([mx - 16, my - 46, mx + 16, my - 14], fill=col + (255,), outline=(255, 255, 255, 255), width=3)
    d.ellipse([mx - 5, my - 35, mx + 5, my - 25], fill=(255, 255, 255, 255))

    emoji_free_label = priority.CATEGORY_LABEL.get(inc["category"], priority.CATEGORY_LABEL["other"])[1]
    n = inc["report_count"]
    title = f"{store.code(incident_id)} · {emoji_free_label} · {inc.get('priority_level') or ''}"
    sub = f"{n} report{'s' if n > 1 else ''} · {inc.get('place') or inc.get('ward_name') or ''}"[:60]
    f1, f2, f3 = _font(16), _font(13), _font(11)
    tw = max(d.textlength(title, font=f1), d.textlength(sub, font=f2)) + 20
    d.rounded_rectangle([10, 10, 10 + tw, 62], radius=8, fill=(255, 255, 255, 235), outline=(0, 0, 0, 40))
    d.rectangle([10, 10, 15, 62], fill=col + (255,))
    d.text((22, 16), title, font=f1, fill=(21, 24, 29))
    d.text((22, 40), sub, font=f2, fill=(92, 99, 112))
    attr = "© OpenStreetMap contributors · CityPulse"
    aw = d.textlength(attr, font=f3)
    d.rectangle([W - aw - 12, H - 18, W, H], fill=(255, 255, 255, 210))
    d.text((W - aw - 6, H - 16), attr, font=f3, fill=(60, 60, 60))

    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    png = buf.getvalue()
    _pngs[key] = png
    while len(_pngs) > 200:
        _pngs.popitem(last=False)
    return png


def image_url(inc: dict) -> str:
    """Public URL of the PNG; the version query changes when the pin changes, so chat clients refetch."""
    v = f"{inc['report_count']}{(inc.get('priority_level') or 'x')[0]}{inc.get('status', 'open')[0]}"
    return f"{config.PUBLIC_BASE_URL}/map/{store.code(inc['id'])}.png?v={v}"
