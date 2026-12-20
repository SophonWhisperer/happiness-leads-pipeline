"""Lead pipeline app. Run `python app.py` and open http://localhost:8000

Two databases, one screen:
  live   = data/leads.db   your real leads: the 99 past ones plus anything you paste in
  replay = data/replay.db  the agents re-running Nov 15 onwards on a fast clock
Standard library only, so there is nothing to install beyond openpyxl for the sheet import.
"""
import json, re, sys, subprocess, os, datetime as dt
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from swarm import config, db
from swarm.agents import triage
from swarm import wa_desktop, meta_ads, ads_analysis, suggest, diagnose, chat, flywheel, programs, gsheet

class _Dbs(dict):
    """"live" is the database of the program picked in the app (each program has its own); "replay" is the demo re-run."""
    def __getitem__(self, k):
        return programs.active()["path"] if k == "live" else dict.__getitem__(self, k)

DBS = _Dbs(live=str(ROOT / "data" / "leads.db"), replay=str(ROOT / "data" / "replay.db"))
config.DB_PATH = str(ROOT / "data" / "leads.db")  # OMBW Dec 3-6, the first program
REPLAY = {"proc": None}

COLUMNS = [  # board columns, left to right, in Aparna's words
    ("New", ["new", "screened", "needs_review"]),
    ("To call", ["ready_to_call", "calling"]),
    ("Did not pick", ["dnp"]),
    ("Graded", ["graded", "purple", "yellow", "blue", "low", "repeater"]),
    ("Follow-up", ["follow_up"]),
    ("Registered", ["registered"]),
    ("Closed", ["closed", "spam", "duplicate"]),
    ("Not a lead", ["not_lead"]),  # friends, wrong numbers: hidden by default, out of every count
]

def meta_spend_until(day, path=None):
    """Actual spend from Meta (the same numbers as the Strategic insights tab), or None if not synced."""
    try:
        with db.conn(path) as c:
            if not c.execute("select 1 from ads where coalesce(sample,0)=0 limit 1").fetchone():
                return None
            rows = c.execute("select day, sum(spend) from ad_daily where day<=? group by day order by day", (day,)).fetchall()
    except Exception:
        return None
    daily = {d: round(v or 0, 2) for d, v in rows}
    return (sum(daily.values()), daily) if daily else None

def budget_until(day):
    f = ROOT / "data" / "budget.json"
    f = f if f.exists() else ROOT / "data" / "sample_budget.json"
    b = json.loads(f.read_text()) if f.exists() else {}
    return sum(v for k, v in b.items() if k <= day), b

def board(which):
    path = DBS[which]
    if not Path(path).exists():
        return {"empty": True}
    with db.conn(path) as c:
        leads = [dict(r) for r in c.execute(
            "select id,name,phone,state,verdict,human_verdict,call_remarks,batch,inquiry_at,ad_message,attempts,reason,past,claimed_by"
            " from leads order by inquiry_at desc")]
        last = c.execute("select max(at) from events").fetchone()[0]
        recent = [dict(r) for r in c.execute(
            "select e.at,e.agent,e.from_state,e.to_state,e.detail,l.name,l.id lead_id from events e join leads l on l.id=e.lead_id"
            " order by e.id desc limit 40")]
    clock = (last or db.now())[:16] if which == "replay" else db.now()[:16]
    day = clock[:10]
    meta = meta_spend_until(day, path) if which == "live" else None
    if meta:
        spend, daily = meta  # Meta's real spend
    elif which == "live" and programs.active()["db"] != "leads.db":
        spend, daily = 0, {}  # a newer program shows no spend until its Meta ad account is pulled
    else:
        spend, daily = budget_until(day)  # the first program's budget sheet
    cols = [{"title": t, "leads": [l for l in leads if l["state"] in s]} for t, s in COLUMNS]
    leads = [l for l in leads if l["state"] != db.NOT_LEAD]  # not leads don't count anywhere
    purple = sum(1 for l in leads if l["verdict"] == "purple" or l["state"] == "registered")
    reg = sum(1 for l in leads if l["state"] == "registered")
    called = sum(1 for l in leads if l["state"] not in ("new", "screened", "ready_to_call", "duplicate"))
    yr = int(day[:4])
    for l in leads:
        if l["state"] == "dnp":  # day of the first unanswered call, so the column can be sorted by it
            ds = sorted(d for d, _ in suggest.tries(l["call_remarks"], yr) if d)
            l["dnp_day"] = ds[0].isoformat() if ds else (l["inquiry_at"] or "")[:10]
            l["dnp_last"] = ds[-1].isoformat() if ds else None
    for c in cols:
        if c["title"] == "Did not pick":
            c["leads"].sort(key=lambda l: l["inquiry_at"] or "")  # when they first messaged
    return {"which": which, "clock": clock, "columns": cols, "sheet": sheet_state() if which == "live" else None, "recent": recent, "program": programs.active()["name"],
            "replay_running": bool(REPLAY["proc"] and REPLAY["proc"].poll() is None),
            "metrics": {"leads": len(leads), "called": called, "purple": purple, "registered": reg,
                        "spend": round(spend), "cost_per_lead": round(spend / len(leads)) if leads else None,
                        "cost_per_purple": round(spend / purple) if purple else None,
                        "cost_per_registration": round(spend / reg) if reg else None},
            "spend_by_day": daily}

