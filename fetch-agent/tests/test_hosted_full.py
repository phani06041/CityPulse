"""The single-file Agentverse agent, run against a stand-in Turso HTTP API (sqlite) and fake Nominatim."""

from __future__ import annotations
import json
import json as _json

import asyncio
import sqlite3
import types
from pathlib import Path

import pytest

SRC = (Path(__file__).parent.parent / "agentverse_hosted" / "agent_full.py").read_text()
PLACES = {"marathahalli bridge, bengaluru": (12.9560, 77.7015, "Marathahalli", "Outer Ring Road"),
          "indiranagar, bengaluru": (12.9784, 77.6408, "Indiranagar", "100 Feet Road")}


class FakeResp:
    def __init__(self, data, status=200, content=b"", headers=None):
        self._data, self.status_code, self.content, self.headers = data, status, content, headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)

    def json(self):
        return self._data


def _cell(v):
    if v is None:
        return {"type": "null"}
    if isinstance(v, int):
        return {"type": "integer", "value": str(v)}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    return {"type": "text", "value": v}


def _decode(a):
    t = a["type"]
    return None if t == "null" else int(a["value"]) if t == "integer" else float(a["value"]) if t == "float" else a["value"]


WARDS_FILE = Path(__file__).resolve().parents[1] / "data" / "wards.geojson"


@pytest.fixture
def hosted():
    con = sqlite3.connect(":memory:")
    calls = {"nominatim": [], "turso_auth": set()}

    def post(url, json=None, headers=None, timeout=None):
        assert url == "https://citypulse-test.turso.io/v2/pipeline"
        calls["turso_auth"].add(headers["Authorization"])
        results = []
        for req in json["requests"]:
            if req["type"] == "close":
                continue
            cur = con.execute(req["stmt"]["sql"], [_decode(a) for a in req["stmt"]["args"]])
            cols = [{"name": d[0]} for d in (cur.description or [])]
            rows = [[_cell(v) for v in row] for row in cur.fetchall()]
            results.append({"type": "ok", "response": {"type": "execute", "result": {
                "cols": cols, "rows": rows, "last_insert_rowid": str(cur.lastrowid) if cur.lastrowid else None}}})
        con.commit()
        return FakeResp({"results": results})

    def get(url, params=None, headers=None, timeout=None):
        if url.endswith("wards.geojson"):
            calls.setdefault("wards", []).append(url)
            return FakeResp(_json.loads(WARDS_FILE.read_text()))
        calls["nominatim"].append(params["q"])
        hit = PLACES.get(params["q"].lower())
        return FakeResp([{"lat": str(hit[0]), "lon": str(hit[1]),
                          "address": {"suburb": hit[2], "road": hit[3]}}] if hit else [])

    ns = {"agent": types.SimpleNamespace(include=lambda *a, **k: None), "__name__": "hosted",
          "TURSO_DATABASE_URL": "libsql://citypulse-test.turso.io", "TURSO_AUTH_TOKEN": "tok",
          "PUBLIC_BASE_URL": "https://citypulse.test"}
    exec(compile(SRC, "agent_full.py", "exec"), ns)
    ns["requests"] = types.SimpleNamespace(post=post, get=get)
    ns["time"] = types.SimpleNamespace(time=ns["time"].time, monotonic=ns["time"].monotonic, sleep=lambda s: None)
    ns["_calls"], ns["_con"] = calls, con
    return ns


def test_report_merge_and_lookup(hosted):
    run = hosted["run_task"]
    t1 = run("@citypulse-blr Pothole near Marathahalli bridge, two-wheelers swerving", None, "agent1qa")
    assert "Incident #CP-1001" in t1 and "First report here" in t1 and "@citypulse" not in t1
    assert "Pothole" in t1 and "🏢 **Route to:** Bengaluru East City Corporation · Road Infrastructure" in t1
    assert "https://citypulse.test/incident/CP-1001" in t1 and "on Agentverse" in t1
    t2 = run("big pothole at marathahalli bridge", None, "agent1qb")
    assert "You're report #2" in t2
    t3 = run("Pothole near Marathahalli bridge", None, "agent1qb")
    assert "You already reported this one" in t3
    assert "Incident #CP-1001" in run("CP-1001") and "status **open**" in run("CP-1001")
    assert "CP-1001" in run("status near Indiranagar") or "Nothing reported" in run("status near Indiranagar")
    inc = hosted["q"]("SELECT * FROM incidents WHERE id=1001")[0]
    assert inc["report_count"] == 2 and "@" not in inc["complaint"]
    assert hosted["_calls"]["turso_auth"] == {"Bearer tok"}


