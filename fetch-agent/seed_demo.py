"""Seed a few clearly-labelled DEMO incidents (is_demo=1, shown with a 'demo' badge).

python seed_demo.py          # adds demo rows
python seed_demo.py --clear  # removes them again
"""
import asyncio
import sys
import time

from citypulse import pipeline, store

DEMO = [
    ("Pothole at 12.95600, 77.70150 near Marathahalli bridge, two-wheelers swerving", "demo-1", 9),
    ("Pothole at 12.95610, 77.70160 near Marathahalli bridge", "demo-2", 5),
    ("Pothole at 12.95590, 77.70140 near Marathahalli bridge, deep", "demo-3", 1),
    ("Garbage dumped at 12.93450, 77.61120 opposite Forum Mall", "demo-4", 3),
    ("Streetlight not working at 12.97840, 77.64080 on 100 Feet Road", "demo-5", 2),
]


def main() -> None:
    pipeline.init()
    if "--clear" in sys.argv:
        with store.connect() as con:
            ids = [r[0] for r in con.execute("SELECT id FROM incidents WHERE is_demo=1")]
            con.executemany("DELETE FROM reports WHERE incident_id=?", [(i,) for i in ids])
            con.executemany("DELETE FROM updates WHERE incident_id=?", [(i,) for i in ids])
            con.execute("DELETE FROM incidents WHERE is_demo=1")
        print(f"removed {len(ids)} demo incidents")
        return
    for text, sender, days_ago in DEMO:
        r = asyncio.run(pipeline.run_specialist_task(text, sender=sender))
        iid = r.get("incident_id")
        if iid:
            back = time.time() - days_ago * 86400
            inc = store.get_incident(iid)
            store.update_incident(iid, {"is_demo": 1, "first_seen": min(inc["first_seen"], back)})
            print(store.code(iid), r["text"].splitlines()[1])


if __name__ == "__main__":
    main()
