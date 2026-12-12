"""Issue classification: Nebius open VLM on the photo, keyword fallback on the text."""

from __future__ import annotations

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
    ("pothole", ("pothole", "potholes", "crater", "road damage", "broken road", "road caved", "gundi")),
    ("garbage", ("garbage", "trash", "waste", "dump", "litter", "kasa", "debris", "rubbish", "black spot")),
    ("streetlight", ("streetlight", "street light", "lamp post", "no light", "dark stretch", "light not working", "lights off")),
    ("waterlogging", ("waterlog", "flooded", "flooding", "drain", "overflow", "stagnant water", "sewage", "manhole")),
    ("footpath", ("footpath", "pavement", "sidewalk", "slab missing", "broken slab")),
]

_SEVERITY_UP = ("huge", "large", "deep", "dangerous", "accident", "fell", "injur", "swerv", "massive",
                "school", "hospital", "children", "days", "weeks", "stink", "blocking", "entire")
_SEVERITY_DOWN = ("small", "minor", "slight")

VISION_PROMPT = (
    "You are triaging a citizen photo of a civic problem in Bengaluru. "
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
        "short_description": _clean_sentence(text),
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


async def _chat(model: str, content, timeout: float) -> str:
    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.post(
            f"{config.NEBIUS_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {config.NEBIUS_API_KEY}"},
            json={
                "model": model,
                "messages": [{"role": "user", "content": content}],
                "temperature": 0,
                "max_tokens": 160,
            },
        )
        r.raise_for_status()
        data = r.json()
    return ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""


async def classify(text: str, image_url: str | None = None) -> dict:
    """Return {category, severity, short_description, source, model, latency_ms}.

    Never raises: any model problem falls back to keywords.
    """
    started = time.perf_counter()
    fallback = keyword_classify(text)
    result = fallback

    if config.NEBIUS_API_KEY and image_url and config.NEBIUS_VISION_MODEL:
        try:
            content = [
                {"type": "text", "text": VISION_PROMPT + (text or "(none)")},
                {"type": "image_url", "image_url": {"url": image_url}},
            ]
            raw = _parse_json(await _chat(config.NEBIUS_VISION_MODEL, content, config.VISION_TIMEOUT))
            if raw:
                result = _normalise(raw, fallback, "vision", config.NEBIUS_VISION_MODEL)
        except Exception as exc:  # timeout, HTTP error, bad JSON
            LOG.warning("vision failed, using keywords: %s: %s", type(exc).__name__, exc)
    elif config.NEBIUS_API_KEY and config.NEBIUS_TEXT_MODEL and fallback["category"] == "other":
        try:
            raw = _parse_json(await _chat(config.NEBIUS_TEXT_MODEL, VISION_PROMPT.replace(
                "citizen photo", "citizen message") + text, min(6.0, config.VISION_TIMEOUT)))
            if raw:
                result = _normalise(raw, fallback, "text-llm", config.NEBIUS_TEXT_MODEL)
        except Exception as exc:
            LOG.warning("text classify failed, using keywords: %s: %s", type(exc).__name__, exc)

    result["latency_ms"] = int((time.perf_counter() - started) * 1000)
    return result