def lead_detail(which, lid):
    with db.conn(DBS[which]) as c:
        l = c.execute("select * from leads where id=?", (lid,)).fetchone()
        ev = [dict(r) for r in c.execute("select * from events where lead_id=? order by id", (lid,))]
    return {"lead": dict(l) if l else None, "events": ev}

PHONE = re.compile(r"(\+?91[\s-]?)?([6-9]\d{4}[\s-]?\d{5})")

def paste_leads(text):
    """One lead per line, in any of these shapes: "Name, 98765 43210, message" / "98765 43210 Name"."""
    added, skipped = [], []
    for line in text.splitlines():
        m = PHONE.search(line)
        if not m:
            if line.strip():
                skipped.append(line.strip()[:60])
            continue
        rest = (line[:m.start()] + " | " + line[m.end():]).strip(" ,|\t-")
        parts = [p.strip() for p in re.split(r"[,|\t]", rest) if p.strip()]
        name, msg = (parts[0] if parts else ""), " / ".join(parts[1:])
        lid, new = db.add_lead(name, m.group(2), msg, agent="you (pasted)")
        if new:
            carry_past(lid, m.group(2), programs.active())
            _enqueue(lid, "you (pasted)")
            added.append({"id": lid, "name": name, "state": db.get(lid)["state"]})
        else:
            skipped.append(f"{name or m.group(2)}: already in your leads")
    return {"added": added, "skipped": skipped}

def _enqueue(lid, agent):
    """New lead -> duplicate check -> waiting for a call today."""
    triage.run(db.get(lid))
    if db.get(lid)["state"] == "screened":
        db.move(lid, "ready_to_call", "orchestrator", next_action_at=db.now())

def _since(p):
    """Only chats that start on or after the program's leads-from date count, so older chats on a
    WhatsApp number (customers, friends) never turn into leads."""
    return dt.datetime.fromisoformat(p.get("leads_from") or config.get("FETCH_SINCE", "2026-11-15")).astimezone()

def _real_ads(p):
    if not Path(p["path"]).exists():
        return []
    try:
        with db.conn(p["path"]) as c:
            return [dict(r) for r in c.execute("select * from ads where sample=0")]
    except Exception:
        return []

def _floor():
    """The earliest date any program counts chats from. A chat started between this and the program's own date
    still counts if they wrote again after it, unless they're already a lead in some program."""
    days = [p.get("leads_from") for p in programs.every() if p.get("leads_from")]
    return dt.datetime.fromisoformat(min(days)).astimezone() if days else None

def program_for_ad(ad_ref, here):
    """The program whose Meta ads include the ad on this WhatsApp ad card. Stays with `here` (the program picked
    in the app) when its own ads match, when there's no card, or when `here` has no Meta ads to compare against yet
    (a creative reused from an older program mustn't pull a new lead back into it)."""
    mine = _real_ads(here)
    if not ad_ref or not mine or ads_analysis.best_ad(ad_ref, mine):
        return here
    for p in programs.every():
        if p["id"] != here["id"]:
            ads = _real_ads(p)
            if ads and ads_analysis.best_ad(ad_ref, ads):
                return p
    return here

GRADE_WORD = {"purple": "High Intent", "yellow": "Mid Intent", "blue": "Next course high intent", "low": "Unqualified",
              "spam": "Spam", "repeater": "Repeater", "dnp": "DNP"}

def past_line(p, l):
    """One line about what happened when this person asked about an earlier program."""
    grade = "Registered" if l["state"] == "registered" else GRADE_WORD.get(l["verdict"] or ("dnp" if l["state"] == "dnp" else ""), "not graded")
    last = (l.get("call_remarks") or "").split(" ----- ")[0].split(" || ")[0].strip()
    when = (l.get("inquiry_at") or "")[:10]
    return f"Asked about {p['name']}" + (f" on {when}" if when else "") + f" · {grade}" + (f" · last note: {last[:160]}" if last else "")

def carry_past(lid, phone, here):
    """A returning lead: note their history from other programs on the new card, and close their old card
    so nobody calls them twice. Their old program's numbers keep their grade."""
    past = programs.elsewhere(phone, here["id"])
    if not past:
        return
    with db.conn(here["path"]) as c:
        c.execute("update leads set past=? where id=?", (" / ".join(past_line(p, l) for p, l in past), lid))
    for p, l in past:
        if l["state"] in db.TERMINAL:
            continue
        with db.conn(p["path"]) as c:
            c.execute("update leads set state='closed', next_action_at=null, updated_at=? where id=?", (db.now(), l["id"]))
            db.log(c, l["id"], "you (moved)", l["state"], "closed", {"why": f"now a lead for {here['name']}"})

