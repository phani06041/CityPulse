"""Offline tests: Nominatim and Gemini are mocked, wards come from a tiny synthetic file."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from citypulse import classify, config, geocode, pipeline, priority, store, wards

PLACES = {
    "marathahalli bridge": (12.95600, 77.70150, "Marathahalli", "Outer Ring Road"),
    "marathahalli": (12.95600, 77.70150, "Marathahalli", "Outer Ring Road"),
    "forum mall, koramangala": (12.93450, 77.61120, "Koramangala", "Hosur Road"),
    "indiranagar": (12.97840, 77.64080, "Indiranagar", "100 Feet Road"),
    "outer ring road, bellandur": (12.92580, 77.67630, "Bellandur", "Outer Ring Road"),
}


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")
    monkeypatch.setattr(config, "PUBLIC_BASE_URL", "https://citypulse.test")
    store.reset_for_tests()
    calls = []

    async def fake_nominatim(q, client, city=None):
        calls.append(q)
        if city is not None and city.key != "bengaluru":
            q = f"{q}|{city.key}"
        hit = PLACES.get(q.lower())
        if not hit:
            return None
        return {"lat": hit[0], "lon": hit[1], "display_name": q, "locality": hit[2], "road": hit[3]}

    monkeypatch.setattr(geocode, "_nominatim", fake_nominatim)
    # Synthetic ward covering Marathahalli only.
    gj = {"type": "FeatureCollection", "features": [{
        "type": "Feature",
        "properties": {"ward_no": "85", "ward_name": "Marathahalli", "corporation": "Bengaluru East"},
        "geometry": {"type": "Polygon", "coordinates": [[[77.69, 12.94], [77.72, 12.94], [77.72, 12.97],
                                                          [77.69, 12.97], [77.69, 12.94]]]}}]}
    p = tmp_path / "wards.geojson"
    p.write_text(json.dumps(gj))
    wards.load(p)
    yield calls


def run(text, **kw):
    return asyncio.run(pipeline.run_specialist_task(text, **kw))


def test_place_extraction():
    assert geocode.extract_place("Pothole near Marathahalli bridge, two-wheelers swerving") == "Marathahalli bridge"
    assert geocode.extract_place("Garbage dumped opposite Forum Mall, Koramangala") == "Forum Mall, Koramangala"
    assert geocode.extract_places("Big hole on Outer Ring Road near Bellandur flyover, see photo") == \
        ["Outer Ring Road", "Bellandur flyover"]
    assert geocode.extract_places("Garbage pile on 80 Feet Road, Koramangala 4th Block, smelling for days") == \
        ["80 Feet Road", "Koramangala 4th Block"]
    assert geocode.extract_places("garbage near HSR layout sector 2 bus stop since 5 days") == ["HSR layout sector 2 bus stop"]
    assert geocode.extract_places("huge pothole near Silk Board junction. bikes falling in the night") == ["Silk Board junction"]
    assert geocode._candidates(["Outer Ring Road", "Bellandur flyover"]) == [
        "Outer Ring Road, Bellandur flyover", "Bellandur flyover", "Outer Ring Road, Bellandur", "Bellandur"]


def test_fallback_queries_without_alias(env, monkeypatch):
    # With no alias, the "road, area" query is the one that finds it.
    monkeypatch.setattr(geocode, "_ALIASES", [])
    r = run("Big hole on Outer Ring Road near Bellandur flyover, see photo", sender="z")
    assert "Incident #CP-1001" in r["text"] and "Pothole" in r["text"]
    assert env == ["Outer Ring Road, Bellandur flyover", "Bellandur flyover", "Outer Ring Road, Bellandur"]


def test_fallback_queries_find_bellandur(env):
    r = run("Big hole on Outer Ring Road near Bellandur flyover, see photo", sender="a")
    assert "Incident #CP-1001" in r["text"]
    assert "📍 Outer Ring Road, Bellandur flyover" in r["text"]
    assert "Pothole" in r["text"]


def test_old_mentions_cleaned_on_startup():
    run("Pothole near Marathahalli bridge", sender="a")
    store.update_incident(1001, {"complaint": "Pothole. Citizen's note: “@citypulse-blr Pothole near X”."})
    with store.connect() as con:
        con.execute("UPDATE reports SET text='@citypulse-blr Pothole near Marathahalli bridge'")
    pipeline._clean_old_mentions()
    assert "@" not in store.get_incident(1001)["complaint"]
    assert store.get_reports(1001)[0]["text"] == "Pothole near Marathahalli bridge"
    assert geocode.extract_coords("light out at 12.9352, 77.6245") == (12.9352, 77.6245)


def test_keyword_classify():
    c = classify.keyword_classify("Huge pothole near school, two-wheelers swerving")
    assert c["category"] == "pothole" and c["severity"] >= 4
    assert classify.keyword_classify("streetlight not working")["category"] == "streetlight"
    assert classify.keyword_classify("hello there")["category"] == "other"


def test_first_report_then_merge_then_same_reporter():
    r1 = run("Pothole near Marathahalli bridge, two-wheelers swerving", sender="agent1qa")
    t = r1["text"]
    assert "CityPulse · Incident #CP-1001" in t
    assert "Ward 85 (Marathahalli)" in t
    assert "Bengaluru East City Corporation · Road Infrastructure" in t
    assert "First report here" in t
    assert "https://citypulse.test/incident/CP-1001" in t

    r2 = run("big pothole at marathahalli bridge", sender="agent1qb")
    assert r2["incident_id"] == 1001 and r2["merged"]
    assert "You're report #2" in r2["text"]

    r3 = run("Pothole near Marathahalli bridge", sender="agent1qb")
    assert "You already reported this one" in r3["text"]
    inc = store.get_incident(1001)
    assert inc["report_count"] == 2
    assert len(store.get_reports(1001)) == 2


def test_different_category_same_spot_is_new_incident():
    run("Pothole near Marathahalli bridge", sender="a")
    r = run("Garbage dumped near Marathahalli bridge", sender="b")
    assert r["incident_id"] == 1002 and not r["merged"]


def test_far_away_or_old_is_not_merged(monkeypatch):
    run("Pothole near Marathahalli bridge", sender="a")
    # Age the incident past the 30-day window.
    store.update_incident(1001, {"last_seen": time.time() - 31 * 86400})
    r = run("Pothole near Marathahalli bridge", sender="b")
    assert r["incident_id"] == 1002
    # ~110 m away: outside 75 m.
    r = run("Pothole at 12.95790, 77.70110", sender="c")  # ~110 m north of the Marathahalli Bridge alias
    assert r["incident_id"] == 1003


def test_outside_wards_uses_osm_locality():
    r = run("Garbage dumped near Forum Mall, Koramangala", sender="a")
    assert "Koramangala ward" in r["text"]
    assert "GBA · Solid Waste Management" in r["text"]


def test_unknown_place_asks_for_landmark():
    r = run("pothole near nowhereville", sender="a")
    assert "couldn't find" in r["text"] and "Reply with just the place" in r["text"]
    assert r.get("needs_place") and r.get("place_tried") == "nowhereville"
    assert store.stats()["total"] == 0


def test_place_only_follow_up_completes_the_report():
    """After 'couldn't find the place', a reply with only the place files the earlier report."""
    from citypulse import pipeline
    pipeline._PENDING.clear()
    r = run("Big pothole near nowhereville, bikes swerving", sender="fu")
    assert r.get("needs_place")
    r = run("Marathahalli bridge", sender="fu")
    assert "CP-1001" in r["text"] and "Pothole" in r["text"], r["text"]
    reps = store.get_reports(1001)
    assert reps and "bikes swerving" in (reps[0]["text"] or "")
    # Pending is cleared: the next unrelated message is handled normally.
    assert "fu" not in pipeline._PENDING
    # A new issue (not just a place) is a new report, not a follow-up.
    run("pothole near nowhereville", sender="fu2")
    r = run("Garbage dumped near Marathahalli bridge", sender="fu2")
    assert "Garbage" in r["text"]


