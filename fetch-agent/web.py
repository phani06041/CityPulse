"""Public CityPulse map: FastAPI + Leaflet, no login.

Routes: /  ·  /incident/CP-1001  ·  /api/health  ·  /api/stats  ·  /api/incidents  ·  /api/incident/CP-1001
"""

from __future__ import annotations

import os
import re

import hmac
import html
import json
from contextlib import asynccontextmanager
from datetime import datetime

import time
from collections import defaultdict, deque

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

from fetch_users_ping import track_shipmas_user
from citypulse import cities, config, geocode, pipeline, priority, staticmap, store, wards

@asynccontextmanager
async def _lifespan(_app):
    pipeline.init()
    yield


app = FastAPI(title="CityPulse", docs_url=None, redoc_url=None, lifespan=_lifespan)
# Demo video files (static/demo/): served with range requests so the video can seek.
from fastapi.staticfiles import StaticFiles  # noqa: E402
app.mount("/demo", StaticFiles(directory=os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "demo")), name="demo")


def _e(v) -> str:
    return html.escape(str(v if v is not None else ""))


def _safe_url(u: str | None) -> str:
    return u if u and (u.startswith(("https://", "http://")) or re.fullmatch(r"/photo/[0-9a-f]{24}", u)) else ""


def _public(inc: dict) -> dict:
    emoji, label = priority.CATEGORY_LABEL.get(inc["category"], priority.CATEGORY_LABEL["other"])
    return {
        "code": store.code(inc["id"]), "category": inc["category"], "label": label, "emoji": emoji,
        "lat": inc["lat"], "lon": inc["lon"], "place": inc.get("place") or "",
        "ward": inc.get("ward_name") or "", "ward_no": inc.get("ward_no") or "",
        "severity": inc["severity"], "reports": inc["report_count"], "status": inc["status"],
        "priority": inc.get("priority_level") or "", "score": inc.get("priority_score") or 0,
        "department": inc.get("department") or "", "first_seen": inc["first_seen"],
        "last_seen": inc["last_seen"], "demo": bool(inc.get("is_demo")),
        "recurring": inc.get("recurring_count", 0),
    }


@app.get("/api/health")
def health():
    return {"ok": True, "service": "citypulse", "db": store.backend(), "wards_loaded": wards.describe()["count"]}


@app.get("/api/stats")
def api_stats():
    return store.stats()


@app.get("/api/incidents")
def api_incidents():
    return [_public(i) for i in store.list_incidents()]


def _load(code: str) -> dict:
    iid = store.parse_code(code)
    inc = store.get_incident(iid) if iid else None
    if not inc:
        raise HTTPException(404, "No such incident")
    return inc


@app.get("/api/incident/{code}")
def api_incident(code: str):
    inc = _load(code)
    reps = [{"ts": r["ts"], "text": r["text"], "photo": _safe_url(r["image_url"]), "severity": r["severity"]}
            for r in store.get_reports(inc["id"])]
    hist = [{"code": store.code(h["id"]), "status": h["status"], "first_seen": h["first_seen"],
             "last_seen": h["last_seen"], "reports": h["report_count"], "fixed_at": h["fixed_at"]}
            for h in store.same_spot_history(inc)]
    return {**_public(inc), "complaint": inc.get("complaint") or "", "reports_list": reps,
            "timeline": _timeline(inc, store.get_reports(inc["id"]), store.get_updates(inc["id"])),
            "same_spot_history": hist}


def _is_fixed(status: str) -> bool:
    return status in ("fixed", "resolved")


def _timeline(inc: dict, reps: list[dict], ups: list[dict]) -> list[dict]:
    """Public, citizen-facing timeline: reports plus verified status changes, oldest first."""
    ev = []
    for n, r in enumerate(reps):
        ev.append({"ts": r["ts"], "kind": "reported" if n == 0 else "report",
                   "title": "First reported" if n == 0 else f"Reported again (report {n + 1})",
                   "text": r["text"] or "", "photo": _safe_url(r["image_url"])})
    for u in ups:
        ev.append({"ts": u["ts"], "kind": u["kind"],
                   "title": "✅ Marked fixed" if u["kind"] == "fixed" else "♻️ Reopened: the problem came back",
                   "text": u.get("note") or "", "photo": ""})
    ev.sort(key=lambda e: e["ts"])
    return ev