def fetch_whatsapp():
    """New WhatsApp chats -> leads of the program picked in the app, unless the ad card shows they tapped
    another program's ad. Someone who asked about an earlier program comes back as a new lead, with that history."""
    here = programs.active()
    try:
        found = wa_desktop.new_inquiries(_since(here), config.get("WA_STORE"), floor=_floor())
    except wa_desktop.FetchError as e:
        return {"error": str(e)}
    added, known, named, returning, elsewhere, skipped = [], 0, 0, 0, {}, 0
    skip = programs.not_leads()
    for f in found:
        if not f["phone"]:
            f["phone"] = "lid:" + f["lid"].split("@")[0]
        if db.norm_phone(f["phone"]) in skip:
            skipped += 1  # marked "Not a lead" in some program
            continue
        target = program_for_ad(f.get("ad_ref"), here)
        with programs.using(target["id"]):
            with db.conn() as c:
                row = c.execute("select id, name from leads where phone=?", (db.norm_phone(f["phone"]),)).fetchone()
                if row:
                    known += 1
                    if f.get("ad_ref"):  # the ad card, for leads fetched before the app could read it
                        c.execute("update leads set ad_ref=? where id=? and (ad_ref is null or ad_ref='')", (f["ad_ref"], row["id"]))
                    if f["name"] and not wa_desktop.real_name(row["name"]):  # fill names missing (or just a number) from earlier fetches
                        c.execute("update leads set name=?, name_key=? where id=?", (f["name"], db.name_key(f["name"]), row["id"]))
                        named += 1
                    continue
            if f.get("early") and programs.elsewhere(f["phone"], target["id"]):
                known += 1  # an older chat that's already a lead in another program: just a reply there, not a new lead
                continue
            lid, _ = db.add_lead(f["name"], f["phone"], f["message"], inquiry_at=f["at"], agent="whatsapp fetch")
            if f.get("ad_ref"):
                with db.conn() as c:
                    c.execute("update leads set ad_ref=? where id=?", (f["ad_ref"], lid))
            if programs.elsewhere(f["phone"], target["id"]):
                returning += 1
            carry_past(lid, f["phone"], target)
            _enqueue(lid, "whatsapp fetch")
            if target["id"] == here["id"]:
                added.append({"id": lid, "name": f["name"], "state": db.get(lid)["state"]})
            else:
                elsewhere[target["name"]] = elsewhere.get(target["name"], 0) + 1
    return {"added": added, "already_known": known, "named": named, "checked": len(found),
            "returning": returning, "elsewhere": elsewhere, "program": here["name"], "not_leads": skipped}

def sheet_state():
    """For a program kept in a Google Sheet: read the sheet back (at most once a minute) and say how it went."""
    p = programs.active()
    st = gsheet.pull_soon(p)
    if st is None:
        return None
    return {"url": p["sheet"], "error": st["error"], "last": st["at"] and dt.datetime.fromtimestamp(st["at"]).strftime("%-I:%M%p").lower()}

def sync_sheet():
    """"Sync to Google Sheet": new WhatsApp chats -> leads (the usual Fetch), then the sheet's statuses and notes
    come back (the sheet wins), then leads the sheet hasn't had yet are added as new rows. Existing rows aren't touched."""
    p = programs.active()
    if not p.get("sheet"):
        return {"error": f"{p['name']} has no Google Sheet. Paste its link in Programs first."}
    wa = fetch_whatsapp()
    try:
        out = gsheet.sync(programs.active())
    except gsheet.SheetError as e:
        return {"error": str(e), "fetch": wa}
    return {**out, "fetch": wa, "program": p["name"]}

def to_sheet(which, lid, out):
    """A change made in the app goes to that lead's row in the program's Google Sheet, if it has one."""
    if which == "live" and isinstance(out, dict) and out.get("changed") != [] and programs.active().get("sheet"):
        err = gsheet.write_back(programs.active(), lid)
        if err:
            out["sheet_error"] = err
    return out

CARDS = {}

def refresh_ad_cards(every=600):
    """Re-read the ad card on each WhatsApp chat (which ad the lead tapped) for leads that don't have one yet.
    Adds no leads; runs at most every 10 minutes per program; quietly skipped where WhatsApp for Mac isn't there."""
    import time
    here = programs.active()
    if time.time() - CARDS.get(here["id"], 0) < every:
        return
    CARDS[here["id"]] = time.time()
    try:
        found = [f for f in wa_desktop.new_inquiries(_since(here), config.get("WA_STORE")) if f.get("ad_ref")]
    except Exception:
        return
    with db.conn(here["path"]) as c:
        for f in found:
            phone = f["phone"] or ("lid:" + f["lid"].split("@")[0] if f.get("lid") else None)
            if phone:
                c.execute("update leads set ad_ref=? where phone=? and (ad_ref is null or ad_ref='')", (f["ad_ref"], db.norm_phone(phone)))