def test_status_near_and_show():
    run("Pothole near Marathahalli bridge", sender="a")
    r = run("status near Marathahalli")
    assert "CP-1001" in r["text"]
    r = run("CP-1001")
    assert "Incident #CP-1001" in r["text"] and "status: open" in r["text"]
    assert "Send a photo" in run("help")["text"]


def test_priority_explainable():
    now = time.time()
    p = priority.score(severity=4, report_count=3, first_seen=now - 9 * 86400, last_seen=now,
                       texts=["near the junction"], now=now)
    assert p["level"] in ("HIGH", "CRITICAL")
    assert "3 reports" in p["reasons"] and "near junction" in p["reasons"]
    low = priority.score(severity=1, report_count=1, first_seen=now - 10 * 86400, last_seen=now - 10 * 86400,
                         texts=[""], now=now)
    assert low["level"] == "LOW"


def test_vision_result_used(monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "k")
    seen = {}

    async def fake_gemini(prompt, image_url):
        seen["url"] = image_url
        return '{"category":"garbage","severity":5,"short_description":"Large garbage heap blocking footpath","is_civic_issue":true}'

    monkeypatch.setattr(classify, "_gemini", fake_gemini)
    r = run("near Marathahalli bridge", image_url="https://img.test/p.jpg", sender="a")
    assert seen["url"] == "https://img.test/p.jpg"
    assert "Garbage" in r["text"] and "Severity 5/5" in r["text"]
    assert "Large garbage heap" in r["text"]
    assert _cls().startswith("gemini-flash") and "gemini" not in r["text"]