HEAD = """<!doctype html><html lang="en"><head><meta charset="utf-8"><link rel="preconnect" href="https://tile.openstreetmap.org" crossorigin>
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="preconnect" href="https://tile.openstreetmap.org">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.css">
<script src="https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.js"></script>
<script>if(!window.L)document.write('<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"><\\/script>')</script>
<style>
:root{{--bg:#fff8f0;--fg:#1d1537;--mut:#6b5f86;--card:#fff;--line:#eadff7;
--crit:#e11d48;--high:#f97316;--med:#eab308;--low:#16a34a;--acc:#7c3aed}}
*{{box-sizing:border-box}}body{{margin:0;font:15px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:var(--fg);
background:radial-gradient(1200px 500px at 0% 0%,#ffe4f1 0,transparent 60%),radial-gradient(1000px 500px at 100% 0%,#dbeafe 0,transparent 60%),
radial-gradient(900px 600px at 50% 100%,#dcfce7 0,transparent 60%),var(--bg);min-height:100vh}}
header{{padding:16px 20px;background:linear-gradient(100deg,#7c3aed,#db2777 45%,#f97316 80%,#facc15);color:#fff;display:flex;gap:12px;align-items:center;flex-wrap:wrap;box-shadow:0 6px 24px #db277744}}
header h1{{margin:0;font-size:24px;letter-spacing:.3px;text-shadow:0 2px 8px #0003}} header p{{margin:0;color:#fff;opacity:.92}} a{{color:var(--acc)}}
main{{max-width:1150px;margin:0 auto;padding:18px}}
.tiles{{display:grid;grid-template-columns:repeat(5,1fr);gap:12px;margin-bottom:16px}}
.tile{{color:#fff;border-radius:16px;padding:14px 16px;box-shadow:0 8px 20px #0000001a;position:relative;overflow:hidden}}
.tile:after{{content:"";position:absolute;right:-18px;top:-18px;width:80px;height:80px;border-radius:50%;background:#ffffff26}}
.tile b{{display:block;font-size:32px;line-height:1.1}} .tile span{{font-size:13px;opacity:.95;font-weight:600}} .tile i{{font-style:normal;font-size:22px;float:right}}
.t0{{background:linear-gradient(135deg,#7c3aed,#c026d3)}} .t1{{background:linear-gradient(135deg,#0ea5e9,#2563eb)}}
.t2{{background:linear-gradient(135deg,#10b981,#059669)}} .t3{{background:linear-gradient(135deg,#f97316,#e11d48)}}
.t4{{background:linear-gradient(135deg,#f59e0b,#d97706)}}
.maploading{{position:absolute;inset:0;z-index:500;display:flex;align-items:center;justify-content:center;gap:10px;background:#eef2f7;color:#334155;font-weight:600;font-size:.95rem;transition:opacity .4s;text-align:center;padding:20px}}
.maploading span{{width:18px;height:18px;border-radius:50%;border:3px solid #c4b5fd;border-top-color:#7c3aed;animation:mlspin .8s linear infinite;flex:none}}
.maploading.gone{{opacity:0;pointer-events:none}}
@keyframes mlspin{{to{{transform:rotate(360deg)}}}}
.smp{{margin:8px 0 2px;display:flex;flex-wrap:wrap;gap:6px;align-items:center}}.smp .lbl{{font-size:13px;color:#64748b;margin-right:2px}}
.chip{{display:inline-flex;align-items:center;gap:6px;border:1px solid #ddd6fe;background:#f5f3ff;color:#4c1d95;border-radius:999px;padding:5px 11px;font:inherit;font-size:13px;cursor:pointer}}
.chip small{{color:#7c3aed;opacity:.75;font-size:11px}}.chip:hover{{background:#ede9fe}}
#map{{height:520px;border-radius:16px;border:3px solid #fff;box-shadow:0 8px 28px #7c3aed33;background:#eef2f7}}
.mapfail{{height:100%;display:grid;place-items:center;text-align:center;padding:20px;font-weight:600}}
.framebar{{display:none;background:#14532d;color:#fff;text-align:center;padding:8px;font-weight:600}} .framebar a{{color:#fde68a}}
.cta{{display:inline-block;background:linear-gradient(135deg,#7c3aed,#db2777);color:#fff!important;padding:9px 16px;border-radius:99px;text-decoration:none;font-weight:700}}
.pager a{{display:inline-block;min-width:38px;text-align:center;padding:7px 12px;border-radius:99px;border:1px solid #ddd6fe;color:#5b21b6;text-decoration:none;font-weight:600;background:#fff}}
.pager a.on{{background:linear-gradient(135deg,#7c3aed,#db2777);color:#fff;border:0}}
.list{{margin-top:16px;background:var(--card);border-radius:16px;overflow:hidden;box-shadow:0 8px 24px #7c3aed1f}}
.row{{display:flex;gap:10px;padding:10px 14px;border-top:1px solid var(--line);align-items:center;border-left:5px solid #c4b5fd;transition:background .15s}}
.row:first-child{{border-top:0}} a.row:hover{{background:#faf5ff}}
.row.rCRITICAL{{border-left-color:var(--crit)}} .row.rHIGH{{border-left-color:var(--high)}} .row.rMEDIUM{{border-left-color:var(--med)}} .row.rLOW{{border-left-color:var(--low)}}
.emo{{width:34px;height:34px;border-radius:50%;display:grid;place-items:center;background:linear-gradient(135deg,#fde68a,#fbcfe8);font-size:18px;flex:none}}
.pill{{font-size:12px;font-weight:600;padding:2px 8px;border-radius:99px;color:#fff;white-space:nowrap}}
.CRITICAL{{background:var(--crit)}} .HIGH{{background:var(--high)}} .MEDIUM{{background:var(--med)}} .LOW{{background:var(--low)}}
.demo{{background:#888}} .mut{{color:var(--mut)}} .grow{{flex:1}}
.card{{background:var(--card);border-radius:16px;padding:18px;margin-bottom:16px;box-shadow:0 8px 24px #7c3aed1f;border-top:5px solid transparent;
border-image:linear-gradient(90deg,#7c3aed,#db2777,#f97316,#facc15,#10b981,#0ea5e9) 1 0 0 0}}
blockquote{{margin:8px 0;padding:10px 14px;background:linear-gradient(90deg,#f5f3ff,#fdf2f8);border-left:4px solid var(--acc);border-radius:8px}}
.crumbs{{position:sticky;top:0;z-index:1000;display:flex;gap:10px;align-items:center;padding:8px 18px;background:#fffffff0;
backdrop-filter:blur(6px);border-bottom:1px solid var(--line);box-shadow:0 2px 10px #0000000d}}
a.back{{font-weight:700;text-decoration:none;padding:6px 12px;border-radius:99px;border:1px solid #ddd6fe;background:#fff}}
.timeline{{list-style:none;margin:10px 0 0;padding:0 0 0 18px;border-left:3px solid #ddd6fe}}
.timeline .ev{{position:relative;margin:0 0 12px;padding-left:6px}}
.timeline .ev:before{{content:"";position:absolute;left:-26px;top:4px;width:13px;height:13px;border-radius:50%;background:#7c3aed;border:2px solid #fff}}
.timeline .ev-fixed:before{{background:#16a34a}} .timeline .ev-reopened:before{{background:#e11d48}} .timeline .ev-wait:before{{background:#eab308}}
.hist{{margin:6px 0 0;padding-left:20px}}
.photos img{{max-width:240px;max-height:180px;border-radius:8px;margin:4px;border:1px solid var(--line)}}
button{{font:inherit;padding:7px 14px;border-radius:10px;border:1px solid var(--line);background:#fff;cursor:pointer;font-weight:600}}
button:hover{{filter:brightness(1.05);transform:translateY(-1px)}}
#rs{{background:linear-gradient(135deg,#7c3aed,#db2777)!important;border:0!important}} #asi{{background:linear-gradient(135deg,#111827,#4338ca)!important;border:0!important}}
#loc{{background:#ecfeff;border-color:#a5f3fc}}
.tools{{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:16px}}
.tools input[type=search],.tools select{{padding:8px 10px;border-radius:10px;border:1px solid var(--line);background:var(--card);color:inherit;font:inherit}}
.tools input[type=search]{{flex:1 1 220px}}
.split{{display:grid;grid-template-columns:minmax(0,3fr) minmax(0,2fr);gap:16px;margin-top:14px;align-items:start}}
.split #map{{height:620px;position:sticky;top:10px}}
.side{{max-height:620px;overflow:auto;border-radius:16px;scrollbar-width:thin}}
.side .list{{margin-top:0}} .side .pager{{position:sticky;bottom:0;background:var(--card);margin:0;padding:10px 0;border-radius:0 0 16px 16px}}
.row.hl{{outline:3px solid #7c3aed;outline-offset:-3px;background:#f5f3ff}}
.row .fly{{border:0;background:none;padding:2px 6px;font-size:18px;cursor:pointer}}
.vt{{display:none;gap:0;margin-top:14px;border:1px solid var(--line);border-radius:12px;overflow:hidden;width:max-content}}
.vt button{{border:0;border-radius:0;padding:9px 18px;background:var(--card)}} .vt button.on{{background:linear-gradient(135deg,#7c3aed,#db2777);color:#fff}}
.tile[data-f]{{cursor:pointer}} .tile[data-f]:hover{{transform:translateY(-2px)}}
.needplace{{outline:3px solid #f97316!important;outline-offset:1px;background:#fff7ed!important}}
@keyframes cppulse{{0%,100%{{box-shadow:0 0 0 0 #06b6d466}}50%{{box-shadow:0 0 0 8px #06b6d400}}}} .pulse{{animation:cppulse 1.2s ease-in-out 4}}
@media (max-width:960px){{.split{{grid-template-columns:1fr}} .split #map{{position:static;height:420px}} .side{{max-height:none;overflow:visible}}
  .vt{{display:inline-flex}} .split.v-list #map{{display:none}} .split.v-map .side{{display:none}}}}
.pager{{display:flex;gap:6px;justify-content:center;align-items:center;flex-wrap:wrap;margin:14px 0}}
.pager button{{min-width:38px;border-radius:99px;border-color:#ddd6fe;color:#5b21b6}}
.pager button.on{{background:linear-gradient(135deg,#7c3aed,#db2777);color:#fff;border:0}}
.pager button:disabled{{opacity:.4;cursor:default;transform:none}}
footer{{color:var(--mut);font-size:13px;padding:18px;text-align:center}}
@media (max-width:900px){{.tiles{{grid-template-columns:repeat(3,1fr)}}}}
@media (max-width:700px){{.tiles{{grid-template-columns:repeat(2,1fr)}} .tiles .t0{{grid-column:1/-1}} #map{{height:380px}}}}
</style></head><body>
<header><h1>🏙️ <a href="/" style="color:#fff;text-decoration:none">CityPulse</a></h1>
<p>Citizen-reported civic issues in Bengaluru, Hyderabad, Chennai, Mumbai, Delhi and Pune, merged and ranked. Not an official city service.</p>
<a href="https://asi1.ai/ai/citypulse-bengaluru" target="_blank" rel="noopener" style="margin-left:auto;background:#fff;color:#7c3aed;padding:8px 16px;border-radius:99px;text-decoration:none;font-weight:700;box-shadow:0 4px 14px #0002">💬 Raise a complaint on ASI:One</a></header>"""

FOOT = """<footer>Report an issue with the form on the home page, or send a photo and one line to <a href="https://asi1.ai/ai/citypulse-bengaluru">@citypulse-bengaluru on ASI:One</a>.
Map data © OpenStreetMap contributors. Items marked <span class="pill demo">demo</span> are sample data.</footer></body></html>"""

