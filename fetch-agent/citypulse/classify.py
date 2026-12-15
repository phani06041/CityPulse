"""Issue classification: Gemini (free tier) on the photo, keyword fallback on the text."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time

import httpx

from . import config

LOG = logging.getLogger("citypulse.classify")

CATEGORIES = ("pothole", "garbage", "streetlight", "waterlogging", "footpath", "other")

# Order matters: first match wins.
_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("pothole", ("pothole", "potholes", "big hole", "huge hole", "deep hole", "hole in the road", "crater", "road damage", "broken road", "road caved", "gundi")),
    ("garbage", ("garbage", "trash", "waste", "dump", "litter", "kasa", "debris", "rubbish", "black spot")),
    ("streetlight", ("streetlight", "street light", "lamp post", "no light", "dark stretch", "light not working", "lights off")),
    ("waterlogging", ("waterlog", "flooded", "flooding", "drain", "overflow", "stagnant water", "sewage", "manhole")),
    ("footpath", ("footpath", "pavement", "sidewalk", "slab missing", "broken slab")),
]

_SEVERITY_UP = ("huge", "large", "deep", "dangerous", "accident", "fell", "injur", "swerv", "massive",
                "school", "hospital", "children", "days", "weeks", "stink", "blocking", "entire")
_SEVERITY_DOWN = ("small", "minor", "slight")

VISION_PROMPT = (
    "You are triaging a citizen photo of a civic problem in an Indian city. "
    "Reply with ONLY a JSON object, no prose: "
    '{"category": one of ["pothole","garbage","streetlight","waterlogging","footpath","other"], '
    '"severity": integer 1-5 (5 = immediate safety risk), '
    '"short_description": one factual sentence under 20 words about what is visible, '
    '"is_civic_issue": true/false}. '
    "Citizen's note: "
)


def keyword_classify(text: str) -> dict:
    t = (text or "").lower()
    category = "other"
    for cat, words in _KEYWORDS:
        if any(w in t for w in words):
            category = cat
            break
    severity = 3
    severity += min(2, sum(1 for w in _SEVERITY_UP if w in t))
    severity -= 1 if any(w in t for w in _SEVERITY_DOWN) else 0
    severity = max(1, min(5, severity))
    return {
        "category": category,
        "severity": severity,
        "short_description": "",  # the complaint quotes the citizen's note instead
        "source": "keywords",
        "model": None,
    }


def _clean_sentence(text: str) -> str:
    s = re.sub(r"\s+", " ", (text or "").strip())
    return (s[:1].upper() + s[1:])[:160] if s else "Civic issue reported"


def _parse_json(content: str) -> dict | None:
    m = re.search(r"\{.*\}", content or "", re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return None


def _normalise(raw: dict, fallback: dict, source: str, model: str) -> dict:
    cat = str(raw.get("category", "")).lower().strip()
    if cat not in CATEGORIES:
        cat = fallback["category"]
    try:
        sev = int(round(float(raw.get("severity", fallback["severity"]))))
    except (TypeError, ValueError):
        sev = fallback["severity"]
    desc = str(raw.get("short_description") or "").strip() or fallback["short_description"]
    return {
        "category": cat,
        "severity": max(1, min(5, sev)),
        "short_description": desc[:200],
        "is_civic_issue": bool(raw.get("is_civic_issue", True)),
        "source": source,
        "model": model,
    }


async def _image_part(image_url: str, client: httpx.AsyncClient) -> dict:
    """Gemini wants the bytes inline: decode a data: URL or download an http(s) URL."""
    if image_url.startswith("data:"):
        head, _, data = image_url.partition(",")
        mime = head[5:].split(";")[0] or "image/jpeg"
        return {"inline_data": {"mime_type": mime, "data": data}}
    r = await client.get(image_url, follow_redirects=True)
    r.raise_for_status()
    if len(r.content) > config.MAX_IMAGE_BYTES:
        raise ValueError("image too large")
    mime = r.headers.get("content-type", "image/jpeg").split(";")[0]
    if not mime.startswith("image/"):
        mime = "image/jpeg"
    return {"inline_data": {"mime_type": mime, "data": base64.b64encode(r.content).decode()}}


async def _gemini(prompt: str, image_url: str | None) -> str:
    async with httpx.AsyncClient(timeout=config.VISION_TIMEOUT) as client:
        parts: list[dict] = [{"text": prompt}]
        if image_url:
            parts.append(await _image_part(image_url, client))
        r = await client.post(
            config.GEMINI_URL.format(model=config.GEMINI_MODEL),
            headers={"x-goog-api-key": config.GEMINI_API_KEY},
            json={
                "contents": [{"role": "user", "parts": parts}],
                "generationConfig": {"temperature": 0, "maxOutputTokens": 256,
                                     "responseMimeType": "application/json"},
            },
        )
        r.raise_for_status()
        data = r.json()
    cand = (data.get("candidates") or [{}])[0]
    return "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []))


async def classify(text: str, image_url: str | None = None) -> dict:
    """Return {category, severity, short_description, source, model, latency_ms}.

    Never raises: no key, timeout, quota (429) or bad JSON all fall back to keywords.
    """
    started = time.perf_counter()
    fallback = keyword_classify(text)
    result = fallback

    use_gemini = config.GEMINI_API_KEY and (image_url or fallback["category"] == "other")
    if use_gemini:
        prompt = VISION_PROMPT if image_url else VISION_PROMPT.replace("citizen photo", "citizen message")
        timeout = config.VISION_TIMEOUT if image_url else min(6.0, config.VISION_TIMEOUT)
        try:
            raw = _parse_json(await asyncio.wait_for(_gemini(prompt + (text or "(none)"), image_url), timeout))
            if raw:
                result = _normalise(raw, fallback, "vision" if image_url else "text-llm",
                                    f"gemini-flash ({config.GEMINI_MODEL})")
        except Exception as exc:  # timeout, HTTP error (429 quota), bad JSON
            LOG.warning("gemini failed, using keywords: %s: %s", type(exc).__name__, str(exc)[:200])

    result["latency_ms"] = int((time.perf_counter() - started) * 1000)
    return result