def test_gemini_failure_falls_back(monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "k")

    async def boom(*a, **k):
        raise RuntimeError("429 quota")

    monkeypatch.setattr(classify, "_gemini", boom)
    r = run("Pothole near Marathahalli bridge", image_url="https://img.test/p.jpg", sender="a")
    assert "Pothole" in r["text"] and _cls() == "keywords"


def test_gemini_timeout_falls_back_fast(monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "k")
    monkeypatch.setattr(config, "VISION_TIMEOUT", 0.2)

    async def slow(*a, **k):
        await asyncio.sleep(5)

    monkeypatch.setattr(classify, "_gemini", slow)
    t = time.perf_counter()
    r = run("Pothole near Marathahalli bridge", image_url="https://img.test/p.jpg", sender="a")
    assert time.perf_counter() - t < 2 and _cls() == "keywords"


def test_no_key_never_calls_gemini(monkeypatch):
    async def never(*a, **k):
        raise AssertionError("called")

    monkeypatch.setattr(classify, "_gemini", never)
    run("Pothole near Marathahalli bridge", image_url="https://img.test/p.jpg")
    assert _cls() == "keywords"


def test_data_url_image_part():
    part = asyncio.run(classify._image_part("data:image/png;base64,AAAA", None))
    assert part == {"inline_data": {"mime_type": "image/png", "data": "AAAA"}}


def test_mention_stripped_and_card_spacing():
    r = run("@citypulse-blr Pothole near Marathahalli bridge, two-wheelers swerving", sender="a")
    assert "@citypulse" not in r["text"]
    assert "@citypulse" not in store.get_incident(1001)["complaint"]
    assert store.get_reports(1001)[0]["text"].startswith("Pothole")
    assert "\n\n🏢 Route to:" in r["text"] and "\n\n📍" in r["text"]
    assert "Send a photo" in run("@citypulse-blr help")["text"]


def test_public_base_url_guard():
    assert config._base_url("https://citypulse.onrender.comhttps://citypulse-hk4q.onrender.com/") == \
        "https://citypulse-hk4q.onrender.com"
    assert config._base_url("") == "http://localhost:8000"


def test_kml_wards(tmp_path):
    kml = """<?xml version="1.0"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document><Placemark>
    <name>12 - Test Ward</name><ExtendedData><SchemaData>
    <SimpleData name="Corporation">Bengaluru Central</SimpleData></SchemaData></ExtendedData>
    <Polygon><outerBoundaryIs><LinearRing><coordinates>77.5,12.9,0 77.6,12.9,0 77.6,13.0,0 77.5,13.0,0 77.5,12.9,0
    </coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark></Document></kml>"""
    p = tmp_path / "w.kml"
    p.write_text(kml)
    assert wards.load(p) == 1
    w = wards.lookup(12.95, 77.55)
    assert (w.number, w.name, w.corporation) == ("12", "Test Ward", "Bengaluru Central")
    assert wards.lookup(12.95, 77.65) is None