# ---- Merry Shipmas theme (December) ------------------------------------------------
# Additive layer on top of the base page: festive colours, a scrolling credits ticker,
# two faint lines of names behind the page, snowfall with an on/off button, and credits. Remove this block to go back to the plain page.
THEME_CSS = """
body{background:
  radial-gradient(circle at 1px 1px,#b91c1c12 1px,transparent 1.5px) 0 0/28px 28px,
  radial-gradient(900px 420px at 0% 0%,#fee2e2aa 0,transparent 60%),radial-gradient(900px 420px at 100% 0%,#dcfce7aa 0,transparent 60%),
  #fffdf8;background-attachment:fixed}
header{background:linear-gradient(100deg,#7f1d1d,#b91c1c 35%,#15803d 75%,#166534);box-shadow:0 6px 24px #0006;position:relative;z-index:2}
header:after{content:"";position:absolute;left:0;right:0;bottom:-7px;height:10px;pointer-events:none;
  background:radial-gradient(circle,#facc15 3px,transparent 4px) 0 0/36px 10px,radial-gradient(circle,#ef4444 3px,transparent 4px) 12px 0/36px 10px,
  radial-gradient(circle,#22c55e 3px,transparent 4px) 24px 0/36px 10px;animation:xm-twinkle 3s ease-in-out infinite}
@keyframes xm-twinkle{50%{filter:brightness(1.35);opacity:.85}}
.xm-badge{background:#fff3;border:1px solid #fff6;border-radius:99px;padding:3px 10px;font-size:13px;font-weight:700;white-space:nowrap}
.xm-ticker{position:relative;z-index:2;background:#052e16;color:#fde68acc;overflow:hidden;white-space:nowrap;font-size:13px;font-weight:500;
  letter-spacing:.03em;border-bottom:1px solid #facc1566;margin-top:7px}
.xm-ticker div{display:inline-block;padding:6px 0;animation:xm-scroll 120s linear infinite}
.xm-ticker:hover div{animation-play-state:paused}
.xm-ticker span{padding:0 22px}
.xm-ticker span+span:before{content:"✦";color:#facc1580;margin-right:44px;margin-left:-22px}
@keyframes xm-scroll{from{transform:translateX(0)}to{transform:translateX(-50%)}}
/* background names: five faint, slow lines of letter-spaced small caps */
.xm-wall{position:fixed;inset:0;pointer-events:none;z-index:0;overflow:hidden}
.xm-row{position:absolute;left:0;white-space:nowrap;font:500 15px/1 Georgia,"Times New Roman",serif;font-variant:small-caps;
  letter-spacing:.5em;color:#7f1d1d;opacity:.26}
.xm-row.g{color:#166534}
.xm-row div{display:inline-block;animation:xm-scroll 360s linear infinite}
.xm-row.rev div{animation-direction:reverse}
.xm-row i{font-style:normal;padding:0 1.6em;opacity:.6}
/* credits under the ticker: still, centred, gold hairlines */
.xm-hero{position:relative;z-index:1;text-align:center;padding:22px 16px 6px;color:#991b1b}
.xm-hero .n{display:inline-flex;align-items:center;gap:18px;font:400 clamp(18px,2.2vw,26px)/1.2 Georgia,"Times New Roman",serif;
  font-variant:small-caps;letter-spacing:.18em}
.xm-hero .n:before,.xm-hero .n:after{content:"";width:clamp(30px,8vw,110px);height:1px;background:linear-gradient(90deg,transparent,#ca8a04)}
.xm-hero .n:after{transform:scaleX(-1)}
.xm-hero .n b{font-weight:400;color:#7f1d1d}
.xm-hero .n em{font-style:normal;color:#ca8a04;font-size:.7em}
.xm-rib{position:relative;display:inline-block;margin:6px 0 14px;padding:9px 38px 10px;color:#fff;
  background:linear-gradient(180deg,#dc2626,#991b1b);box-shadow:inset 0 2px 0 #facc15,inset 0 -2px 0 #facc15,0 8px 20px #7f1d1d40;
  font:400 clamp(22px,2.6vw,30px)/1.1 Georgia,"Times New Roman",serif;letter-spacing:.06em}
.xm-hero .xm-rib small{display:block;margin:0 0 2px;font:600 10px/1 system-ui,sans-serif;letter-spacing:.4em;text-transform:uppercase;color:#fde68a}
.xm-rib:before,.xm-rib:after{content:"";position:absolute;top:10px;width:34px;height:100%;background:#7f1d1d;z-index:-1;
  clip-path:polygon(0 0,100% 0,100% 100%,0 100%,28% 50%)}
.xm-rib:before{left:-24px} .xm-rib:after{right:-24px;transform:scaleX(-1)}
.xm-holly{display:block;margin:0 auto -6px;position:relative;z-index:2}
.xm-hero small{display:block;margin-top:6px;font-size:12px;letter-spacing:.3em;text-transform:uppercase;color:#166534}
main,footer{position:relative;z-index:1}
.t0{background:linear-gradient(135deg,#b91c1c,#7f1d1d)} .t1{background:linear-gradient(135deg,#15803d,#166534)}
.t2{background:linear-gradient(135deg,#ca8a04,#a16207)} .t3{background:linear-gradient(135deg,#dc2626,#9f1239)}
.t4{background:linear-gradient(135deg,#0f766e,#115e59)}
.tile,.card,.list{box-shadow:0 8px 24px #7f1d1d1f}
.card{border-image:linear-gradient(90deg,#b91c1c,#facc15,#15803d,#facc15,#b91c1c) 1 0 0 0}
#map{border:6px solid #dc2626;border-image:repeating-linear-gradient(45deg,#dc2626 0 12px,#fff 12px 24px) 6;box-shadow:0 8px 28px #7f1d1d2e}
#rs{background:linear-gradient(135deg,#b91c1c,#15803d)!important}
.pager button.on{background:linear-gradient(135deg,#b91c1c,#15803d)}
.xm-credits{margin:6px auto 0;display:inline-block;font:400 14px/1.6 Georgia,"Times New Roman",serif;letter-spacing:.06em;color:#7f1d1d}
.xm-credits b{font-weight:400;color:#14532d}
#xm-snow{position:fixed;inset:0;pointer-events:none;z-index:900}
#xm-toggle{position:fixed;right:14px;bottom:14px;z-index:901;border-radius:99px;background:#fff;border:1px solid #fecaca;color:#7f1d1d;box-shadow:0 4px 14px #7f1d1d22;font-size:13px}
@media (prefers-reduced-motion:reduce){.xm-ticker div,.xm-row div,header:after{animation:none}}
"""

_NAMES = ["Phanindra", "Tomi", "Alex", "nerdconf", "Merry Shipmas", "Fetch.ai", "ASI:One", "Namma Bengaluru"]


def _wall_row(top: str, names: list[str], rev: bool, extra: str = "") -> str:
    seq = "".join(f"<span>{n}</span><i>✦</i>" for n in names)
    return f'<div class="xm-row{" rev" if rev else ""} {extra}" style="top:{top}"><div>' + seq * 8 + "</div></div>"


THEME_WALL = ('<div class="xm-wall" aria-hidden="true">'
              + "".join(_wall_row(top, _NAMES[k:] + _NAMES[:k], k % 2 == 1, "g" if k % 2 else "")
                      for k, top in enumerate(("18%", "36%", "54%", "72%", "90%")))
              + "</div>")

THEME_TOP = """<div class="xm-ticker" aria-label="Credits"><div>""" + "".join(
    f"<span>{t}</span>" for t in (
        "Merry Shipmas 2026", "Built by Phanindra", "A nerdconf hackathon", "With thanks to Tomi &amp; Alex",
        "CityPulse: civic issues in six Indian cities, merged and ranked", "Powered by Fetch.ai uAgents and ASI:One",
        "Happy holidays, Namma Bengaluru")) * 4 + "</div></div>" + THEME_WALL + (
    '<div class="xm-hero">'
    '<svg class="xm-holly" width="64" height="26" viewBox="0 0 64 26" aria-hidden="true">'
    '<path d="M32 15C24 4 12 2 2 6c5 2 6 6 4 9 6-2 10 1 11 5 3-4 9-5 15-5z" fill="#15803d"/>'
    '<path d="M32 15c8-11 20-13 30-9-5 2-6 6-4 9-6-2-10 1-11 5-3-4-9-5-15-5z" fill="#166534"/>'
    '<circle cx="28" cy="16" r="4" fill="#dc2626"/><circle cx="36" cy="16" r="4" fill="#b91c1c"/><circle cx="32" cy="10" r="4" fill="#ef4444"/></svg>'
    '<div class="xm-rib"><small>Built by</small>Phanindra</div><br>'
    '<div class="n"><b>with Tomi</b><em>✦</em><b>Alex</b></div>'
    "<small>nerdconf · Merry Shipmas 2026</small></div>")

THEME_FOOT = """<div class="xm-credits">Merry Shipmas 2026 · <b>Built by Phanindra</b> · with thanks to Tomi &amp; Alex
· a nerdconf hackathon</div>"""

