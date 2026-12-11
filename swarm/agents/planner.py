"""Call Planner agent: today's call list in order, why each person is on it, when to ring, and one line
on what to say, based on their own earlier notes. Ordering is plain rules; Claude (if connected) writes
the "what to say" lines in Aparna's Hinglish style."""
import re, datetime as dt
from .. import db, llm, suggest, config
from .insights import WORRIES

TO_CALL = ("new", "screened", "needs_review", "ready_to_call")
PITCH = ("Happiness Program, Dec 3-6, online. Morning or evening batch, 6:30-8:30. Rs 3000 donation. "
         "Sudarshan Kriya breathing technique; people report better sleep, less stress, more energy.")

def _last(r):
    return (r or "").split("-----")[0].strip()

def _ago(t, now):
    try:
        h = (now - dt.datetime.fromisoformat(t[:16])).total_seconds() / 3600
    except Exception:
        return ""
    return f"{round(h)}h ago" if h < 48 else f"{round(h / 24)} days ago"

def _when(batch, kind):
    if kind == "new":
        return "Now, while the ad is fresh"
    if (batch or "").lower().startswith("morn"):
        return "Morning, 10am to 12"
    if (batch or "").lower().startswith("even"):
        return "Evening, 6 to 8pm"
    return "Afternoon or early evening"

def rule_line(p, worries):
    notes = (p.get("notes") or "").lower()
    w = next((k for k, pat in WORRIES if re.search(pat, notes)), None)
    if p["kind"] == "new":
        q = (p.get("ad_message") or "").lower()
        if re.search(r"fee|cost|price|charge|free", q):
            return "They asked about price: lead with what they get in 4 days, then say it's a ₹3,000 donation."
        if re.search(r"tim|date|when|batch", q):
            return "They asked about timings: offer both batches (6:30-8:30 morning or evening) and ask which suits."
        return "Namaste, you asked about the Happiness Program on WhatsApp. Ask what made them curious, then share Dec 3-6 dates."
    if w and w.startswith("Price"):
        return "They hesitated on price last time: explain the ₹3,000 is a donation for 4 days with a teacher, then ask for the booking."
    if w and w.startswith("Timing"):
        return "Timing was the worry: remind them it's 2 hours, online, and the evening batch runs after office."
    if w and w.startswith("Unsure about online"):
        return "They were unsure about online: say it's live with a teacher, cameras on, from home."
    if w and w.startswith("Wants a later"):
        return "They wanted a later date: confirm the next batch dates and offer to hold a seat."
    if w and w.startswith("Needs to ask"):
        return "They wanted to check with family: ask if they've talked it over, and offer to send the details on WhatsApp."
    if p["kind"] == "purple":
        return "They said they'll do it: thank them, confirm their batch, and send the registration link while on the call."
    if p["kind"] == "dnp":
        return "Short and warm: say who you are and that they messaged about the Happiness Program; ask for 2 minutes."
    return "Ask how they're feeling about Dec 3-6 and whether morning or evening suits better."