# "To call" = never called yet. Follow up = purple, yellow and blue leads that are due (purple shown first).
TO_CALL = ("new", "screened", "needs_review", "ready_to_call")
FOLLOW = ("follow_up", "purple")

def today():
    end = dt.datetime.now().replace(hour=23, minute=59).isoformat(timespec="seconds")
    with db.conn() as c:
        rows = [dict(r) for r in c.execute(
            "select id,name,phone,state,verdict,call_remarks,batch,inquiry_at,ad_message,attempts,next_action_at,past,claimed_by"
            " from leads where state in (%s) order by inquiry_at" % ",".join("?" * (len(TO_CALL) + len(FOLLOW))),
            (*TO_CALL, *FOLLOW))]
    due = lambda r: not r["next_action_at"] or r["next_action_at"] <= end
    # a lead you moved back to "To call" by hand shows up again even if it was called before
    to_call = [r for r in rows if r["state"] in TO_CALL and (r["attempts"] == 0 or r["state"] == "ready_to_call")]
    follow = [r for r in rows if r["state"] in FOLLOW and r["verdict"] in ("purple", "yellow", "blue") and due(r)]
    for r in to_call:
        r["say"] = say_line(r, "new")
    for r in follow:
        r["say"] = say_line(r, r["verdict"])
        asked = (r["inquiry_at"] or "")[:10]  # a follow-up can't be before they first messaged
        r["last_contact"] = max(suggest.last_day(r["call_remarks"], dt.date.today().year) or "", asked) or None
    return {"to_call": to_call, "follow_up": follow, "now": db.now()[:16], "sheet": sheet_state()}

def say_line(r, kind):
    """One line of what to say, from the Call Planner's rules (no AI needed)."""
    from swarm.agents import planner
    try:
        return planner.rule_line({"kind": kind, "notes": planner._last(r.get("call_remarks") or r.get("last_note")),
                                  "ad_message": r.get("ad_message")}, None)
    except Exception:
        return ""

def suggestions():
    groups = suggest.dnp_suggestions(DBS["live"])
    with db.conn(DBS["live"]) as c:
        owner = dict(c.execute("select id, claimed_by from leads where claimed_by is not null").fetchall())
    for g in groups:
        for l in g["leads"]:
            l["say"] = say_line(l, "dnp")
            l["claimed_by"] = owner.get(l["id"])
    return groups

def stamp():
    n = dt.datetime.now()
    return n.strftime("%b %-d %-I:%M%p").replace("AM", "am").replace("PM", "pm")

def record_call(lid, remarks, verdict, batch=None, who=None):
    """Someone logs a call they made. Same state machine and audit log as the AI caller will use.
    The events log records who made it, and the lead becomes theirs if nobody had claimed it."""
    me = who or "you"
    lead = db.get(lid)
    if who and not lead["claimed_by"]:
        claim("live", lid, who)
    note = f"{(remarks or '').strip()} || {stamp()}" if verdict != "dnp" else f"DNP {stamp()}" + (f" {remarks.strip()}" if remarks and remarks.strip() else "")
    merged = note + (" ----- " + lead["call_remarks"] if lead["call_remarks"] else "")
    if verdict == "registered":
        db.move(lid, "registered", me, {"remarks": note}, call_remarks=merged, verdict="purple")
        return {"state": "registered"}
    if verdict == "not_lead":
        with db.conn() as c:
            c.execute("update leads set state='not_lead', next_action_at=null, call_remarks=? where id=?", (merged, lid))
            db.log(c, lid, me, lead["state"], "not_lead", {"why": "not a lead"})
        programs.set_not_lead(lead["phone"], True)
        return {"state": "not_lead"}
    if lead["state"] in ("new", "needs_review"):
        db.move(lid, "screened", me)
    if db.get(lid)["state"] == "screened":
        db.move(lid, "ready_to_call", me)
    if db.get(lid)["state"] in ("purple", "yellow", "blue"):
        db.move(lid, "follow_up", me)
    db.move(lid, "calling", me, {"by": who or "Aparna"}, attempts=db.get(lid)["attempts"] + 1)
    if verdict == "dnp":
        nxt = db.dnp_retry_at()  # off today's list, back on it 6 hours later
        db.move(lid, "dnp", me, {"remarks": note}, call_remarks=merged, next_action_at=nxt)
        return {"state": "dnp", "back_at": nxt}
    db.move(lid, "graded", me, {"remarks": note}, call_remarks=merged, verdict=verdict,
            human_verdict=verdict, batch=batch or lead["batch"])
    db.move(lid, verdict, me)
    if verdict in ("purple", "yellow", "blue"):
        days = config.FOLLOW_UP_DAYS[verdict]
        nxt = (dt.datetime.now() + dt.timedelta(days=days)).replace(hour=10, minute=0).isoformat(timespec="seconds")
        db.move(lid, "follow_up", "orchestrator", {"follow_up_in_days": days}, next_action_at=nxt)
    elif verdict in ("low", "repeater"):
        db.move(lid, "closed", "orchestrator")
    return {"state": db.get(lid)["state"]}