SNOW_JS = r"""
(function(){
const c=document.getElementById('xm-snow'), btn=document.getElementById('xm-toggle'); if(!c) return;
const x=c.getContext('2d'); let on, flakes=[], raf=0, W=0, H=0, wind=0, t=0; const dpr=Math.min(2,devicePixelRatio||1);
try{ on=localStorage.getItem('xm_snow'); }catch(e){}
on = on ? on==='1' : !matchMedia('(prefers-reduced-motion: reduce)').matches;
// pre-drawn sprites: soft round flakes and six-armed crystals, white with a cool shadow so they read on a light page
const sprite=(kind,R)=>{ const s=document.createElement('canvas'), P=R*2+8; s.width=s.height=P*dpr; const g=s.getContext('2d');
  g.scale(dpr,dpr); g.translate(P/2,P/2); g.shadowColor='rgba(70,100,150,.45)'; g.shadowBlur=3;
  if(kind===0){ const r=g.createRadialGradient(0,0,0,0,0,R); r.addColorStop(0,'#fff'); r.addColorStop(.6,'rgba(255,255,255,.95)'); r.addColorStop(1,'rgba(225,235,250,.0)');
    g.fillStyle=r; g.beginPath(); g.arc(0,0,R,0,6.283); g.fill(); }
  else{ g.strokeStyle='#fff'; g.lineCap='round'; g.lineWidth=Math.max(1.2,R/6);
    for(let k=0;k<6;k++){ g.save(); g.rotate(k*Math.PI/3); g.beginPath(); g.moveTo(0,0); g.lineTo(0,-R);
      g.moveTo(0,-R*.55); g.lineTo(-R*.28,-R*.8); g.moveTo(0,-R*.55); g.lineTo(R*.28,-R*.8); g.stroke(); g.restore(); } }
  return {img:s,P}; };
const SPR=[sprite(0,3),sprite(0,4.5),sprite(0,6),sprite(1,7),sprite(1,10),sprite(1,13)];
const size=()=>{ W=innerWidth; H=innerHeight; c.width=W*dpr; c.height=H*dpr; c.style.width=W+'px'; c.style.height=H+'px'; x.setTransform(dpr,0,0,dpr,0,0); };
const one=y=>{ const z=Math.random(), crystal=Math.random()<.28, i=crystal?3+(z*3|0):(z*3|0);
  return {x:Math.random()*W,y:y??Math.random()*H,s:SPR[i],z,v:.35+z*.9,sw:Math.random()*6.28,ss:.004+Math.random()*.01,
          rot:Math.random()*6.28,vr:(Math.random()-.5)*.012,a:.55+z*.45}; };
const make=()=>{ const n=Math.min(85,Math.round(W*H/18000)); flakes=Array.from({length:n},()=>one()); };
const tick=()=>{ t+=.003; wind=Math.sin(t)*.35; x.clearRect(0,0,W,H);
  for(const f of flakes){ f.sw+=f.ss; f.y+=f.v; f.x+=Math.sin(f.sw)*.45+wind*(.4+f.z); f.rot+=f.vr;
    if(f.y>H+20){ Object.assign(f,one(-20)); } if(f.x>W+20) f.x=-20; else if(f.x<-20) f.x=W+20;
    x.globalAlpha=f.a; x.save(); x.translate(f.x,f.y); x.rotate(f.rot); x.drawImage(f.s.img,-f.s.P/2,-f.s.P/2,f.s.P,f.s.P); x.restore(); }
  x.globalAlpha=1; raf=requestAnimationFrame(tick); };
const set=v=>{ on=v; try{localStorage.setItem('xm_snow',v?'1':'0');}catch(e){}
  btn.textContent=v?'❄️ Snow on':'❄️ Snow off'; btn.setAttribute('aria-pressed',v); cancelAnimationFrame(raf); x.clearRect(0,0,W,H); if(v){ make(); tick(); } };
document.addEventListener('visibilitychange',()=>{ cancelAnimationFrame(raf); if(on&&!document.hidden) tick(); });
addEventListener('resize',()=>{ size(); if(on) make(); });
btn.onclick=()=>set(!on); size(); set(on);
})();
"""

HEAD = HEAD.replace("</style>", THEME_CSS.replace("{", "{{").replace("}", "}}") + "</style>", 1)
HEAD = HEAD.replace("Not an official city service.</p>",
                    'Not an official city service.</p><span class="xm-badge">🎄 Merry Shipmas edition</span>', 1)
HEAD = HEAD + THEME_TOP.replace("{", "{{").replace("}", "}}")
FOOT = FOOT.replace("<footer>", "<footer>" + THEME_FOOT + "<br><br>", 1).replace(
    "</footer>", '</footer><canvas id="xm-snow" aria-hidden="true"></canvas>'
    '<button id="xm-toggle" type="button" title="Turn snow on or off">❄️ Snow</button><script>' + SNOW_JS + "</script>", 1)
# ---- end Merry Shipmas theme ---------------------------------------------------------


# ---- Merry Shipmas credits + demo video ----------------------------------------------
AGENTVERSE_PROFILE = ("https://agentverse.ai/agents/details/"
                      "agent1qthq4682l33z7uuachj4v7ky7s9x7p0xdasd6q3g45yg6z4y27zpsg262lu/profile")
CREDITS = ('<div class="ms-credits">Built for Merry Shipmas 2026 — Fetch.ai × ASI:One.<br>'
           'Agent code: <a href="https://github.com/phani06041/CityPulse" target="_blank" rel="noopener">'
           'github.com/phani06041/CityPulse</a> · Agent profile: <a href="' + AGENTVERSE_PROFILE +
           '" target="_blank" rel="noopener">Agentverse</a></div>')


# Paste the voiced YouTube link here, or set DEMO_VIDEO_URL on Render (no code change).
DEFAULT_DEMO_VIDEO = ""


def _youtube_id(url: str) -> str:
    """The 11-character video id from any usual YouTube link, or ""."""
    m = re.search(r"(?:youtu\.be/|[?&]v=|/(?:embed|shorts|live)/)([A-Za-z0-9_-]{11})", url or "")
    return m.group(1) if m else ""


def demo_video_html() -> str:
    """'Watch the demo' block. A YouTube link in DEMO_VIDEO_URL (Render env) wins; otherwise the mp4 in static/demo/."""
    vid = _youtube_id(os.environ.get("DEMO_VIDEO_URL", DEFAULT_DEMO_VIDEO))
    player = (f'<iframe src="https://www.youtube-nocookie.com/embed/{vid}?rel=0" title="CityPulse demo video" loading="lazy" '
              'allow="accelerometer; encrypted-media; gyroscope; picture-in-picture; fullscreen" allowfullscreen></iframe>'
              if vid else
              '<video controls playsinline preload="none" poster="/demo/citypulse-demo-poster.jpg">'
              '<source src="/demo/citypulse-demo.mp4" type="video/mp4"></video>')
    return f'<section class="ms-demo" id="demo"><h2>🎬 Watch the demo</h2><div class="ms-frame">{player}</div></section>'


MS_CSS = """
.ms-credits{margin:4px auto 0;max-width:720px;line-height:1.7}
.ms-credits a{color:#7c3aed;font-weight:600}
.ms-demo{margin:22px 0}.ms-demo h2{margin:0 0 10px;font-size:20px}
.ms-frame{position:relative;aspect-ratio:16/9;border-radius:16px;overflow:hidden;background:#000;box-shadow:0 10px 30px #0002}
.ms-frame iframe,.ms-frame video{position:absolute;inset:0;width:100%;height:100%;border:0;display:block}
"""
HEAD = HEAD.replace("</style>", MS_CSS.replace("{", "{{").replace("}", "}}") + "</style>", 1)
FOOT = FOOT.replace("</footer>", "<br><br>" + CREDITS + "</footer>", 1)
# ---- end credits ---------------------------------------------------------------------

TILES_JS = """
function cpTiles(map){
  // OpenStreetMap's own tiles: free, no API key.
  const t=L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',
    {maxZoom:19,keepBuffer:4,attribution:'© OpenStreetMap contributors'});
  // Tester note (v4): the tiles can take ~10 s, so say the map is loading instead of showing a blank box.
  const box=map.getContainer(),chip=document.createElement('div');
  chip.className='maploading';chip.setAttribute('role','status');chip.innerHTML='<span></span>Loading the map… incidents are in the list meanwhile';
  box.appendChild(chip);
  const done=()=>chip.classList.add('gone');
  t.on('load',done);setTimeout(done,20000);
  t.addTo(map);
}
"""