def build_list(path=None, now=None):
    now = now or db.now_dt()
    end = now.replace(hour=23, minute=59).isoformat(timespec="seconds")
    with db.conn(path) as c:
        rows = [dict(r) for r in c.execute(
            "select id,name,phone,state,verdict,call_remarks,batch,inquiry_at,ad_message,attempts,next_action_at from leads"
            " where state in ('new','screened','needs_review','ready_to_call','follow_up','purple','yellow','blue')")]
    out = []
    for r in rows:
        due = not r["next_action_at"] or r["next_action_at"] <= end
        base = {"id": r["id"], "name": r["name"], "phone": r["phone"], "notes": _last(r["call_remarks"]),
                "ad_message": r["ad_message"], "batch": r["batch"], "inquiry_at": r["inquiry_at"]}
        if r["state"] in TO_CALL and (r["attempts"] == 0 or r["state"] == "ready_to_call"):
            out.append({**base, "kind": "new", "rank": 1, "colour": "new",
                        "why": f"New inquiry, {_ago(r['inquiry_at'], now)}. Never called; pickup is best in the first hour."})
        elif r["verdict"] == "purple" and due:
            out.append({**base, "kind": "purple", "rank": 2, "colour": "purple",
                        "why": "High Intent: said they'll do it. Follow-up is due, get the registration done."})
        elif r["verdict"] in ("yellow", "blue") and due:
            out.append({**base, "kind": r["verdict"], "rank": 3, "colour": r["verdict"],
                        "why": ("Mid Intent: said okay but unsure. " if r["verdict"] == "yellow" else "Next course high intent: wanted another date. ")
                        + "Follow-up is due."})
    groups = suggest.dnp_suggestions(path, now.date())
    drop = []
    for g in groups:
        for r in g["leads"]:
            base = {"id": r["id"], "name": r["name"], "phone": r["phone"], "notes": r["last_note"],
                    "ad_message": r["ad_message"], "batch": None, "inquiry_at": r["inquiry_at"], "colour": "dnp"}
            if g["key"] == "call_again":
                when = ("Morning" if "try the morning" in r["why"] else "Evening, 6 to 8pm" if "try the evening" in r["why"]
                        else "Any time today")
                out.append({**base, "kind": "dnp", "rank": 4, "why": "Didn't pick up: " + r["why"], "when": when})
            elif g["key"] == "unqualify":
                drop.append({**base, "why": r["why"]})
    out.sort(key=lambda p: (p["rank"], "" if p["rank"] != 1 else "~" + (p["inquiry_at"] or ""),
                            p["inquiry_at"] or ""))
    # newest inquiries first within "new"; others oldest first
    news = sorted([p for p in out if p["rank"] == 1], key=lambda p: p["inquiry_at"] or "", reverse=True)
    out = news + [p for p in out if p["rank"] != 1]
    for i, p in enumerate(out, 1):
        p["n"] = i
        p.setdefault("when", _when(p.get("batch"), p["kind"]))
    return out, drop

def run(path=None, say=lambda *a: None, worries=None, phase="list", plan=None):
    """phase 'list' builds the order; phase 'lines' adds what to say (needs the Insights worries)."""
    if phase == "list":
        say("Checking new inquiries, due follow-ups and DNPs")
        calls, drop = build_list(path)
        k = lambda kind: sum(1 for p in calls if p["kind"] == kind)
        say(f"{len(calls)} to call: {k('new')} new, {k('purple')} High Intent, {k('yellow')} Mid Intent, {k('blue')} next course, {k('dnp')} DNP")
        if drop:
            say(f"{len(drop)} to unqualify after 3 tries with no pickup")
        return {"calls": calls, "drop": drop}
    calls = plan["calls"]
    for p in calls:
        p["say"] = rule_line(p, worries or [])
    used = False
    top = calls[: int(config.get("PLANNER_LINES", "30"))]
    if llm.available() and top:
        say(f"Asking Claude to write what to say to the first {len(top)}")
        items = [{"id": p["id"], "type": p["kind"], "their_message": (p.get("ad_message") or "")[:120],
                  "last_note": (p.get("notes") or "")[:240]} for p in top]
        try:
            out = llm.ask_json(
                "You coach a volunteer who calls people who asked about the Art of Living Happiness Program on WhatsApp. "
                "Facts: " + PITCH + " Write in natural Hinglish (Hindi in Roman letters mixed with English), warm, short. "
                "Never promise health cures or results. Base each line on that person's own note.",
                "Common worries this week: " + ", ".join(worries or []) + "\n\nPeople:\n" + "\n".join(map(str, items)) +
                "\n\nReturn {\"lines\": {\"<id>\": \"one or two sentences: what to say first and the one worry to address\"}}",
                max_tokens=2500)
            lines = out.get("lines", out)
            for p in top:
                if str(p["id"]) in lines:
                    p["say"] = lines[str(p["id"])]
            used = True
        except Exception as e:
            say(f"Claude unavailable, using plain lines ({str(e)[:60]})")
    say("Wrote what to say for each person")
    return {"calls": calls, "drop": plan["drop"], "llm": used}
