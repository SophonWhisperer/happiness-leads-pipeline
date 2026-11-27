"""Orchestrator: a deterministic loop over the state machine. It decides *who* works on a lead and
*when*; agents decide only what they're asked (is this spam? what grade?). No agent calls another.

Run `python -m swarm.orchestrator` to loop forever, or call tick() from tests and the replay.
"""
import time, datetime as dt
from . import config, db
from .agents import triage, caller, grader, followup

GRADE_STATES = {"purple", "yellow", "blue", "low", "spam", "repeater"}

def later(days=0, hours=0):
    return (db.now_dt() + dt.timedelta(days=days, hours=hours)).isoformat(timespec="seconds")

def on_call_result(lead_id, transcript, picked_up=True):
    """Called by the Bolna webhook (real) or right after a simulated call."""
    lead = db.get(lead_id)
    if not picked_up or not (transcript or "").strip():
        db.move(lead_id, "dnp", "caller", {"attempt": lead["attempts"]},
                next_action_at=later(days=config.FOLLOW_UP_DAYS["dnp"]))
        return "dnp"
    g = grader.grade(transcript)
    v = g.get("verdict", "low")
    if v == "dnp":
        return on_call_result(lead_id, "", picked_up=False)
    if v not in GRADE_STATES:
        v = "low"
    db.move(lead_id, "graded", "grader", g, transcript=transcript, verdict=v, reason=g.get("reason"),
            call_remarks=g.get("remarks"), batch=g.get("batch") or lead["batch"])
    db.move(lead_id, v, "grader", None, next_action_at=db.now())
    return v

def handle(lead, sim_transcripts=None):
    s, lid = lead["state"], lead["id"]
    if s == "new":
        triage.run(lead)
    elif s == "screened":
        db.move(lid, "ready_to_call", "orchestrator", next_action_at=db.now())
    elif s in ("ready_to_call", "dnp", "follow_up") and not caller.in_call_window():
        return  # wait for calling hours; picked up again next tick
    elif s in ("ready_to_call", "dnp"):
        if s == "dnp" and lead["attempts"] >= config.MAX_DNP_ATTEMPTS:
            followup.run(lead, "dnp")  # one WhatsApp nudge before closing
            db.move(lid, "closed", "followup", {"why": f"no answer after {lead['attempts']} calls"})
            return
        call_id, why = caller.start(lead)
        if not call_id:
            with db.conn() as c:
                db.log(c, lid, "caller", s, s, {"skipped": why})
                c.execute("update leads set next_action_at=? where id=?", (later(hours=1), lid))
            return
        if call_id == "sim":
            t, picked = (sim_transcripts or {}).get(lid, ("", False))
            on_call_result(lid, t, picked)
    elif s in ("purple", "yellow", "blue"):
        followup.run(lead, s)
        db.move(lid, "follow_up", "followup", {"kind": s}, next_action_at=later(days=config.FOLLOW_UP_DAYS[s]))
    elif s == "repeater":
        followup.run(lead, "repeater")
        db.move(lid, "closed", "followup", {"why": "sent follow-up session info"})
    elif s == "low":
        db.move(lid, "closed", "orchestrator")
    elif s == "follow_up":
        # One re-call after the follow-up window; registration is marked by Aparna or a payment hook.
        if lead["attempts"] < 2:
            call_id, _ = caller.start(lead)
            if call_id == "sim":
                t, picked = (sim_transcripts or {}).get(lid, ("", False))
                on_call_result(lid, t, picked)
        else:
            db.move(lid, "closed", "followup", {"why": "no registration after follow-ups"})

ACTIVE = ["new", "screened", "ready_to_call", "dnp", "purple", "yellow", "blue", "repeater", "low", "follow_up"]

def tick(sim_transcripts=None):
    n = 0
    for lead in db.due(ACTIVE):
        try:
            handle(lead, sim_transcripts)
            n += 1
        except ValueError as e:  # illegal or raced transition: log and move on, never crash the loop
            with db.conn() as c:
                db.log(c, lead["id"], "orchestrator", lead["state"], lead["state"], {"error": str(e)})
    return n

if __name__ == "__main__":
    db.init()
    print(f"orchestrator running (brain={config.BRAIN}, caller={config.CALLER})")
    while True:
        tick()
        time.sleep(5)