MAP_JS = """
const COL={CRITICAL:'#e11d48',HIGH:'#f97316',MEDIUM:'#eab308',LOW:'#16a34a'};
const PRI={CRITICAL:4,HIGH:3,MEDIUM:2,LOW:1};
const CITIES=[{"k": "bengaluru", "n": "Bengaluru", "c": [12.9716, 77.5946], "b": [[12.73, 77.37], [13.18, 77.85]]}, {"k": "hyderabad", "n": "Hyderabad", "c": [17.385, 78.4867], "b": [[17.2, 78.2], [17.6, 78.7]]}, {"k": "chennai", "n": "Chennai", "c": [13.0827, 80.2707], "b": [[12.85, 80.05], [13.25, 80.35]]}, {"k": "mumbai", "n": "Mumbai", "c": [19.076, 72.8777], "b": [[18.88, 72.77], [19.3, 73.05]]}, {"k": "delhi", "n": "Delhi", "c": [28.6139, 77.209], "b": [[28.4, 76.83], [28.89, 77.35]]}, {"k": "pune", "n": "Pune", "c": [18.5204, 73.8567], "b": [[18.4, 73.7], [18.7, 74.05]]}];
const cityOf=i=>(CITIES.find(c=>i.lat>=c.b[0][0]&&i.lat<=c.b[1][0]&&i.lon>=c.b[0][1]&&i.lon<=c.b[1][1])||{}).k||'';
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let map=null, layer=null;
let view=null; try{ view=JSON.parse(sessionStorage.getItem('cpView')||'null'); }catch(e){}
if(window.L){ map=L.map('map',{preferCanvas:true}).setView(view?view.c:[12.9716,77.5946],view?view.z:11); cpTiles(map); layer=L.layerGroup().addTo(map);
  map.on('moveend',()=>{ const c=map.getCenter(); try{ sessionStorage.setItem('cpView',JSON.stringify({c:[c.lat,c.lng],z:map.getZoom()})); }catch(e){} }); }
else { document.getElementById('map').innerHTML='<div class="mapfail">🗺️ The map could not load in this view. <a href="/" target="_blank" rel="noopener">Open CityPulse in a new tab ↗</a></div>'; }
const ago=t=>{const m=(Date.now()/1000-t)/60; return m<60?Math.max(1,Math.round(m))+' min ago':m<1440?Math.round(m/60)+' h ago':Math.round(m/1440)+' d ago';};
fetch('/api/incidents',{cache:'no-store'}).then(r=>r.json()).then(items=>{
  const list=document.getElementById('list'), pager=document.getElementById('pager'), $=id=>document.getElementById(id);
  if(!items.length) return;  // keep the server-rendered list
  const tools=$('tools'); tools.hidden=false;
  const cats=[...new Map(items.map(i=>[i.category,i.emoji+' '+i.label])).entries()];
  $('fcat').insertAdjacentHTML('beforeend',cats.map(([k,v])=>`<option value="${esc(k)}">${esc(v)}</option>`).join(''));
  const saved=JSON.parse(localStorage.getItem('cpTools')||'{}'); try{ for(const k in saved){ const el=$(k); if(el){ if(el.type==='checkbox') el.checked=saved[k]; else el.value=saved[k]; } } }catch(e){}
  const SORT={priority:(a,b)=>b.score-a.score||b.last_seen-a.last_seen, new:(a,b)=>b.last_seen-a.last_seen, old:(a,b)=>a.first_seen-b.first_seen,
    sev:(a,b)=>b.severity-a.severity||(PRI[b.priority]||0)-(PRI[a.priority]||0), reports:(a,b)=>b.reports-a.reports||b.last_seen-a.last_seen,
    place:(a,b)=>a.place.localeCompare(b.place), ward:(a,b)=>(a.ward||'~').localeCompare(b.ward||'~')||b.score-a.score};
  const MK={}; const wide=()=>window.matchMedia('(min-width:961px)').matches;
  const split=$('split'), vt=$('vt');
  const setView=v=>{ split.classList.toggle('v-list',v==='list'); split.classList.toggle('v-map',v==='map');
    vt.querySelectorAll('button').forEach(b=>b.classList.toggle('on',b.dataset.v===v)); try{localStorage.setItem('cpView2',v);}catch(e){}
    if(v==='map'&&map) setTimeout(()=>map.invalidateSize(),50); };
  vt.querySelectorAll('button').forEach(b=>b.onclick=()=>setView(b.dataset.v));
  setView(new URLSearchParams(location.search).get('view')||(()=>{try{return localStorage.getItem('cpView2')}catch(e){return null}})()||'list');
  const hl=(code,on)=>{ const m=MK[code]; if(m){ m.setStyle({weight:on?5:2,color:on?'#111827':'#fff'}); if(on) m.bringToFront(); } };
  const row=i=>{ const d=document.createElement('a'); d.className='row r'+i.priority; d.href='/incident/'+encodeURIComponent(i.code); d.style.textDecoration='none'; d.style.color='inherit';
    d.dataset.code=i.code; d.onmouseenter=()=>hl(i.code,true); d.onmouseleave=()=>hl(i.code,false);
    d.innerHTML=`<span class="emo">${esc(i.emoji)}</span><span class="grow"><b>${esc(i.label)}</b> · ${esc(i.place)}
      <span class="mut">${i.ward?'· '+esc(i.ward):''} · ${ago(i.last_seen)}</span></span>
      <span class="mut">${i.reports} report${i.reports>1?'s':''}</span>
      ${(i.status==='resolved'||i.status==='fixed')?'<span class="pill demo">fixed</span>':''}${i.demo?'<span class="pill demo">demo</span>':''}<span class="pill ${esc(i.priority)}">${esc(i.priority)}</span><button type="button" class="fly" title="Show on map" aria-label="Show ${esc(i.code)} on the map">📍</button>`;
    d.querySelector('.fly').onclick=e=>{ e.preventDefault(); e.stopPropagation(); if(!map||!MK[i.code]) return;
      if(!wide()) setView('map'); map.flyTo([i.lat,i.lon],Math.max(map.getZoom(),15),{duration:.6}); setTimeout(()=>MK[i.code].openPopup(),650); };
    return d; };
  let rows=[], fitted=!!view;  // a saved view (coming back from an incident) wins over auto-fit
  const PER=10;
  const show=p=>{ const pages=Math.ceil(rows.length/PER); list.replaceChildren(...rows.slice(p*PER,(p+1)*PER).map(row));
    if(!rows.length) list.innerHTML='<div class="row mut">Nothing matches these filters.</div>';
    if(pages<2){ pager.innerHTML=''; return; }
    let h=`<button ${p?'':'disabled'} data-p="${p-1}">‹ Prev</button>`;
    for(let k=0;k<pages;k++){ if(pages>7&&k>1&&k<pages-2&&Math.abs(k-p)>1){ if(!h.endsWith('…</span>')) h+='<span class="mut">…</span>'; continue; }
      h+=`<button class="${k===p?'on':''}" data-p="${k}">${k+1}</button>`; }
    h+=`<button ${p<pages-1?'':'disabled'} data-p="${p+1}">Next ›</button><span class="mut">${p*PER+1}–${Math.min(rows.length,(p+1)*PER)} of ${rows.length}</span>`;
    pager.innerHTML=h;
    pager.querySelectorAll('button[data-p]').forEach(b=>b.onclick=()=>{ show(+b.dataset.p); list.scrollIntoView({behavior:'smooth',block:'start'}); }); };
  const apply=(moved)=>{ const cy=$('fcity').value, q=$('q').value.trim().toLowerCase(), c=$('fcat').value, pr=$('fpri').value, st=$('fst').value, hd=$('fdemo').checked;
    try{ localStorage.setItem('cpTools',JSON.stringify({fcity:cy,sort:$('sort').value,fcat:c,fpri:pr,fst:st,fdemo:hd})); }catch(e){}
    rows=items.filter(i=>(!cy||cityOf(i)===cy)&&(!c||i.category===c)&&(!pr||i.priority===pr)&&(!st||(st==='open'?i.status==='open':i.status!=='open'))&&(!hd||!i.demo)
      &&(!q||(i.place+' '+i.ward+' '+i.code+' '+i.label).toLowerCase().includes(q))).sort(SORT[$('sort').value]||SORT.priority);
    $('count').textContent=rows.length===items.length?`${items.length} incidents`:`${rows.length} of ${items.length}`;
    if(layer){ layer.clearLayers(); for(const k in MK) delete MK[k]; const pts=[];
      rows.forEach(i=>{ const r=6+Math.min(i.reports,8)*2;
        const mk=L.circleMarker([i.lat,i.lon],{radius:r,color:'#fff',fillColor:COL[i.priority]||'#7c3aed',fillOpacity:.85,weight:2});
        MK[i.code]=mk;
        mk.on('click',()=>{ const el=list.querySelector(`[data-code="${CSS.escape(i.code)}"]`); list.querySelectorAll('.row.hl').forEach(x=>x.classList.remove('hl'));
          if(el){ el.classList.add('hl'); if(wide()) el.scrollIntoView({behavior:'smooth',block:'nearest'}); } });
        mk.addTo(layer).bindPopup(`<b>${esc(i.emoji)} ${esc(i.label)}</b> · ${esc(i.code)}<br>${esc(i.place)}<br>
           ${esc(i.priority)} · ${i.reports} report${i.reports>1?'s':''}${i.demo?' · demo':''}<br><a href="/incident/${esc(i.code)}">Open</a>`);
        pts.push([i.lat,i.lon]); });
      // Tester note (v4): with "All cities" the map opened over all of India. Zoom to the chosen city, or the busiest one.
      let C=CITIES.find(x=>x.k===cy);
      if(!C){ const n={}; rows.forEach(i=>{const k=cityOf(i); if(k) n[k]=(n[k]||0)+1;});
        const top=Object.keys(n).sort((a,b)=>n[b]-n[a])[0]; C=CITIES.find(x=>x.k===top)||CITIES[0]; }
      if(moved===true||!fitted){ const inC=pts.filter(p=>p[0]>=C.b[0][0]&&p[0]<=C.b[1][0]&&p[1]>=C.b[0][1]&&p[1]<=C.b[1][1]);
        if(inC.length) map.fitBounds(inC,{padding:[30,30],maxZoom:14}); else map.fitBounds(C.b); fitted=true; } }
    show(0); };
  ['sort','fcat','fpri','fst','fdemo'].forEach(id=>$(id).onchange=apply); $('fcity').onchange=()=>apply(true); $('q').oninput=apply;
  // Stat tiles double as quick filters.
  const TF={hp:()=>{ $('fst').value='open'; $('fpri').value=''; $('sort').value='priority'; },
            dup:()=>{ $('sort').value='reports'; }, all:()=>{ ['fcat','fpri','fst','q'].forEach(id=>$(id).value=''); $('sort').value='priority'; }};
  document.querySelectorAll('.tile').forEach(t=>{ const k=t.textContent.toLowerCase(); const f=/high priority/.test(k)?'hp':/duplicate/.test(k)?'dup':/total|unique/.test(k)?'all':'';
    if(!f) return; t.dataset.f=f; t.tabIndex=0; t.title='Show these in the list';
    t.onclick=()=>{ TF[f](); apply(); if(!wide()) setView('list'); split.scrollIntoView({behavior:'smooth',block:'start'}); }; });
  apply();
});
"""