def test_web(monkeypatch):
    from fastapi.testclient import TestClient
    import web

    run("Pothole near Marathahalli bridge <script>", sender="a")
    with TestClient(web.app) as c:
        assert c.get("/api/health").json()["ok"]
        assert c.get("/api/stats").json()["total"] == 1
        items = c.get("/api/incidents").json()
        assert items[0]["code"] == "CP-1001" and "reporter_hash" not in items[0]
        page = c.get("/incident/CP-1001")
        assert page.status_code == 200 and "<script>" not in page.text.split("<main>")[1].split("</main>")[0]
        assert c.get("/").status_code == 200
        assert c.get("/incident/CP-9999").status_code == 404


def test_web_report_form(monkeypatch):
    """The browser form uses the same pipeline; 'where' is geocoded on its own."""
    from fastapi.testclient import TestClient
    import web

    web._RATE.clear()
    with TestClient(web.app) as c:
        assert "Report an issue" in c.get("/").text
        r = c.post("/api/report", json={"text": "Big pothole, bikes swerving", "where": "Marathahalli bridge",
                                         "client_id": "browser1"})
        j = r.json()
        assert r.status_code == 200 and j["incident"] == "CP-1001" and not j["merged"]
        assert "Marathahalli" in j["text"]
        # Another browser, same spot → merged.
        j2 = c.post("/api/report", json={"text": "pothole here too", "where": "Marathahalli bridge",
                                          "client_id": "browser2"}).json()
        assert j2["incident"] == "CP-1001" and j2["merged"]
        # Coordinates from "Use my location" work without a typed place.
        j3 = c.post("/api/report", json={"text": "garbage pile", "where": "", "lat": 12.9345, "lon": 77.6112,
                                          "client_id": "browser1"}).json()
        assert j3["incident"] == "CP-1002"
        # Data-URL photos are never stored in the DB.
        img = "data:image/jpeg;base64," + "A" * 100
        c.post("/api/report", json={"text": "pothole", "where": "Marathahalli bridge", "image": img,
                                     "client_id": "browser3"})
        assert all(not (r["image_url"] or "").startswith("data:") for r in store.get_reports(1001))
        # ...but they are kept in the photos table and shown on the incident page.
        import base64
        jpg = base64.b64encode(b"\xff\xd8\xff\xe0fakejpeg").decode()
        c.post("/api/report", json={"text": "pothole", "where": "Marathahalli bridge", "image": "data:image/jpeg;base64," + jpg,
                                     "client_id": "browser4"})
        urls = [r["image_url"] for r in store.get_reports(1001) if r["image_url"]]
        assert urls and "/photo/" in urls[-1]
        key = urls[-1].rsplit("/", 1)[1]
        ph = c.get("/photo/" + key)
        assert ph.status_code == 200 and ph.headers["content-type"] == "image/jpeg" and ph.content.startswith(b"\xff\xd8")
        assert "/photo/" + key in c.get("/incident/CP-1001").text
        assert c.get("/photo/" + "0" * 24).status_code == 404
        # Same browser reports the same spot again with a photo: no extra report, but the photo is kept.
        jpg2 = base64.b64encode(b"\xff\xd8\xff\xe0second").decode()
        before = len(store.get_reports(1001))
        c.post("/api/report", json={"text": "pothole", "where": "Marathahalli bridge", "client_id": "browser1",
                                     "image": "data:image/jpeg;base64," + jpg2})
        reps = store.get_reports(1001)
        assert len(reps) == before and any((r["image_url"] or "").endswith(store.save_photo("data:image/jpeg;base64," + jpg2)) for r in reps)
        # Validation.
        assert c.post("/api/report", json={"text": "pothole", "where": ""}).status_code == 400
        assert c.post("/api/report", json={"text": "", "where": "Indiranagar"}).status_code == 400


def test_reverse_label(monkeypatch):
    from fastapi.testclient import TestClient
    import web

    assert geocode._short_label({"road": "Hosur Road", "suburb": "HSR Layout", "city": "Bengaluru"}) == "Hosur Road, HSR Layout"
    assert geocode._short_label({"city": "Bengaluru"}) == "Bengaluru"

    async def fake_reverse(lat, lon):
        return "Hosur Road, HSR Layout"
    monkeypatch.setattr(geocode, "reverse", fake_reverse)
    with TestClient(web.app) as c:
        assert c.get("/api/reverse?lat=12.91&lon=77.64").json()["place"] == "Hosur Road, HSR Layout"
        assert c.get("/api/reverse?lat=40.7&lon=-74.0").json()["place"] == ""