# Moving a card by hand: the column she drops it in, mapped to a state. This is her override of the
# state machine, so it skips TRANSITIONS but is written to the events log like every other change.
MOVE_TO = {"New": "new", "To call": "ready_to_call", "Did not pick": "dnp", "Graded": None,
           "Follow-up": "follow_up", "Registered": "registered", "Closed": "closed", "Not a lead": "not_lead"}
GRADES = ("purple", "yellow", "blue", "low")

def _at10(days):
    return (dt.datetime.now() + dt.timedelta(days=days)).replace(hour=10, minute=0, second=0).isoformat(timespec="seconds")

def override(which, lid, verdict, who=None):
    """A colour tap is her grade, so the card goes where that grade belongs:
    purple/yellow/blue -> Follow-up (on the usual 2/3-day clock unless a date is already set),
    unqualified -> Closed, spam -> Closed as spam. Registered cards only change colour."""
    with db.conn(DBS[which]) as c:
        cur = c.execute("select state, verdict, next_action_at from leads where id=?", (lid,)).fetchone()
        to, nxt = cur["state"], cur["next_action_at"]
        if cur["state"] != "registered":
            if verdict in ("purple", "yellow", "blue"):
                to = "follow_up"
                if cur["state"] != "follow_up" or not nxt:
                    nxt = _at10(config.FOLLOW_UP_DAYS[verdict])
            elif verdict == "low":
                to, nxt = "closed", None
            elif verdict == "spam":
                to, nxt = "spam", None
        c.execute("update leads set human_verdict=?, verdict=?, state=?, next_action_at=?, updated_at=? where id=?",
                  (verdict, verdict, to, nxt, db.now(), lid))
        db.log(c, lid, f"{who or 'you'} (override)", cur["state"], to, {"verdict": {"from": cur["verdict"], "to": verdict}})
    if which == "live" and cur["state"] == db.NOT_LEAD and to != db.NOT_LEAD:
        programs.set_not_lead(db.get(lid)["phone"], False)  # graded, so it's a lead after all
    return {"ok": True, "state": to}

def move_lead(which, lid, column, follow_on=None, who=None):
    if column not in MOVE_TO:
        raise ValueError(f"unknown column {column}")
    with db.conn(DBS[which]) as c:
        l = c.execute("select * from leads where id=?", (lid,)).fetchone()
        to, nxt = MOVE_TO[column], l["next_action_at"]
        if column == "Graded":
            to = l["verdict"] if l["verdict"] in GRADES else "graded"
        if to == "follow_up":
            nxt = (follow_on + "T10:00:00") if follow_on else _at10(config.FOLLOW_UP_DAYS.get(l["verdict"] or "", 2))
        elif to == "dnp":
            nxt = _at10(1)
        elif to in ("new", "ready_to_call"):
            nxt = db.now()
        elif to in db.TERMINAL:
            nxt = None
        verdict = "purple" if to == "registered" and not l["verdict"] else l["verdict"]
        c.execute("update leads set state=?, next_action_at=?, verdict=?, updated_at=? where id=?",
                  (to, nxt, verdict, db.now(), lid))
        db.log(c, lid, f"{who or 'you'} (moved)", l["state"], to, {"column": column, **({"next": nxt[:10]} if nxt and to == "follow_up" else {})})
    if which == "live" and (to == db.NOT_LEAD) != (l["state"] == db.NOT_LEAD):
        programs.set_not_lead(l["phone"], to == db.NOT_LEAD)  # Fetch skips it in every program, or stops skipping it
    return {"state": to}

def picked_up_note(lead, note):
    """A note typed on a DNP card that isn't another no-pickup means she got through: grade it."""
    return lead["state"] == "dnp" and (note or "").strip() and not suggest.NO_PICKUP.search(note)

def grade_remarks(remarks):
    """Her remarks -> colour, with the Grader agent (her own remark rules offline, Claude when connected)."""
    from swarm.agents import grader
    try:
        v = grader.grade(remarks).get("verdict")
    except Exception:
        v = None
    if v not in ("purple", "yellow", "blue", "low", "spam", "repeater"):
        v = grader.rules_grade(remarks)["verdict"]
    return v if v in ("purple", "yellow", "blue", "low", "spam", "repeater") else "low"