class WebReport(BaseModel):
    text: str = ""
    where: str = ""
    lat: float | None = None
    lon: float | None = None
    image: str | None = None      # data:image/jpeg;base64,... (resized in the browser)
    client_id: str = ""           # random id kept in the browser, so repeat reports merge
    city: str = ""                # key from citypulse.cities (blank = Bengaluru)


_RATE: dict[str, deque] = defaultdict(deque)
_RATE_MAX, _RATE_WINDOW = 20, 3600
_MAX_IMAGE_CHARS = 4_000_000   # ~3 MB of base64


def _rate_ok(key: str) -> bool:
    q, now = _RATE[key], time.time()
    while q and now - q[0] > _RATE_WINDOW:
        q.popleft()
    if len(q) >= _RATE_MAX:
        return False
    q.append(now)
    return True


@app.post("/api/report")
async def web_report(body: WebReport, request: Request):
    """Same pipeline as the ASI:One agent, for people testing from the browser."""
    ip = (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "")).split(",")[0].strip()
    if not _rate_ok(ip or "anon"):
        raise HTTPException(429, "Too many reports from here. Try again in an hour.")
    text = (body.text or "").strip()[:500]
    where = (body.where or "").strip()[:200]
    if body.lat is not None and body.lon is not None and cities.for_point(body.lat, body.lon):
        where = f"{where} {body.lat:.5f}, {body.lon:.5f}".strip()
    city = cities.BY_KEY.get(body.city or "")
    if where and city and city is not cities.DEFAULT and not cities.mentioned(where) \
            and not (body.lat is not None and body.lon is not None and cities.for_point(body.lat, body.lon)):
        where = f"{where}, {city.name}"
    image = body.image if body.image and body.image.startswith("data:image/") else None
    if image and len(image) > _MAX_IMAGE_CHARS:
        raise HTTPException(413, "Photo too large. Try a smaller one.")
    if not text and not image:
        raise HTTPException(400, "Describe the issue or add a photo.")
    if not where:
        raise HTTPException(400, "Say where it is: a landmark and area, or tap My location.")
    sender = "web:" + (body.client_id or ip or "anon")[:64]
    res = await pipeline.run_specialist_task(text, image_url=image, sender=sender, where=where)
    inc_id = res.get("incident_id")
    return {"text": res.get("text", ""), "model": res.get("model"), "latency_ms": res.get("latency_ms"),
            "incident": store.code(inc_id) if inc_id else None, "merged": res.get("merged", False),
            "needs_place": bool(res.get("needs_place")), "place_tried": res.get("place_tried") or ""}


class AgentChat(BaseModel):
    text: str = ""
    image_url: str | None = None
    sender: str = ""


_AGENT_RATE: dict[str, deque] = defaultdict(deque)


@app.post("/api/agent-chat")
async def agent_chat(body: AgentChat, request: Request):
    """Backend for the thin CityPulse agent hosted on Agentverse (see agentverse_hosted/agent.py).

    Same pipeline and same database as the mailbox agent, so reports from both merge."""
    key = request.headers.get("x-citypulse-key", "")
    if not config.AGENT_CHAT_KEY or not hmac.compare_digest(key, config.AGENT_CHAT_KEY):
        raise HTTPException(403, "Bad or missing X-CityPulse-Key")
    sender = (body.sender or "anon").strip()[:128]
    q, now = _AGENT_RATE[sender], time.time()
    while q and now - q[0] > 3600:
        q.popleft()
    if len(q) >= 60:
        return {"reply": f"🏙️ **{pipeline.AGENT_NAME}**\n\nThat's a lot of reports in an hour. Please try again later."}
    q.append(now)
    text = (body.text or "").strip()[:1000]
    image = body.image_url if body.image_url and body.image_url.startswith(("https://", "http://")) else None
    if not text and not image:
        return {"reply": ""}
    track_shipmas_user(sender)
    res = await pipeline.run_specialist_task(text, image_url=image, sender=sender)
    return {"reply": res.get("text", ""), "latency_ms": res.get("latency_ms"),
            "incident": store.code(res["incident_id"]) if res.get("incident_id") else None}


class AdminAction(BaseModel):
    action: str  # delete | demo | undemo | fixed | open
    note: str = ""  # optional public note on the timeline, e.g. "Cleared by BBMP SWM crew"


@app.post("/api/admin/incident/{code}")
def admin_incident(code: str, body: AdminAction, request: Request):
    """Moderation: curl -X POST $URL/api/admin/incident/CP-1003 -H "X-Admin-Token: $TOKEN"
    -H 'content-type: application/json' -d '{"action":"delete"}'"""
    token = request.headers.get("x-admin-token", "")
    if not config.ADMIN_TOKEN or not hmac.compare_digest(token, config.ADMIN_TOKEN):
        raise HTTPException(403, "Admin token missing or wrong")
    inc = _load(code)
    act = body.action.lower().strip()
    if act == "delete":
        store.delete_incident(inc["id"])
    elif act in ("demo", "undemo"):
        store.update_incident(inc["id"], {"is_demo": 1 if act == "demo" else 0})
    elif act in ("fixed", "open"):
        fields = {"status": act}
        if act == "open" and inc["status"] != "open":
            fields["recurring_count"] = int(inc.get("recurring_count") or 0) + 1   # came back after a fix
        store.update_incident(inc["id"], fields)
        store.add_update(inc["id"], "fixed" if act == "fixed" else "reopened", body.note.strip())
    else:
        raise HTTPException(400, "action must be delete, demo, undemo, fixed or open")
    return {"ok": True, "code": store.code(inc["id"]), "action": act}


@app.get("/photo/{key}")
def photo(key: str):
    got = store.get_photo(key) if re.fullmatch(r"[0-9a-f]{24}", key) else None
    if not got:
        raise HTTPException(404, "Photo not found")
    mime, data = got
    return Response(content=data, media_type=mime, headers={"Cache-Control": "public, max-age=86400"})


@app.get("/map/{code}.png")
async def map_png(code: str):
    inc = _load(code)
    png = await staticmap.render(inc["id"])
    return Response(png, media_type="image/png", headers={"Cache-Control": "public, max-age=300"})


@app.get("/api/reverse")
async def web_reverse(lat: float, lon: float):
    """Readable place for 'Use my location' (covered cities only)."""
    city = cities.for_point(lat, lon)
    if not city:
        return {"place": "", "city": ""}
    return {"place": await geocode.reverse(lat, lon), "city": city.key}


REPORT_FORM = """
<div class="card" id="report">
  <h2 style="margin:0 0 4px">📣 Report an issue</h2>
  <p class="mut" style="margin:0 0 10px">Pothole, garbage or a broken streetlight in Bengaluru, Hyderabad, Chennai, Mumbai, Delhi or Pune? Same agent as
  <a href="https://asi1.ai/ai/citypulse-bengaluru" target="_blank" rel="noopener">@citypulse-bengaluru on ASI:One</a>. Reports of the same problem get merged.</p>
  <form id="rf" method="post" action="/report">
    <textarea id="rt" name="text" rows="2" maxlength="500" placeholder="What's wrong? e.g. Big pothole, two-wheelers swerving" style="width:100%;font:inherit;padding:8px;border-radius:8px;border:1px solid var(--line)"></textarea>
    <div class="smp"><span class="lbl">Try a sample:</span><button type="button" class="chip" data-t="Big pothole, two-wheelers swerving" data-w="near Silk Board junction" data-c="bengaluru">🕳️ Pothole<small>Bengaluru</small></button><button type="button" class="chip" data-t="Garbage pile spilling onto the road" data-w="80 Feet Road, Koramangala 4th Block" data-c="bengaluru">🗑️ Garbage<small>Bengaluru</small></button><button type="button" class="chip" data-t="Streetlight not working, very dark at night" data-w="BDA Complex, HSR Layout" data-c="bengaluru">💡 Streetlight<small>Bengaluru</small></button><button type="button" class="chip" data-t="Knee-deep water after rain, cars stalling" data-w="near Hitech City metro, Madhapur" data-c="hyderabad">🌊 Waterlogging<small>Hyderabad</small></button><button type="button" class="chip" data-t="Footpath slabs broken, people walking on the road" data-w="T Nagar bus stand" data-c="chennai">🚶 Broken footpath<small>Chennai</small></button><button type="button" class="chip" data-t="Overflowing bin near the station, smells bad" data-w="outside Andheri station west" data-c="mumbai">🗑️ Garbage<small>Mumbai</small></button></div>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin:8px 0">
      <select id="rc" name="city" aria-label="City" style="font:inherit;padding:8px;border-radius:8px;border:1px solid var(--line)"><option value="bengaluru">Bengaluru</option><option value="hyderabad">Hyderabad</option><option value="chennai">Chennai</option><option value="mumbai">Mumbai</option><option value="delhi">Delhi</option><option value="pune">Pune</option></select>
      <input id="rw" name="where" maxlength="200" placeholder="Where? Landmark + area, e.g. near Silk Board junction" style="flex:1;min-width:220px;font:inherit;padding:8px;border-radius:8px;border:1px solid var(--line)">
      <button type="button" id="loc" title="Use my location">📍 My location</button>
      <label class="mut" style="display:flex;align-items:center;gap:6px;cursor:pointer"><input type="file" id="rp" accept="image/*"> 📷 Photo (optional)</label>
    </div>
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      <button type="submit" id="rs" style="background:var(--acc);color:#fff;border-color:var(--acc)">Send report</button>
      <button type="button" id="asi" title="Copies your report and opens CityPulse on ASI:One" style="background:#111;color:#fff;border-color:#111">💬 Raise on ASI:One</button>
      <span class="mut" id="rmsg"></span>
    </div>
  </form>
  <div id="rout" style="display:none;margin-top:12px"></div>
</div>"""