def test_landmark_aliases_and_nested_place(env):
    # Famous junctions skip Nominatim and land in the right spot.
    r = run("Big pothole near Silk Board junction", sender="a")
    inc = store.get_incident(r["incident_id"])
    assert abs(inc["lat"] - 12.9177) < 0.001 and abs(inc["lon"] - 77.6238) < 0.001
    assert "Central Silk Board" in r["text"]
    # "on <road> near <landmark>" → the landmark, without "see photo".
    assert geocode.extract_place("Big hole on Outer Ring Road near Bellandur flyover, see photo") == \
        "Outer Ring Road, Bellandur flyover"
    r2 = run("Big hole on Outer Ring Road near Bellandur flyover, see photo", sender="b")
    assert r2.get("incident_id")


def test_admin_actions(monkeypatch):
    from fastapi.testclient import TestClient
    import web

    run("Pothole near Marathahalli bridge", sender="a")
    run("Garbage dumped opposite Forum Mall, Koramangala", sender="b")
    with TestClient(web.app) as c:
        url = "/api/admin/incident/CP-1001"
        assert c.post(url, json={"action": "delete"}).status_code == 403  # disabled without a token
        monkeypatch.setattr(config, "ADMIN_TOKEN", "s3cret")
        assert c.post(url, json={"action": "delete"}, headers={"X-Admin-Token": "nope"}).status_code == 403
        h = {"X-Admin-Token": "s3cret"}
        assert c.post("/api/admin/incident/CP-1002", json={"action": "demo"}, headers=h).json()["ok"]
        assert store.get_incident(1002)["is_demo"] == 1
        assert c.post(url, json={"action": "delete"}, headers=h).json()["ok"]
        assert store.get_incident(1001) is None and store.get_reports(1001) == []
        assert c.post(url, json={"action": "delete"}, headers=h).status_code == 404
        assert c.post("/api/admin/incident/CP-1002", json={"action": "x"}, headers=h).status_code == 400


def test_inline_map_png(monkeypatch):
    from fastapi.testclient import TestClient
    import web
    from citypulse import staticmap

    calls = []

    async def fake_tile(client, z, x, y):
        calls.append((z, x, y))
        import io
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (256, 256), (200, 220, 200)).save(buf, "PNG")
        return buf.getvalue()

    monkeypatch.setattr(staticmap, "_tile", fake_tile)
    r = run("Pothole near Marathahalli bridge", sender="a")
    assert "![Map of CP-1001](https://citypulse.test/map/CP-1001.png?v=" in r["text"]
    run("Garbage dumped near Marathahalli bridge", sender="b")  # a second pin nearby
    with TestClient(web.app) as c:
        res = c.get("/map/CP-1001.png")
        assert res.status_code == 200 and res.headers["content-type"] == "image/png"
        assert res.content[:8] == b"\x89PNG\r\n\x1a\n"
        n = len(calls)
        assert c.get("/map/CP-1001.png").content == res.content and len(calls) == n  # cached
        assert c.get("/map/CP-9999.png").status_code == 404
        assert 'og:image' in c.get("/incident/CP-1001").text


def test_map_png_without_tiles(monkeypatch):
    from fastapi.testclient import TestClient
    import web
    from citypulse import staticmap

    async def no_tile(*a):
        raise OSError("blocked")

    monkeypatch.setattr(staticmap, "_tile", no_tile)
    run("Pothole near Marathahalli bridge", sender="a")
    with TestClient(web.app) as c:
        assert c.get("/map/CP-1001.png").content[:4] == b"\x89PNG"


def test_inline_map_can_be_turned_off(monkeypatch):
    monkeypatch.setattr(config, "INLINE_MAP", False)
    assert "![Map" not in run("Pothole near Marathahalli bridge", sender="a")["text"]