def test_alias_and_unknown_place(hosted):
    run = hosted["run_task"]
    assert "Central Silk Board Junction" in run("Huge pothole near Silk Board junction", None, "a")
    t = run("pothole near nowhereville", None, "b")
    assert "couldn't find" in t
    # Misses are cached, so the same unknown place doesn't hit Nominatim twice.
    n = len(hosted["_calls"]["nominatim"])
    run("pothole near nowhereville", None, "c")
    assert len(hosted["_calls"]["nominatim"]) == n


def test_help_and_unconfigured(hosted):
    assert "Send a photo" in hosted["run_task"]("hi")
    hosted["TURSO_DATABASE_URL"] = ""
    assert "isn't configured" in hosted["run_task"]("Pothole near Marathahalli bridge", None, "a")


def test_chat_handler_end_to_end(hosted):
    from uagents_core.contrib.protocols.chat import ChatMessage, TextContent

    sent = []

    class Ctx:
        logger = types.SimpleNamespace(error=lambda *a: None)

        async def send(self, to, m):
            sent.append(m)

    msg = ChatMessage(timestamp=hosted["_now"](), msg_id=hosted["uuid4"](),
                      content=[TextContent(type="text", text="Garbage dumped near Marathahalli bridge")])
    asyncio.run(hosted["on_chat"](Ctx(), "agent1qjudge", msg))
    assert type(sent[0]).__name__ == "ChatAcknowledgement"
    reply = sent[-1].content
    assert "Garbage" in reply[0].text and reply[-1].type == "end-session"
    meta = reply[1].metadata
    assert meta["card_protocol_version"] == "1" and meta["card_kind"] == "custom"
    payload = json.loads(meta["card_payload"])
    assert len(meta["card_payload"]) < 64_000
    flat = json.dumps(payload, ensure_ascii=False)
    assert '"me_too"' in flat and '"fixed"' in flat and "/map/CP-1001.png" in flat



def test_same_ids_and_rows_as_render_backend(hosted, tmp_path, monkeypatch):
    """The hosted agent writes rows the Render web map can read: run Render's store on the same DB."""
    hosted["run_task"]("Pothole near Marathahalli bridge", None, "agent1qa")
    path = tmp_path / "shared.db"
    hosted["_con"].execute(f"VACUUM INTO '{path}'")
    from citypulse import config, store
    monkeypatch.setattr(config, "DB_PATH", str(path))
    monkeypatch.setattr(config, "TURSO_DATABASE_URL", "")
    store.reset_for_tests()
    inc = store.get_incident(1001)
    assert inc and inc["category"] == "pothole" and store.list_incidents()[0]["id"] == 1001
    store.reset_for_tests()


def test_card_has_map_picture_and_buttons(hosted):
    t = hosted["run_task"]("Pothole near Marathahalli bridge", None, "agent1qa")
    assert "![Map of CP-1001](https://citypulse.test/map/CP-1001.png?v=" in t
    assert "[🗺️ **Open live map**](https://citypulse.test/incident/CP-1001)" in t
    assert "▰▰▰▱▱ 3/5" in t or "▰▰▰▰▱ 4/5" in t
    assert "### 🏙️ CityPulse · Incident #CP-1001" in t


def test_action_commands_and_recurring(hosted):
    run = hosted["run_task"]
    t = run("Pothole near Marathahalli bridge", None, "alice")
    assert "wa.me/?text=" in t and "x.com/intent/post?text=" in t and "me too CP-1001" in t and "`" not in t
    # me too
    t = run("me too CP-1001", None, "bob")
    assert "You're report #2" in t
    assert "already added" in run("me too #CP-1001", None, "bob")
    # filed with a ticket number
    t = run("filed CP-1001 SAH-12345", None, "bob")
    assert "ticket **SAH-12345**" in t
    assert hosted["q"]("SELECT detail FROM events WHERE kind='filed'")[0]["detail"] == "SAH-12345"
    # fixed: a stranger alone doesn't close it; an original reporter does
    assert "one more person" in run("fixed CP-1001", None, "carol")
    assert "marked fixed" in run("fixed CP-1001", None, "alice")
    assert hosted["q"]("SELECT status FROM incidents WHERE id=1001")[0]["status"] == "fixed"
    # comes back: a new report at the same spot reopens it as recurring
    t = run("Pothole near Marathahalli bridge again", None, "dave")
    assert "Incident #CP-1001" in t and "came back after a fix" in t
    inc = hosted["q"]("SELECT status, recurring_count FROM incidents WHERE id=1001")[0]
    assert inc == {"status": "open", "recurring_count": 1}
    assert "No incident CP-9999" in run("me too CP-9999", None, "x")