REPORT_JS = r"""
const escR=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
(function(){
const $=id=>document.getElementById(id); let lat=null, lon=null, img=null;
let cid; try{cid=localStorage.getItem('cp_cid')||(Math.random().toString(36).slice(2)+Date.now().toString(36)); localStorage.setItem('cp_cid',cid);}catch(e){cid=Math.random().toString(36).slice(2);}
document.querySelectorAll('#rf [data-t]').forEach(a=>a.onclick=e=>{e.preventDefault(); $('rt').value=a.dataset.t; $('rw').value=a.dataset.w; if(a.dataset.c) $('rc').value=a.dataset.c; lat=lon=null; $('rt').focus();});
$('loc').onclick=()=>{ if(!navigator.geolocation){$('rmsg').textContent='Location not available here.';return;}
  $('rmsg').textContent='Getting your location…';
  navigator.geolocation.getCurrentPosition(async p=>{lat=p.coords.latitude; lon=p.coords.longitude;
      const coords=`${lat.toFixed(5)}, ${lon.toFixed(5)}`; $('rw').value=coords; $('rmsg').textContent='📍 Got your location';
      try{ const r=await fetch(`/api/reverse?lat=${lat}&lon=${lon}`); const j=await r.json();
        if(j.place){ $('rw').value=j.place; } if(j.city){ $('rc').value=j.city; } }catch(e){}
    },
    ()=>{$('rmsg').textContent='Could not get your location. Type a landmark instead.';},{timeout:8000});};
$('rw').oninput=()=>{ lat=lon=null; };
$('asi').onclick=async()=>{
  const t=$('rt').value.trim()||'Pothole, two-wheelers swerving', w=$('rw').value.trim();
  const cn=$('rc').options[$('rc').selectedIndex].text; const msg='@citypulse-bengaluru '+t+(w?' at '+w+($('rc').value!=='bengaluru'&&!w.toLowerCase().includes(cn.toLowerCase())?', '+cn:''):'');
  let copied=false; try{ await navigator.clipboard.writeText(msg); copied=true; }catch(e){}
  window.open('https://asi1.ai/ai/citypulse-bengaluru','_blank','noopener');
  $('rmsg').textContent=copied?'📋 Copied! Paste it into the ASI:One chat and send (attach a photo there if you have one).'
                              :'Opened ASI:One. Type: '+msg;
};
$('rp').onchange=()=>{ const f=$('rp').files[0]; img=null; if(!f) return;
  const r=new FileReader(); r.onload=()=>{ const im=new Image(); im.onload=()=>{ const s=Math.min(1,1024/Math.max(im.width,im.height));
    const c=document.createElement('canvas'); c.width=im.width*s|0; c.height=im.height*s|0; c.getContext('2d').drawImage(im,0,0,c.width,c.height);
    img=c.toDataURL('image/jpeg',0.82); $('rmsg').textContent='📷 Photo ready'; }; im.src=r.result; }; r.readAsDataURL(f); };
const md=t=>{const e=s=>s.replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  return e(t).replace(/\*\*(.+?)\*\*/g,'<b>$1</b>').replace(/`([^`]+)`/g,'<code>$1</code>')
   .replace(/(https?:\/\/[^\s<]+)/g,'<a href="$1">$1</a>').replace(/\n/g,'<br>');};
$('rf').onsubmit=async e=>{ e.preventDefault(); const t0=Date.now(); $('rs').disabled=true; $('rmsg').textContent='CityPulse is working on it…';
  try{ const r=await fetch('/api/report',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({text:$('rt').value,where:$('rw').value,city:$('rc').value,lat,lon,image:img,client_id:cid})});
    const j=await r.json(); if(!r.ok) throw new Error(j.error||j.detail||('Error '+r.status));
    $('rw').classList.remove('needplace'); $('loc').classList.remove('pulse');
    if(j.needs_place){
      $('rout').style.display='none';
      const tried=j.place_tried?`“${j.place_tried}”`:'that place';
      $('rmsg').innerHTML=`📍 Couldn't find ${escR(tried)} on the map. Add a <b>landmark + area</b>, like <i>near Forum Mall, Koramangala</i> (name the city if it isn't Bengaluru), or tap <b>📍 My location</b>. Then press Send again.`;
      $('rw').classList.add('needplace'); $('loc').classList.add('pulse'); $('rw').focus(); $('rw').select();
      return;
    }
    $('rout').style.display='block'; $('rout').innerHTML='<blockquote>'+md(j.text)+'</blockquote>';
    $('rmsg').textContent=`Done in ${((Date.now()-t0)/1000).toFixed(1)} s`+(j.incident?` · ${j.incident}`:'');
    if(j.incident) setTimeout(()=>location.reload(),6000);
  }catch(err){ $('rmsg').textContent='⚠️ '+err.message; } finally{ $('rs').disabled=false; } };
})();
"""


PER_PAGE = 10
DEMO_PILL = '<span class="pill demo">demo</span>'


def _list_html(items: list[dict], page: int) -> tuple[str, str]:
    """First render of the incident list and pager, so it works even where scripts don't run."""
    if not items:
        return '<div class="row mut">No reports yet. Be the first: use the form above.</div>', ""
    pages = (len(items) + PER_PAGE - 1) // PER_PAGE
    page = max(0, min(page, pages - 1))
    rows = "".join(
        f'<a class="row r{_e(i["priority"])}" href="/incident/{_e(i["code"])}" style="text-decoration:none;color:inherit">'
        f'<span class="emo">{_e(i["emoji"])}</span><span class="grow"><b>{_e(i["label"])}</b> · {_e(i["place"])}'
        f' <span class="mut">{("· " + _e(i["ward"])) if i["ward"] else ""}</span></span>'
        f'<span class="mut">{i["reports"]} report{"s" if i["reports"] > 1 else ""}</span>'
        f'{DEMO_PILL if i["demo"] else ""}'
        f'<span class="pill {_e(i["priority"])}">{_e(i["priority"])}</span></a>'
        for i in items[page * PER_PAGE:(page + 1) * PER_PAGE])
    if pages < 2:
        return rows, ""
    links = "".join(f'<a class="{"on" if k == page else ""}" href="/?page={k + 1}#list">{k + 1}</a>' for k in range(pages))
    prev = f'<a href="/?page={page}#list">‹ Prev</a>' if page else ""
    nxt = f'<a href="/?page={page + 2}#list">Next ›</a>' if page < pages - 1 else ""
    return rows, (f'{prev}{links}{nxt}<span class="mut">{page * PER_PAGE + 1}–{min(len(items), (page + 1) * PER_PAGE)}'
                  f' of {len(items)}</span>')


FRAME_JS = """try{ if(window.top!==window.self){ document.getElementById('framebar').style.display='block'; } }catch(e){
  document.getElementById('framebar').style.display='block'; }"""