def edit_lead(which, lid, body, who=None):
    """Update a card with the latest: a new dated note on top, or fixes to name, remarks, batch, follow-up date."""
    with db.conn(DBS[which]) as c:
        l = c.execute("select * from leads where id=?", (lid,)).fetchone()
    if which == "live" and body.get("grade", True) and picked_up_note(l, body.get("note")):
        # A DNP that picked up: grade the note and move it out of DNP, exactly like logging the call.
        # Only a name fix rides along: the old remarks and retry date in the form are now out of date.
        note = body["note"].strip()
        v = grade_remarks(note)
        r = record_call(lid, note, "not_lead" if v == "spam" else v, body.get("batch") or None, who)
        if "name" in body:
            edit_lead(which, lid, {"name": body["name"]})
        return {"ok": True, "changed": ["call_remarks"], "graded": v, "state": r["state"]}
    with db.conn(DBS[which]) as c:
        changes = {}
        if "name" in body and (body["name"] or "").strip() != (l["name"] or ""):
            changes["name"] = body["name"].strip()
            changes["name_key"] = db.name_key(changes["name"])
        remarks = l["call_remarks"] or ""
        if "remarks" in body and (body["remarks"] or "").strip() != remarks:
            remarks = changes["call_remarks"] = body["remarks"].strip()
        if (body.get("note") or "").strip():
            note = f"{body['note'].strip()} || {stamp()}"
            changes["call_remarks"] = note + (" ----- " + remarks if remarks else "")
        if "batch" in body and (body["batch"] or None) != (l["batch"] or None):
            changes["batch"] = body["batch"] or None
        if body.get("next_on") and (l["next_action_at"] or "")[:10] != body["next_on"]:
            changes["next_action_at"] = body["next_on"] + "T10:00:00"
        if not changes:
            return {"ok": True, "changed": []}
        changes["updated_at"] = db.now()
        c.execute("update leads set %s where id=?" % ", ".join(f"{k}=?" for k in changes), (*changes.values(), lid))
        shown = {k: v for k, v in changes.items() if k not in ("name_key", "updated_at")}
        if "call_remarks" in shown:
            shown["call_remarks"] = (body.get("note") or "").strip() or "remarks edited"
        db.log(c, lid, f"{who or 'you'} (edited)", l["state"], l["state"], shown)
    return {"ok": True, "changed": [k for k in shown]}

WARM = ("blue", "purple", "yellow")  # next-course high intent first: they asked for a later date

def bring_over_list(src_id):
    """Warm leads (High Intent, Mid Intent, Next course high intent) from another program that aren't in this one yet."""
    here, src = programs.active(), programs.get(src_id)
    if not src or src["id"] == here["id"] or not Path(src["path"]).exists():
        return {"from": src and src["name"], "leads": []}
    with db.conn(src["path"]) as c:
        rows = [dict(r) for r in c.execute(
            "select id,name,phone,state,verdict,call_remarks,inquiry_at from leads where verdict in (?,?,?)"
            " and state not in ('registered','closed','spam','duplicate','not_lead')"
            " order by case verdict when 'blue' then 0 when 'purple' then 1 else 2 end, inquiry_at desc", WARM)]
    with db.conn(here["path"]) as c:
        have = {r[0] for r in c.execute("select phone from leads")}
    return {"from": src["name"], "to": here["name"],
            "leads": [{**r, "past": past_line(src, r)} for r in rows if r["phone"] not in have]}

def bring_over(src_id, ids):
    """Copy the chosen leads into this program's New list, with their history from the old program,
    and close their old cards so they aren't called twice."""
    here, src = programs.active(), programs.get(src_id)
    if not src or src["id"] == here["id"]:
        return {"error": "Pick another program to bring leads from."}
    want = {int(i) for i in ids or []}
    rows = [l for l in bring_over_list(src_id)["leads"] if l["id"] in want]
    added = []
    for l in rows:
        with db.conn(src["path"]) as c:
            msg = c.execute("select ad_message from leads where id=?", (l["id"],)).fetchone()[0]
        lid, new = db.add_lead(l["name"], l["phone"], msg or "", agent=f"you (from {src['name']})")
        if new:
            carry_past(lid, l["phone"], here)
            _enqueue(lid, "you (brought over)")
            added.append(lid)
    return {"added": len(added)}

def claim(which, lid, who, release=False, force=False, to=None):
    """Put a name on a lead before calling it, so nobody else calls the same person.
    Taking a lead someone else holds needs force (the "Take over" button); anyone can release.
    `to` hands it to a named volunteer (the Volunteer owner picker on a card)."""
    to = re.sub(r"\s+", " ", to or "").strip()[:40]
    if to:
        add_person(to)
        who, force = to, True
    with db.conn(DBS[which]) as c:
        l = c.execute("select state, claimed_by from leads where id=?", (lid,)).fetchone()
        if not l:
            raise ValueError("no such lead")
        if release:
            new = None
        else:
            if not who:
                raise ValueError("Tell the app your name first.")
            if l["claimed_by"] and l["claimed_by"] != who and not force:
                return {"ok": False, "claimed_by": l["claimed_by"], "error": f"{l['claimed_by']} is already on this lead."}
            new = who
        if new == l["claimed_by"]:
            return {"ok": True, "claimed_by": new}
        c.execute("update leads set claimed_by=?, claimed_at=? where id=?", (new, db.now() if new else None, lid))
        db.log(c, lid, who or "you", l["state"], l["state"], {"claimed_by": {"from": l["claimed_by"], "to": new}})
    return {"ok": True, "claimed_by": new}

PEOPLE = ROOT / "data" / "people.json"