def _depth(el):
    kids = el.get("children") or []
    return 1 + max((_depth(k) for k in kids), default=0)


def test_buttons_drive_the_same_commands(hosted):
    run = hosted["run_task"]
    assert "Send a photo" in run("hi") and hosted["_CARD"]["value"][0] == "custom"
    assert _depth(hosted["help_card"]()[1]["root"]) <= 8
    # Tap with empty box: ask where.
    t = run(json.dumps({"action": "report", "category": "pothole"}), None, "alice")
    assert "Where is the pothole" in t
    # Tap with text typed (direct @mention gives JSON with input values).
    t = run(json.dumps({"selection": {"action": "report", "category": "pothole"},
                        "inputs": {"issue": "near Marathahalli bridge"}}), None, "alice")
    assert "Incident #CP-1001" in t and "Pothole" in t
    assert _depth(hosted["_CARD"]["value"][1]["root"]) <= 8
    t = run(json.dumps({"action": "me_too", "code": "CP-1001"}), None, "bob")
    assert "report #2" in t and "![Map of CP-1001]" in t and "Open live map" in t
    t = run(json.dumps({"action": "filed", "code": "CP-1001", "ticket": "BLR-998"}), None, "bob")
    assert "BLR-998" in t
    # Planner-routed tap arrives as a sentence.
    t = run("The user selected It's fixed for incident CP-1001", None, "alice")
    assert "marked fixed" in t
    assert '"FIXED"' in json.dumps(hosted["_CARD"]["value"][1])
    t = run(json.dumps({"action": "status", "area": "Marathahalli bridge"}), None, "carol")
    assert "Open issues within 2 km" in t


def test_questions_get_the_intro_not_a_geocode_error(hosted):
    run = hosted["run_task"]
    for q in ("Tell me what you were created to do", "@city-pulse-936 what can you do?", "who are you",
              "How does this work", "Hello!"):
        t = run(q, None, "dan")
        assert "Send a photo" in t and "couldn't find" not in t, q
        assert hosted["_CARD"]["value"][0] == "custom"
    t = run("asdf qwerty", None, "dan")
    assert "Send a photo" in t
    t = run("Pothole somewhere unknownplace", None, "dan")
    assert "couldn't find" in t


def test_reports_get_the_gba_ward(hosted):
    t = hosted["run_task"]("Pothole near Marathahalli bridge", None, "erin")
    w = hosted["ward_lookup"](12.9569, 77.7011)
    assert w and w["ward_no"] == "45" and w["corporation"] == "East"
    assert "Ward " in t and "City Corporation" in t
    assert len(hosted["_calls"]["wards"]) == 1  # downloaded once, then cached


def test_other_cities_hosted(hosted):
    """Hyderabad report: own bounding box, GHMC routing, no GBA wording; far-away coordinates refused."""
    PLACES["charminar, hyderabad"] = (17.3616, 78.4747, "Charminar", "")
    t = hosted["run_task"]("Garbage dumped near Charminar, Hyderabad", None, "hyd-user")
    assert "GHMC" in t and "Charminar" in t and "GBA" not in t, t
    assert "outside the cities" in hosted["run_task"]("Pothole at 40.7128, -74.0060", None, "ny-user")
    # Bengaluru is unchanged.
    assert "GBA" in hosted["run_task"]("Pothole near Marathahalli bridge", None, "blr-user")


def test_place_only_follow_up_hosted(hosted):
    """After 'couldn't find the place', replying with only the place files the earlier report."""
    run = hosted["run_task"]
    t = run("Big pothole near nowhereville, bikes swerving", None, "fu")
    assert "Reply with just the place" in t
    t = run("Marathahalli bridge", None, "fu")
    assert "CP-" in t and "Pothole" in t, t
    # Questions still get the intro, even with nothing pending.
    assert "Send a photo" in run("what can you do?", None, "fu")
