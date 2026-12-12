# CityPulse: Bengaluru's civic issue agent

Send a photo and one line ("Pothole near Marathahalli bridge, two-wheelers swerving") to the agent on ASI:One.
In a few seconds it classifies the issue, pins the place and ward, merges it with earlier reports of the same
problem, scores the priority, picks the department, and hands back a ready-to-file complaint plus a public map link.

CityPulse is a citizen-side layer: it prepares complaints, it does not file them and is not an official GBA service.

## How a report flows (`citypulse/pipeline.py`)

1. **In parallel** (budget 13 s, under the 15 s SLA):
   - **Vision**, `classify.py`: Google Gemini (free tier, `GEMINI_API_KEY`) reads the photo and returns category,
     severity 1 to 5 and a one-line description. 10 s cap including the image download. No key, quota hit,
     timeout or bad JSON falls back to keyword rules. The card footer says which one ran.
   - **Geocode**, `geocode.py`: pulls the place out of the sentence, asks OpenStreetMap Nominatim, Bengaluru box only,
     1 request/s, results cached in SQLite. Coordinates in the text (`12.9352, 77.6245`) skip the lookup.
2. **Ward**, `wards.py`: point-in-polygon over the GBA ward map (KML or GeoJSON). No ward file yet means the OSM locality is used.
3. **Duplicates**, `store.py`: same category, within 75 m, seen in the last 30 days, still open means merge ("You're report #3").
   The same reporter twice is not counted twice. Reporter ids are stored only as salted hashes.
4. **Priority**, `priority.py`: additive points (severity, report count, age, recent, near school/junction/metro, came back after a fix).
   The card lists the reasons.
5. **Routing**, `priority.py`: category to department, prefixed with the ward's city corporation when known.

Other messages: `help`, `status near Indiranagar` (top open issues within 2 km), `CP-1001` (one incident).

## Run

```bash
pip install -r requirements.txt
cp .env.example .env        # keep your registered AGENT_SEED
python agent.py --local-test "Pothole near Marathahalli bridge, two-wheelers swerving"
python agent.py --web-only  # map only, http://localhost:8000
python agent.py             # agent (mailbox) + map in one process; map on $PORT
python seed_demo.py         # adds 5 demo incidents, shown with a "demo" badge; --clear removes them
pip install -r requirements-dev.txt && python -m pytest -q tests
```

Web routes: `/` map + counts, `/incident/CP-1001`, `/api/health`, `/api/stats`, `/api/incidents`, `/api/incident/CP-1001`.

## Removing a stray incident

Set `CITYPULSE_ADMIN_TOKEN` on Render to a long random string, then:

```bash
curl -X POST https://citypulse-hk4q.onrender.com/api/admin/incident/CP-1003 \
  -H "X-Admin-Token: $CITYPULSE_ADMIN_TOKEN" -H 'content-type: application/json' \
  -d '{"action":"delete"}'      # or demo | undemo | fixed | open
```

## Database (Turso, free)

Render's free tier wipes the disk on every deploy and restart, so reports are kept in a free
[Turso](https://turso.tech) database. Locally, leave the Turso vars blank and a plain SQLite file is used.

```bash
# once, on your machine (Turso CLI: https://docs.turso.tech/cli/installation)
turso auth signup            # or: turso auth login
turso db create citypulse
turso db show citypulse --url        # -> TURSO_DATABASE_URL (libsql://...)
turso db tokens create citypulse     # -> TURSO_AUTH_TOKEN
```

Put both values in Render's environment (and in `.env` if you want local runs to use it too).
`/api/health` shows `"db": "turso"` when it is connected. The app keeps a local replica in
`data/citypulse.db`: reads are local, writes go to Turso, and the replica is re-synced at startup.

## Ward boundaries

Bengaluru has been five GBA city corporations with 369 wards since the Nov 2025 notification.
Download **"Final Wards Map - 369 Wards" (KML)** from OpenCity's
[GBA Wards Delimitation 2025](https://data.opencity.in/dataset/gba-wards-delimitation-2025) and save it as `data/wards.kml`, then **commit it** (about 2.4 MB) so Render deploys it.
Then check that the names were read correctly:

```bash
python -c "from citypulse import wards; wards.load('data/wards.kml'); print(wards.describe())"
```

If `name`, `number` or `corporation` look wrong, adjust the key guesses in `wards._make_ward`.

## Guesses to check

- `GEMINI_MODEL` default `gemini-3.5-flash-lite` (free tier, Dec 2026): change the env var if Google renames it.
- Photo attachments: the agent uses the attachment's http(s) URL, as in Fetch's image-analysis example. The
  Agentverse storage download in `agent.py` is a fallback written from older examples and is untested.
- Department names under GBA in `priority.DEPARTMENTS`.