def people():
    """Everyone who has used the app: the names picked at login, plus anyone on a lead."""
    names = set(json.loads(PEOPLE.read_text())) if PEOPLE.exists() else set()
    for p in programs.every():
        if Path(p["path"]).exists():
            try:
                with db.conn(p["path"]) as c:
                    names |= {r[0] for r in c.execute("select distinct claimed_by from leads where claimed_by is not null")}
            except Exception:
                pass
    return sorted(n for n in names if n)

def add_person(name):
    name = re.sub(r"\s+", " ", (name or "")).strip()[:40]
    names = set(json.loads(PEOPLE.read_text())) if PEOPLE.exists() else set()
    if name and name not in names:
        PEOPLE.write_text(json.dumps(sorted(names | {name}), ensure_ascii=False))
    return people()

def campaign_list():
    """The Meta campaigns in this program's ad account, and which program each one counts for."""
    here = programs.active()
    acct = programs.ad_account()
    if not acct or not config.get("META_TOKEN"):
        return {"campaigns": [], "why": "Add META_AD_ACCOUNT to settings.env first." if not acct else "Meta isn't connected (META_TOKEN)."}
    try:
        camps = meta_ads.account_campaigns(config.get("META_TOKEN"), acct)
    except meta_ads.AdsError as e:
        return {"campaigns": [], "why": str(e)}
    sharing = programs.every()
    ticked = {c: p["name"] for p in sharing for c in p.get("campaigns") or []}
    owner = programs.get(programs.rest_owner() or "")
    rest = [owner["name"]] if owner else []
    for c in camps:
        c["program"] = ticked.get(c["id"]) or (rest[0] if rest else None)
        c["mine"] = c["id"] in (here.get("campaigns") or [])
    return {"campaigns": camps, "rest": rest, "programs_on_account": [p["name"] for p in sharing]}

def start_replay(speed):
    if REPLAY["proc"] and REPLAY["proc"].poll() is None:
        REPLAY["proc"].terminate()
    env = dict(os.environ, LEADS_DB=DBS["replay"])
    REPLAY["proc"] = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "replay.py"), "--speed", str(speed)],
                                      env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"started": True}

