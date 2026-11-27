"""Replay Aparna's real past leads through the swarm on a simulated clock (Nov 15 -> Nov 27 by default).

Each lead arrives at its real inquiry time, the Triage agent screens it, the Caller "calls" it
(sim: the transcript is her own call remark, and DNP leads never pick up), the Grader grades it,
and follow-ups and DNP retries play out over simulated days. Leads she registered are marked
registered once they reach follow-up, standing in for the payment confirmation.
Usage: python scripts/replay.py [--speed 0.05]   (seconds of real time per simulated hour)
"""
import sys, json, time, argparse, datetime as dt, os
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# Always the replay's own file: the replay wipes and rebuilds it, so it must never be your real leads.
os.environ["LEADS_DB"] = str(ROOT / "data" / "replay.db")
from swarm import config, db, orchestrator

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--speed", type=float, default=0.0)
    ap.add_argument("--until", default="2026-11-27T21:00")
    a = ap.parse_args()
    assert Path(config.DB_PATH).name == "replay.db", "refusing to reset anything but replay.db"
    Path(config.DB_PATH).unlink(missing_ok=True)
    db.init()
    src = ROOT / "data" / "past_leads.json"
    if not src.exists():  # fresh clone: fall back to the anonymised sample
        src = ROOT / "data" / "sample_leads.json"
    leads = json.loads(src.read_text())
    pending = sorted(leads, key=lambda l: l["inquiry_at"])
    clock = dt.datetime.fromisoformat(pending[0]["inquiry_at"]).replace(minute=0)
    end = dt.datetime.fromisoformat(a.until)
    sim, gold_of = {}, {}
    while clock <= end:
        db.CLOCK = clock
        while pending and dt.datetime.fromisoformat(pending[0]["inquiry_at"]) <= clock:
            l = pending.pop(0)
            lid, _ = db.add_lead(l["name"], l["phone"] + f"-{l['sno']}" if not l["phone"].strip() else l["phone"],
                                 l["ad_message"], inquiry_at=l["inquiry_at"])
            with db.conn() as c:  # sim: everyone said yes to a call on WhatsApp
                c.execute("update leads set consent=1 where id=?", (lid,))
            sim[lid] = (l["remarks"], l["gold"] != "dnp")
            gold_of[lid] = l["gold"]
        orchestrator.tick(sim)
        for lead in db.due(["follow_up"], at="9999"):
            if gold_of.get(lead["id"]) == "registered":
                db.move(lead["id"], "registered", "payment(sim)", {"note": "registered on the portal"})
        if a.speed:
            time.sleep(a.speed)
        clock += dt.timedelta(hours=1)
    with db.conn() as c:
        counts = dict(c.execute("select state, count(*) from leads group by state").fetchall())
        verdicts = dict(c.execute("select verdict, count(*) from leads where verdict is not null group by verdict").fetchall())
        ev = c.execute("select count(*) from events").fetchone()[0]
    print("final states:", counts)
    print("grades given:", verdicts, f"| {ev} logged events | db: {config.DB_PATH}")

if __name__ == "__main__":
    main()