def test_agent_chat_endpoint(monkeypatch):
    from fastapi.testclient import TestClient
    import web

    pings = []
    monkeypatch.setattr(web, "track_shipmas_user", lambda s: pings.append(s))
    with TestClient(web.app) as c:
        body = {"text": "@citypulse-blr Pothole near Marathahalli bridge", "sender": "agent1quser"}
        assert c.post("/api/agent-chat", json=body).status_code == 403  # off without a key
        monkeypatch.setattr(config, "AGENT_CHAT_KEY", "k1")
        assert c.post("/api/agent-chat", json=body, headers={"X-CityPulse-Key": "bad"}).status_code == 403
        r = c.post("/api/agent-chat", json=body, headers={"X-CityPulse-Key": "k1"}).json()
        assert "Incident #CP-1001" in r["reply"] and r["incident"] == "CP-1001"
        assert pings == ["agent1quser"]
        # The same person through the mailbox agent merges, not duplicates.
        again = run("Pothole near Marathahalli bridge", sender="agent1quser")
        assert "You already reported this one" in again["text"]
        empty = c.post("/api/agent-chat", json={"text": "", "sender": "x"}, headers={"X-CityPulse-Key": "k1"})
        assert empty.json()["reply"] == ""


def test_hosted_agent_relay(monkeypatch):
    """Load the paste-ready hosted agent with a stand-in `agent` and a fake backend."""
    import types
    from pathlib import Path
    from uagents_core.contrib.protocols.chat import ChatMessage, ResourceContent, TextContent, Resource

    src = (Path(__file__).parent.parent / "agentverse_hosted" / "agent.py").read_text()
    included = []
    ns = {"agent": types.SimpleNamespace(include=lambda proto, **k: included.append(proto)),
          "CITYPULSE_AGENT_KEY": "k1", "__name__": "hosted"}
    exec(compile(src, "hosted_agent.py", "exec"), ns)
    assert included

    posted = {}

    class FakeResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"reply": "CARD"}

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            posted.update(url=url, headers=headers, json=json)
            return FakeResp()

    monkeypatch.setattr(ns["httpx"], "AsyncClient", FakeClient)
    sent = []

    class Ctx:
        logger = types.SimpleNamespace(error=lambda *a: None)

        async def send(self, to, m):
            sent.append(m)

    msg = ChatMessage(timestamp=ns["_now"](), msg_id=ns["uuid4"](), content=[
        TextContent(type="text", text="Pothole near Silk Board"),
        ResourceContent(type="resource", resource_id=ns["uuid4"](),
                        resource=Resource(uri="https://img.test/p.jpg", metadata={"mime_type": "image/jpeg"})),
    ])
    asyncio.run(ns["on_chat"](Ctx(), "agent1qjudge", msg))
    assert posted["url"] == "https://citypulse-hk4q.onrender.com/api/agent-chat"
    assert posted["headers"] == {"X-CityPulse-Key": "k1"}
    assert posted["json"] == {"text": "Pothole near Silk Board", "image_url": "https://img.test/p.jpg",
                              "sender": "agent1qjudge"}
    assert type(sent[0]).__name__ == "ChatAcknowledgement"
    assert sent[-1].content[0].text == "CARD"


def test_turso_replica_resyncs(monkeypatch):
    run("Pothole near Marathahalli bridge", sender="a")  # opens the real local connection
    synced = []
    raw = store._con

    class Wrapped:
        def __getattr__(self, name):
            return getattr(raw, name)

        def sync(self):
            synced.append(1)

    monkeypatch.setattr(store, "_con", Wrapped())
    monkeypatch.setattr(store, "_backend", "turso")
    monkeypatch.setitem(store._sync_state, "t", 0.0)
    store.get_incident(1001)
    store.get_incident(1001)
    assert synced == [1]  # once, then not again within 15 s
    monkeypatch.setattr(store, "_con", raw)