@app.get("/", response_class=HTMLResponse)
def index(page: int = 1, msg: str = ""):
    s = store.stats()
    tiles = "".join(
        f'<div class="tile t{n}"><i>{icon}</i><b>{v:,}</b><span>{k}</span></div>'
        for n, (icon, k, v) in enumerate((
            ("📣", "Total reports (incl. duplicates)", s["reports"]),
            ("📍", "Unique incidents", s["total"]),
            ("🔁", "Duplicate reports merged", s["merged"]),
            ("🚨", "High priority, open", s["high"]),
            ("♻️", "Recurring after fix", s["recurring"]))))
    items = [_public(i) for i in store.list_incidents()]
    rows, pager = _list_html(items, page - 1)
    note = f'<div class="card" id="result">{msg}</div>' if msg else ""
    bar = ('<div class="framebar" id="framebar">You\'re seeing CityPulse inside another page. '
           '<a href="/" target="_blank" rel="noopener">Open it full size ↗</a> for the live map and reporting.</div>')
    return HEAD.format(title="CityPulse · Civic issues map for Indian cities") + bar + f"""
<main>{note}{REPORT_FORM}<div class="tiles">{tiles}</div>
<div class="vt" id="vt" role="tablist" aria-label="View"><button type="button" data-v="map" role="tab">🗺️ Map</button><button type="button" data-v="list" role="tab">📋 List</button></div>
<div class="tools" id="tools" hidden>
<select id="fcity" aria-label="City"><option value="">All cities</option><option value="bengaluru">Bengaluru</option><option value="hyderabad">Hyderabad</option><option value="chennai">Chennai</option><option value="mumbai">Mumbai</option><option value="delhi">Delhi</option><option value="pune">Pune</option></select>
<input id="q" type="search" placeholder="Search place, ward or CP-number" aria-label="Search">
<select id="sort" aria-label="Sort"><option value="priority">Sort: Priority</option><option value="new">Newest first</option>
<option value="old">Oldest first</option><option value="sev">Severity</option><option value="reports">Most reports</option>
<option value="place">Place A–Z</option><option value="ward">Ward</option></select>
<select id="fcat" aria-label="Category"><option value="">All issues</option></select>
<select id="fpri" aria-label="Priority"><option value="">All priorities</option><option>CRITICAL</option><option>HIGH</option><option>MEDIUM</option><option>LOW</option></select>
<select id="fst" aria-label="Status"><option value="">Open + fixed</option><option value="open">Open only</option><option value="resolved">Fixed only</option></select>
<label class="mut"><input type="checkbox" id="fdemo"> Real reports only</label>
<span class="mut" id="count"></span></div>
<div class="split" id="split"><div id="map"><noscript><div class="mapfail">🗺️ The live map needs JavaScript. The list has every incident.</div></noscript></div>
<div class="side" id="side"><div class="list" id="list">{rows}</div><div class="pager" id="pager">{pager}</div></div></div>{demo_video_html()}</main>
<script>{FRAME_JS}</script><script>{TILES_JS}</script><script>{MAP_JS}</script><script>{REPORT_JS}</script>""" + FOOT


@app.post("/report", response_class=HTMLResponse)
async def form_report(request: Request):
    """The report form without JavaScript (plain HTML post): text + where, no photo."""
    from urllib.parse import parse_qs

    raw = (await request.body())[:4000].decode("utf-8", "replace")
    form = {k: v[0] for k, v in parse_qs(raw).items()}
    try:
        res = await web_report(WebReport(text=form.get("text", ""), where=form.get("where", ""),
                                         city=form.get("city", "")), request)
    except HTTPException as exc:
        return index(1, f"⚠️ {_e(exc.detail)}")
    code = res.get("incident")
    link = f' <a class="cta" href="/incident/{_e(code)}">Open {_e(code)}</a>' if code else ""
    import re

    body = _e(res.get("text", ""))
    body = re.sub(r"!\[([^\]]*)\]\((https?://[^)\s]+)\)", r'<img src="\2" alt="\1" style="max-width:100%;border-radius:10px">', body)
    body = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', body)
    body = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", body).replace("\n", "<br>")
    return index(1, f"<b>✅ Report received.</b>{link}<blockquote>{body}</blockquote>")


@app.get("/incident/{code}", response_class=HTMLResponse)
def incident_page(code: str):
    inc = _load(code)
    p = _public(inc)
    reps = store.get_reports(inc["id"])
    photos = "".join(f'<a href="{_e(u)}" target="_blank" rel="noopener"><img src="{_e(u)}" alt="report photo" loading="lazy"></a>'
                     for u in (_safe_url(r["image_url"]) for r in reps) if u)
    when = lambda t: datetime.fromtimestamp(t, pipeline.IST).strftime("%d %b %Y, %H:%M")
    tl = "".join(
        f'<li class="ev ev-{_e(e["kind"])}"><span class="mut">{when(e["ts"])}</span> <b>{_e(e["title"])}</b>'
        f'{("<br>" + _e(e["text"])) if e["text"] else ""}</li>'
        for e in _timeline(inc, reps, store.get_updates(inc["id"])))
    if p["status"] == "open":
        tl += '<li class="ev ev-wait"><span class="mut">Now</span> <b>⏳ Waiting for a fix</b><br>' \
              '<span class="mut">No fix has been verified yet. New reports here are added to this issue.</span></li>'
    hist = store.same_spot_history(inc)
    if hist:
        fixes = [h["fixed_at"] for h in hist if h["fixed_at"]]
        lead = (f"Last verified fix here: <b>{_e(when(max(fixes)))}</b>. " if fixes else "No earlier fix verified here. ")
        lead += f"This spot has had {len(hist)} other {_e(p['label'].lower())} report{'s' if len(hist) > 1 else ''}."
        hist_html = lead + '<ul class="hist">' + "".join(
            f'<li><a href="/incident/{_e(store.code(h["id"]))}">{_e(store.code(h["id"]))}</a> · '
            f'{_e(when(h["first_seen"]))} · {h["report_count"]} report{"s" if h["report_count"] > 1 else ""} · '
            f'{"fixed " + _e(when(h["fixed_at"])) if h["fixed_at"] else ("fixed" if _is_fixed(h["status"]) else "open")}</li>'
            for h in hist) + "</ul>"
    else:
        hist_html = (f'<span class="mut">First {_e(p["label"].lower())} report at this spot '
                     f'(within {int(config.DEDUPE_RADIUS_M)} m). No recurrence so far.</span>')
    status = "✅ fixed" if _is_fixed(p["status"]) else "open"
    if p["recurring"]:
        status += f" · ♻️ came back {p['recurring']}× after a fix"
    ward = pipeline._ward_label(inc)
    demo = '<span class="pill demo">demo</span> ' if p["demo"] else ""
    data = json.dumps({"lat": inc["lat"], "lon": inc["lon"], "pr": p["priority"]})
    og = (f'<meta property="og:title" content="{_e(p["code"])} · {_e(p["label"])} · CityPulse">'
          f'<meta property="og:image" content="{_e(staticmap.image_url(inc))}">'
          '<meta name="twitter:card" content="summary_large_image"></head>')
    return HEAD.format(title=f"{p['code']} · {p['label']} · CityPulse").replace("</head>", og, 1) + f"""
<nav class="crumbs"><a class="back" href="/#map" id="back">← Back to map</a><span class="mut">/ {_e(p['code'])}</span>
<a class="cta" href="/#report" style="margin-left:auto">📣 Report an issue</a></nav>
<main>
<div class="card">
  <h2 style="margin:0 0 6px">{_e(p['emoji'])} {_e(p['label'])} · {_e(p['code'])} {demo}<span class="pill {_e(p['priority'])}">{_e(p['priority'])}</span></h2>
  <div>📍 {_e(', '.join(x for x in (p['place'], ward) if x) or 'Pinned location')}</div>
  <div>👥 {p['reports']} report{'s' if p['reports'] > 1 else ''} · first seen {_e(pipeline._date(inc['first_seen']))} · status: {status} · severity {p['severity']}/5</div>
  <div>🏢 Route to: {_e(p['department'])}</div>
  <p style="margin:12px 0 0"><b>Ready-to-file complaint</b> <button onclick="navigator.clipboard.writeText(document.getElementById('c').innerText)">Copy</button></p>
  <blockquote id="c">{_e(inc.get('complaint') or '')}</blockquote>
</div>
<div id="map" style="height:320px"></div>
<div class="card" style="margin-top:14px"><b>Photos</b><div class="photos">{photos or '<span class="mut">No photos yet.</span>'}</div></div>
<div class="card"><b>🕒 Timeline</b><ol class="timeline">{tl}</ol></div>
<div class="card"><b>📍 This spot's history</b><div style="margin-top:6px">{hist_html}</div></div>
<p><a class="back" href="/#map">← Back to map</a></p>
</main>
<script>
// Same-site visitor: go back in history so the map keeps its filters, position and scroll.
document.querySelectorAll('a.back').forEach(a=>a.onclick=e=>{{ try{{ if(document.referrer&&new URL(document.referrer).origin===location.origin
  &&new URL(document.referrer).pathname==='/'&&history.length>1){{ e.preventDefault(); history.back(); }} }}catch(_){{}} }});
{TILES_JS}
const d={data};const COL={{CRITICAL:'#e11d48',HIGH:'#f97316',MEDIUM:'#eab308',LOW:'#16a34a'}};
const map=L.map('map').setView([d.lat,d.lon],17);
cpTiles(map);
L.circle([d.lat,d.lon],{{radius:{int(config.DEDUPE_RADIUS_M)},color:COL[d.pr]||'#555',fillOpacity:.15}}).addTo(map);
L.circleMarker([d.lat,d.lon],{{radius:8,color:COL[d.pr]||'#555',fillOpacity:.8}}).addTo(map);
</script>""" + FOOT


@app.exception_handler(HTTPException)
async def _http_exc(request, exc: HTTPException):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
    return HTMLResponse(HEAD.format(title="Not found · CityPulse")
                        + f'<main><div class="card">{_e(exc.detail)}. <a href="/">Back to the map</a></div></main>'
                        + FOOT, status_code=exc.status_code)
