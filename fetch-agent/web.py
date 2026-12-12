"""Public CityPulse map: FastAPI + Leaflet, no login.

Routes: /  ·  /incident/CP-1001  ·  /api/health  ·  /api/stats  ·  /api/incidents  ·  /api/incident/CP-1001
"""

from __future__ import annotations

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
from citypulse import config, geocode, pipeline, priority, staticmap, store, wards

@asynccontextmanager
async def _lifespan(_app):
    pipeline.init()
    yield


app = FastAPI(title="CityPulse", docs_url=None, redoc_url=None, lifespan=_lifespan)


def _e(v) -> str:
    return html.escape(str(v if v is not None else ""))


def _safe_url(u: str | None) -> str:
    return u if u and u.startswith(("https://", "http://")) else ""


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
    return {**_public(inc), "complaint": inc.get("complaint") or "", "reports_list": reps}


HEAD = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
:root{{--bg:#f6f7f9;--fg:#15181d;--mut:#5c6370;--card:#fff;--line:#e3e6ea;
--crit:#b3261e;--high:#e8590c;--med:#d9a400;--low:#2f9e44;--acc:#1c64f2}}
*{{box-sizing:border-box}}body{{margin:0;font:15px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--fg)}}
header{{padding:14px 18px;background:var(--card);border-bottom:1px solid var(--line);display:flex;gap:12px;align-items:baseline;flex-wrap:wrap}}
header h1{{margin:0;font-size:20px}} header p{{margin:0;color:var(--mut)}} a{{color:var(--acc)}}
main{{max-width:1150px;margin:0 auto;padding:16px}}
.tiles{{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:14px}}
.tile{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 14px}}
.tile b{{display:block;font-size:26px}} .tile span{{color:var(--mut);font-size:13px}}
#map{{height:520px;border-radius:10px;border:1px solid var(--line)}}
.list{{margin-top:14px;background:var(--card);border:1px solid var(--line);border-radius:10px}}
.row{{display:flex;gap:10px;padding:9px 14px;border-top:1px solid var(--line);align-items:center}} .row:first-child{{border-top:0}}
.pill{{font-size:12px;font-weight:600;padding:2px 8px;border-radius:99px;color:#fff;white-space:nowrap}}
.CRITICAL{{background:var(--crit)}} .HIGH{{background:var(--high)}} .MEDIUM{{background:var(--med)}} .LOW{{background:var(--low)}}
.demo{{background:#888}} .mut{{color:var(--mut)}} .grow{{flex:1}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin-bottom:14px}}
blockquote{{margin:8px 0;padding:10px 14px;background:#f1f4f8;border-left:4px solid var(--acc);border-radius:6px}}
.photos img{{max-width:240px;max-height:180px;border-radius:8px;margin:4px;border:1px solid var(--line)}}
button{{font:inherit;padding:6px 12px;border-radius:8px;border:1px solid var(--line);background:#fff;cursor:pointer}}
footer{{color:var(--mut);font-size:13px;padding:18px;text-align:center}}
@media (max-width:700px){{.tiles{{grid-template-columns:repeat(2,1fr)}} #map{{height:380px}}}}
</style></head><body>
<header><h1>🏙️ <a href="/" style="color:inherit;text-decoration:none">CityPulse</a></h1>
<p>Citizen-reported civic issues in Bengaluru, merged and ranked. Not an official GBA service.</p>
<a href="https://asi1.ai/ai/citypulse-bengaluru" target="_blank" rel="noopener" style="margin-left:auto;background:#111;color:#fff;padding:7px 14px;border-radius:8px;text-decoration:none;font-weight:600">💬 Raise a complaint on ASI:One</a></header>"""

FOOT = """<footer>Report an issue with the form on the home page, or send a photo and one line to <a href="https://asi1.ai/ai/citypulse-bengaluru">@citypulse-bengaluru on ASI:One</a>.
Map data © OpenStreetMap contributors. Items marked <span class="pill demo">demo</span> are sample data.</footer></body></html>"""

MAP_JS = """
const COL={CRITICAL:'#b3261e',HIGH:'#e8590c',MEDIUM:'#d9a400',LOW:'#2f9e44'};
const map=L.map('map').setView([12.9716,77.5946],11);
L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',{maxZoom:19,attribution:'© OpenStreetMap'}).addTo(map);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
fetch('/api/incidents').then(r=>r.json()).then(items=>{
  const list=document.getElementById('list'); const pts=[];
  items.forEach(i=>{
    const r=6+Math.min(i.reports,8)*2;
    L.circleMarker([i.lat,i.lon],{radius:r,color:COL[i.priority]||'#555',fillOpacity:.55,weight:2})
     .addTo(map).bindPopup(`<b>${esc(i.emoji)} ${esc(i.label)}</b> · ${esc(i.code)}<br>${esc(i.place)}<br>
       ${esc(i.priority)} · ${i.reports} report${i.reports>1?'s':''}${i.demo?' · demo':''}<br><a href="/incident/${esc(i.code)}">Open</a>`);
    pts.push([i.lat,i.lon]);
    const d=document.createElement('a'); d.className='row'; d.href='/incident/'+encodeURIComponent(i.code); d.style.textDecoration='none'; d.style.color='inherit';
    d.innerHTML=`<span>${esc(i.emoji)}</span><span class="grow"><b>${esc(i.label)}</b> · ${esc(i.place)}
      <span class="mut">${i.ward?'· '+esc(i.ward):''}</span></span>
      <span class="mut">${i.reports} report${i.reports>1?'s':''}</span>
      ${i.demo?'<span class="pill demo">demo</span>':''}<span class="pill ${esc(i.priority)}">${esc(i.priority)}</span>`;
    list.appendChild(d);
  });
  if(pts.length) map.fitBounds(pts,{padding:[30,30],maxZoom:14});
  if(!items.length) list.innerHTML='<div class="row mut">No reports yet.</div>';
});
"""


class WebReport(BaseModel):
    text: str = ""
    where: str = ""
    lat: float | None = None
    lon: float | None = None
    image: str | None = None      # data:image/jpeg;base64,... (resized in the browser)
    client_id: str = ""           # random id kept in the browser, so repeat reports merge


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
    if body.lat is not None and body.lon is not None and 12.0 < body.lat < 14.0 and 77.0 < body.lon < 78.5:
        where = f"{where} {body.lat:.5f}, {body.lon:.5f}".strip()
    image = body.image if body.image and body.image.startswith("data:image/") else None
    if image and len(image) > _MAX_IMAGE_CHARS:
        raise HTTPException(413, "Photo too large. Try a smaller one.")
    if not text and not image:
        raise HTTPException(400, "Describe the issue or add a photo.")
    if not where:
        raise HTTPException(400, "Say where it is: a landmark and area, or tap Use my location.")
    sender = "web:" + (body.client_id or ip or "anon")[:64]
    res = await pipeline.run_specialist_task(text, image_url=image, sender=sender, where=where)
    inc_id = res.get("incident_id")
    return {"text": res.get("text", ""), "model": res.get("model"), "latency_ms": res.get("latency_ms"),
            "incident": store.code(inc_id) if inc_id else None, "merged": res.get("merged", False)}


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
        store.update_incident(inc["id"], {"status": act})
    else:
        raise HTTPException(400, "action must be delete, demo, undemo, fixed or open")
    return {"ok": True, "code": store.code(inc["id"]), "action": act}


@app.get("/map/{code}.png")
async def map_png(code: str):
    inc = _load(code)
    png = await staticmap.render(inc["id"])
    return Response(png, media_type="image/png", headers={"Cache-Control": "public, max-age=300"})


@app.get("/api/reverse")
async def web_reverse(lat: float, lon: float):
    """Readable place for 'Use my location' (Bengaluru area only)."""
    if not (12.0 < lat < 14.0 and 77.0 < lon < 78.5):
        return {"place": ""}
    return {"place": await geocode.reverse(lat, lon)}


REPORT_FORM = """
<div class="card" id="report">
  <h2 style="margin:0 0 4px">📣 Report an issue</h2>
  <p class="mut" style="margin:0 0 10px">Pothole, garbage or a broken streetlight in Bengaluru? Same agent as
  <a href="https://asi1.ai/ai/citypulse-bengaluru" target="_blank" rel="noopener">@citypulse-bengaluru on ASI:One</a>. Reports of the same problem get merged.</p>
  <form id="rf">
    <textarea id="rt" rows="2" maxlength="500" placeholder="What's wrong? e.g. Big pothole, two-wheelers swerving" style="width:100%;font:inherit;padding:8px;border-radius:8px;border:1px solid var(--line)"></textarea>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin:8px 0">
      <input id="rw" maxlength="200" placeholder="Where? Landmark + area, e.g. near Silk Board junction" style="flex:1;min-width:220px;font:inherit;padding:8px;border-radius:8px;border:1px solid var(--line)">
      <button type="button" id="loc">📍 Use my location</button>
      <label class="mut" style="display:flex;align-items:center;gap:6px;cursor:pointer"><input type="file" id="rp" accept="image/*"> 📷 Photo (optional)</label>
    </div>
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      <button type="submit" id="rs" style="background:var(--acc);color:#fff;border-color:var(--acc)">Send report</button>
      <button type="button" id="asi" title="Copies your report and opens CityPulse on ASI:One" style="background:#111;color:#fff;border-color:#111">💬 Raise on ASI:One</button>
      <span class="mut" id="rmsg"></span>
      <span class="mut" style="margin-left:auto;font-size:13px">Try the samples:
        <a href="#" data-t="Big pothole, two-wheelers swerving" data-w="near Silk Board junction">pothole</a> ·
        <a href="#" data-t="Garbage pile spilling onto the road" data-w="80 Feet Road, Koramangala 4th Block">garbage</a> ·
        <a href="#" data-t="Streetlight not working, very dark at night" data-w="BDA Complex, HSR Layout">streetlight</a></span>
    </div>
  </form>
  <div id="rout" style="display:none;margin-top:12px"></div>
</div>"""

REPORT_JS = r"""
(function(){
const $=id=>document.getElementById(id); let lat=null, lon=null, img=null;
let cid; try{cid=localStorage.getItem('cp_cid')||(Math.random().toString(36).slice(2)+Date.now().toString(36)); localStorage.setItem('cp_cid',cid);}catch(e){cid=Math.random().toString(36).slice(2);}
document.querySelectorAll('[data-t]').forEach(a=>a.onclick=e=>{e.preventDefault(); $('rt').value=a.dataset.t; $('rw').value=a.dataset.w; lat=lon=null;});
$('loc').onclick=()=>{ if(!navigator.geolocation){$('rmsg').textContent='Location not available here.';return;}
  $('rmsg').textContent='Getting your location…';
  navigator.geolocation.getCurrentPosition(async p=>{lat=p.coords.latitude; lon=p.coords.longitude;
      const coords=`${lat.toFixed(5)}, ${lon.toFixed(5)}`; $('rw').value=coords; $('rmsg').textContent='📍 Got your location';
      try{ const r=await fetch(`/api/reverse?lat=${lat}&lon=${lon}`); const j=await r.json();
        if(j.place){ $('rw').value=j.place; } }catch(e){}
    },
    ()=>{$('rmsg').textContent='Could not get your location. Type a landmark instead.';},{timeout:8000});};
$('rw').oninput=()=>{ lat=lon=null; };
$('asi').onclick=async()=>{
  const t=$('rt').value.trim()||'Pothole, two-wheelers swerving', w=$('rw').value.trim();
  const msg='@citypulse-bengaluru '+t+(w?' at '+w:'');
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
        body:JSON.stringify({text:$('rt').value,where:$('rw').value,lat,lon,image:img,client_id:cid})});
    const j=await r.json(); if(!r.ok) throw new Error(j.error||j.detail||('Error '+r.status));
    $('rout').style.display='block'; $('rout').innerHTML='<blockquote>'+md(j.text)+'</blockquote>';
    $('rmsg').textContent=`Done in ${((Date.now()-t0)/1000).toFixed(1)} s`+(j.incident?` · ${j.incident}`:'');
    if(j.incident) setTimeout(()=>location.reload(),6000);
  }catch(err){ $('rmsg').textContent='⚠️ '+err.message; } finally{ $('rs').disabled=false; } };
})();
"""


@app.get("/", response_class=HTMLResponse)
def index():
    s = store.stats()
    tiles = "".join(
        f'<div class="tile"><b>{v}</b><span>{k}</span></div>'
        for k, v in (("Incidents", s["total"]), ("High priority, open", s["high"]),
                     ("Duplicate reports merged", s["merged"]), ("Recurring after fix", s["recurring"]))
    )
    return HEAD.format(title="CityPulse · Bengaluru civic issues map") + f"""
<main>{REPORT_FORM}<div class="tiles">{tiles}</div><div id="map"></div><div class="list" id="list"></div></main>
<script>{MAP_JS}</script><script>{REPORT_JS}</script>""" + FOOT


@app.get("/incident/{code}", response_class=HTMLResponse)
def incident_page(code: str):
    inc = _load(code)
    p = _public(inc)
    reps = store.get_reports(inc["id"])
    photos = "".join(f'<a href="{_e(u)}" target="_blank" rel="noopener"><img src="{_e(u)}" alt="report photo" loading="lazy"></a>'
                     for u in (_safe_url(r["image_url"]) for r in reps) if u)
    rows = "".join(
        f'<div class="row"><span class="mut">{datetime.fromtimestamp(r["ts"], pipeline.IST).strftime("%d %b %H:%M")}</span>'
        f'<span class="grow">{_e(r["text"])}</span><span class="mut">sev {_e(r["severity"])}</span></div>'
        for r in reps)
    ward = pipeline._ward_label(inc)
    demo = '<span class="pill demo">demo</span> ' if p["demo"] else ""
    data = json.dumps({"lat": inc["lat"], "lon": inc["lon"], "pr": p["priority"]})
    og = (f'<meta property="og:title" content="{_e(p["code"])} · {_e(p["label"])} · CityPulse">'
          f'<meta property="og:image" content="{_e(staticmap.image_url(inc))}">'
          '<meta name="twitter:card" content="summary_large_image"></head>')
    return HEAD.format(title=f"{p['code']} · {p['label']} · CityPulse").replace("</head>", og, 1) + f"""
<main>
<div class="card">
  <h2 style="margin:0 0 6px">{_e(p['emoji'])} {_e(p['label'])} · {_e(p['code'])} {demo}<span class="pill {_e(p['priority'])}">{_e(p['priority'])}</span></h2>
  <div>📍 {_e(p['place'])}{', ' + _e(ward) if ward else ''}</div>
  <div>👥 {p['reports']} report{'s' if p['reports'] > 1 else ''} · first seen {_e(pipeline._date(inc['first_seen']))} · status: {_e(p['status'])} · severity {p['severity']}/5</div>
  <div>🏢 Route to: {_e(p['department'])}</div>
  <p style="margin:12px 0 0"><b>Ready-to-file complaint</b> <button onclick="navigator.clipboard.writeText(document.getElementById('c').innerText)">Copy</button></p>
  <blockquote id="c">{_e(inc.get('complaint') or '')}</blockquote>
</div>
<div id="map" style="height:320px"></div>
<div class="card" style="margin-top:14px"><b>Photos</b><div class="photos">{photos or '<span class="mut">No photos yet.</span>'}</div></div>
<div class="list">{rows}</div>
</main>
<script>
const d={data};const COL={{CRITICAL:'#b3261e',HIGH:'#e8590c',MEDIUM:'#d9a400',LOW:'#2f9e44'}};
const map=L.map('map').setView([d.lat,d.lon],17);
L.tileLayer('https://{{s}}.tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png',{{maxZoom:19,attribution:'© OpenStreetMap'}}).addTo(map);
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