OWNER_ONLY = ("/api/ads/sync", "/api/programs", "/api/flywheel/run", "/api/flywheel/approve", "/api/replay")

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def who(self):
        """The name this person typed when they first opened the app (sent by the page on every request)."""
        n = re.sub(r"\s+", " ", unquote(self.headers.get("X-Who") or "")).strip()[:40]
        return n or None

    def is_owner(self):
        """On the Mac itself there's no Tailscale header, so that's Aparna. Through Tailscale, the
        Tailscale-User-Login header says who it is (Tailscale sets it; a visitor can't fake it).
        OWNER_LOGIN in settings.env lets her use her own phone or laptop over Tailscale too."""
        login = (self.headers.get("Tailscale-User-Login") or "").strip().lower()
        owners = {x.strip().lower() for x in (config.get("OWNER_LOGIN") or "").split(",") if x.strip()}
        return not login or login in owners

    def send(self, obj, code=200, ctype="application/json"):
        body = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        programs.use(self.headers.get("X-Program") or q.get("program"))  # the program picked in the app
        which = q.get("db", "live") if q.get("db") in DBS else "live"
        m = re.fullmatch(r"/creatives/([\w.-]+\.(png|jpg|jpeg|webp))", u.path)
        if m:  # her ad images, kept locally in data/creatives (not in git)
            f = ROOT / "data" / "creatives" / m.group(1)
            if f.is_file():
                return self.send(f.read_bytes(), ctype="image/" + ("jpeg" if m.group(2) in ("jpg", "jpeg") else m.group(2)))
            return self.send({"error": "not found"}, 404)
        if u.path in ("/", "/index.html"):
            return self.send((ROOT / "web" / "index.html").read_bytes(), ctype="text/html; charset=utf-8")
        if u.path == "/api/me":
            tn = self.headers.get("Tailscale-User-Name") or ""
            return self.send({"owner": self.is_owner(), "suggest": "" if "=?" in tn else tn.split(" ")[0], "people": people()})
        if u.path == "/api/board":
            return self.send(board(which))
        if u.path == "/api/programs":
            return self.send({**programs.summary(), "active": programs.active()["id"], "facts": programs.facts()})
        if u.path == "/api/meta/campaigns":
            return self.send(campaign_list())
        if u.path == "/api/bring_over":
            return self.send(bring_over_list(q.get("from")))
        m = re.fullmatch(r"/api/lead/(\d+)", u.path)
        if m:
            return self.send(lead_detail(which, int(m.group(1))))
        if u.path == "/api/ads":
            err = None
            refresh_ad_cards()
            if config.get("META_TOKEN"):
                err = meta_ads.ensure_fresh()   # always Meta's own numbers, re-pulled when over 10 minutes old
            elif programs.active()["db"] == "leads.db":
                ads_analysis.ensure_sample()    # labelled sample ads, only for the first program
            at, _ = meta_ads.last_sync()
            return self.send({**ads_analysis.analyse(), "connected": bool(config.get("META_TOKEN")),
                              "sync_error": err, "last_sync": at})
        m = re.fullmatch(r"/api/flywheel/job/(\w+)", u.path)
        if m:
            return self.send(flywheel.job(m.group(1)))
        if u.path == "/api/suggestions":
            return self.send({"groups": suggestions(), "today": db.now()[:10]})
        if u.path == "/api/today":
            return self.send(today())
        if u.path == "/api/diagnose":
            return self.send(diagnose.view(float(q.get("since", 0) or 0)))
        if u.path == "/api/ops":
            return self.send(diagnose.ops_activity(DBS["live"]))
        m = re.fullmatch(r"/api/diagnose/agent/(\w+)", u.path)
        if m:
            r = diagnose.CURRENT["run"]
            return self.send({"out": r.agent_detail(m.group(1)) if r else None})
        if u.path == "/api/grader":
            f = ROOT / "data" / "grader_eval.json"
            return self.send(json.loads(f.read_text()) if f.exists() else {})
        self.send({"error": "not found"}, 404)

    def do_POST(self):
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if u.path in OWNER_ONLY and not self.is_owner():
            return self.send({"error": "Only Aparna can do this. Ask her to run it from her Mac."}, 403)
        programs.use(self.headers.get("X-Program") or body.get("program"))
        if u.path == "/api/programs":
            try:
                return self.send({"program": programs.save(body), **programs.summary()})
            except ValueError as e:
                return self.send({"error": str(e)}, 400)
        if u.path == "/api/bring_over":
            return self.send(bring_over(body.get("from"), body.get("ids")))
        if u.path == "/api/people":
            return self.send({"people": add_person(body.get("name"))})
        if u.path == "/api/leads":
            return self.send(paste_leads(body.get("text", "")))
        if u.path == "/api/ads/sync":
            try:
                return self.send(meta_ads.sync())
            except meta_ads.AdsError as e:
                return self.send({"error": str(e)})
        if u.path == "/api/flywheel/run":
            if body.get("do") not in ("creative", "variations"):
                return self.send({"error": "unknown action"}, 400)
            return self.send(flywheel.start(body["do"], body.get("ad"), DBS["live"]))
        if u.path == "/api/flywheel/approve":
            return self.send(flywheel.approve(body.get("job"), int(body.get("i", -1))))
        if u.path == "/api/chat":
            return self.send(chat.ask((body.get("q") or "").strip()[:2000], body.get("history") or [], DBS["live"], self.who()))
        if u.path == "/api/diagnose":
            return self.send(diagnose.start(DBS["live"], demo=bool(body.get("demo"))))
        if u.path == "/api/fetch":
            return self.send(fetch_whatsapp())
        if u.path == "/api/sheet/sync":
            return self.send(sync_sheet())
        m = re.fullmatch(r"/api/lead/(\d+)/call", u.path)
        if m:
            try:
                lid = int(m.group(1))
                return self.send(to_sheet("live", lid, record_call(lid, body.get("remarks", ""), body["verdict"], body.get("batch"), self.who())))
            except ValueError as e:
                return self.send({"error": str(e)}, 400)
        m = re.fullmatch(r"/api/lead/(\d+)/(move|edit)", u.path)
        if m:
            which = body.get("db") if body.get("db") in DBS else "live"
            try:
                lid = int(m.group(1))
                if m.group(2) == "move":
                    return self.send(to_sheet(which, lid, move_lead(which, lid, body["column"], body.get("follow_on"), self.who())))
                return self.send(to_sheet(which, lid, edit_lead(which, lid, body, self.who())))
            except (ValueError, KeyError) as e:
                return self.send({"error": str(e)}, 400)
        if u.path == "/api/replay":
            return self.send(start_replay(float(body.get("speed", 0.08))))
        m = re.fullmatch(r"/api/lead/(\d+)/claim", u.path)
        if m:
            which = body.get("db") if body.get("db") in DBS else "live"
            try:
                lid = int(m.group(1))
                return self.send(to_sheet(which, lid, claim(which, lid, self.who(), bool(body.get("release")), bool(body.get("force")), body.get("to"))))
            except ValueError as e:
                return self.send({"error": str(e)}, 400)
        m = re.fullmatch(r"/api/lead/(\d+)/override", u.path)
        if m:
            which = body.get("db", "live")
            return self.send(to_sheet(which, int(m.group(1)), override(which, int(m.group(1)), body["verdict"], self.who())))
        self.send({"error": "not found"}, 404)

if __name__ == "__main__":
    for p in programs.every():
        db.init(p["path"])
    port = int(os.environ.get("PORT", 8000))
    if config.get("META_TOKEN"):  # pull the latest ad numbers for each program in the background on start
        import threading
        def _bg():
            for p in programs.every():
                if not programs.ad_account():
                    break
                try:
                    meta_ads.sync(path=p["path"])
                except Exception as e:
                    print(f"Meta sync skipped for {p['name']}:", e)
        threading.Thread(target=_bg, daemon=True).start()
    print(f"Lead pipeline running at http://localhost:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