def test_page_works_without_javascript(monkeypatch):
    """Reviewers saw an embedded view with no map and no list: the list, paging and form must work as plain HTML."""
    from fastapi.testclient import TestClient
    import web

    web._RATE.clear()
    with TestClient(web.app) as c:
        home = c.get("/").text
        assert 'action="/report"' in home and 'name="text"' in home and 'name="where"' in home
        assert "No reports yet" in home and 'id="framebar"' in home
        r = c.post("/report", content="text=Big+pothole+bikes+swerving&where=Marathahalli+bridge",
                   headers={"Content-Type": "application/x-www-form-urlencoded"})
        assert r.status_code == 200 and "Report received" in r.text and "/incident/CP-1001" in r.text
        bad = c.post("/report", content="text=pothole&where=", headers={"Content-Type": "application/x-www-form-urlencoded"})
        assert "⚠️" in bad.text
        for k in range(12):
            store_lat = 12.90 + k * 0.01
            c.post("/api/report", json={"text": "garbage pile", "lat": store_lat, "lon": 77.60, "client_id": f"b{k}"})
        home = c.get("/").text
        assert home.count('class="row r') == 10 and 'href="/?page=2#list"' in home
        p2 = c.get("/?page=2").text
        assert p2.count('class="row r') == 3 and "11–13 of 13" in p2
        assert "tile.openstreetmap.org" in home and "cartocdn" not in home and "cdn.jsdelivr.net" in home
        assert "Report an issue" in c.get("/incident/CP-1001").text


def test_other_cities():
    """Hyderabad etc. use the same pipeline, their own bounding box and their own corporation."""
    from citypulse import cities, pipeline, priority

    assert cities.mentioned("Pothole near Charminar, Hyderabad").key == "hyderabad"
    assert cities.mentioned("garbage at Andheri station mumbai").key == "mumbai"
    assert cities.mentioned("pothole near Silk Board") is None
    assert cities.for_point(17.3616, 78.4747).key == "hyderabad"
    assert cities.for_point(40.0, -74.0) is None
    assert cities.strip_city("Charminar, Hyderabad", cities.BY_KEY["hyderabad"]) == "Charminar"
    assert priority.route("garbage", "GHMC") == "GHMC · Solid Waste Management"
    assert priority.route("pothole", "").startswith("GBA")          # Bengaluru unchanged
    assert priority.route("pothole", "Bengaluru West").startswith("Bengaluru West")

    PLACES["charminar|hyderabad"] = (17.3616, 78.4747, "Charminar", "")
    r = asyncio.run(pipeline.run_specialist_task("Garbage dumped near Charminar, Hyderabad", sender="u-hyd"))
    t = r["text"]
    assert "GHMC" in t and "Charminar" in t and "GBA" not in t, t
    inc = store.get_incident(r["incident_id"])
    assert inc["corporation"] == "GHMC" and not inc["ward_no"]

    # Coordinates outside every covered city are refused, not filed.
    out = asyncio.run(pipeline.run_specialist_task("Pothole at 40.7128, -74.0060", sender="u-ny"))
    assert "outside the cities" in out["text"]


def test_incident_page_timeline_history_and_back_to_map(monkeypatch):
    """Feedback (geerken, 16 Dec): show when a spot was last fixed / if it recurred, and a Back to map button."""
    from fastapi.testclient import TestClient

    import web

    monkeypatch.setattr(config, "ADMIN_TOKEN", "tok")
    run("Pothole near Marathahalli bridge, two-wheelers swerving", sender="agent1qa")
    c = TestClient(web.app)
    h = {"X-Admin-Token": "tok"}
    assert c.post("/api/admin/incident/CP-1001", json={"action": "fixed", "note": "Patched by crew"}, headers=h).status_code == 200
    # A fixed incident no longer absorbs reports: the next one at the same spot is new, and shows the earlier fix.
    r = run("pothole again at marathahalli bridge", sender="agent1qb")
    assert r["incident_id"] == 1002
    page = c.get("/incident/CP-1002").text
    assert "← Back to map" in page and "Last verified fix here" in page and "CP-1001" in page
    assert "Waiting for a fix" in page
    old = c.get("/incident/CP-1001").text
    assert "Marked fixed" in old and "Patched by crew" in old
    # Reopening counts as a recurrence and shows on the timeline.
    c.post("/api/admin/incident/CP-1001", json={"action": "open"}, headers=h)
    j = c.get("/api/incident/CP-1001").json()
    assert j["recurring"] == 1 and [e["kind"] for e in j["timeline"]] == ["reported", "fixed", "reopened"]
    assert j["same_spot_history"][0]["code"] == "CP-1002"

def _cls():
    """The classifier recorded for the latest report (it is no longer shown to users)."""
    from citypulse import store
    rows = [r for i in store.list_incidents() for r in store.get_reports(i["id"])]
    return max(rows, key=lambda r: (r["ts"], r["id"]))["classifier"] if rows else ""
