"""The flywheel: insight -> quick action -> an agent drafts the fix -> Aparna approves and launches it in
Ads Manager -> new leads come in, are called and coloured -> the result is measured against the old ad.

Everything here drafts or reads. Nothing changes a campaign.
  actions_for(recs)   adds a quick action to each recommendation
  start(do, ad)       runs the Creative agent in the background (a "job" the page polls)
  approve(job, i)     keeps a draft; its opening message ties future chats back to it
  tracking()          how each approved draft is doing against the ad it replaces
"""
import json, re, threading, time, uuid, datetime as dt
from pathlib import Path
from . import db, llm, programs
from .agents import insights
from .agents.reviewer import CLAIMS

ROOT = Path(__file__).resolve().parent.parent
def drafts_file():
    """Approved creative drafts, kept per program (the first program keeps the original file name)."""
    p = programs.active()
    return ROOT / "data" / ("creative_drafts.json" if p["db"] == "leads.db" else f"creative_drafts-{p['id']}.json")
JOBS = {}
PACE = 0.7  # seconds between visible steps, so the panel reads like an agent at work
CHECK_DAYS = 3

def _norm(t):
    return " ".join((t or "").lower().split())

# ---------- quick actions on recommendations ----------
AM = "Ads Manager"

def actions_for(recs, ads):
    """One quick action per suggestion, the one it actually calls for. A new creative only where the ad itself is the
    problem (tiring, low quality ranking, people drop off the video, or too few ads running)."""
    names = [a["name"] for a in ads if a.get("name")]
    q = lambda n: f"“{n}”"
    for r in recs:
        t = r.get("title", "")
        named = [n for n in names if q(n) in t or f'"{n}"' in t]
        acts = []
        def steps(label, how):
            acts.append({"do": "steps", "label": label, "agent": "AA", "steps": how})
        def creative(label, ad, do="creative"):
            acts.append({"do": do, "label": label, "agent": "CR", "ad": ad})
        if t.startswith("Move budget") and len(named) >= 2:
            a, b = sorted(named, key=t.index)[:2]
            steps("Move the budget", f"{AM} → Ads → tick {q(a)} → turn it off (or lower its ad set budget) → "
                  f"open {q(b)}'s ad set → raise its daily budget by the same amount → Publish. Change budgets by 20% or less at a time.")
        elif t.startswith("Pause or replace") and named:
            steps(f"Pause {q(named[0])}", f"{AM} → Ads → find {q(named[0])} → switch the toggle off. Its spend moves to your other ads in the same ad set.")
            creative("Draft a replacement", named[0])
        elif "brings High Intent leads cheapest" in t and named:
            steps("Give it more budget", f"{AM} → Ad sets → the ad set with {q(named[0])} → raise its daily budget by up to 20%. "
                  f"If it shares an ad set with weaker ads, duplicate {q(named[0])} into its own ad set.")
            creative("Make 3 variations of it", named[0], "variations")
        elif t.startswith("Give") and "own budget" in t and named:
            steps("Give it its own ad set", f"{AM} → Ads → tick {q(named[0])} → Duplicate → New ad set → set ₹100-150/day → Publish.")
        elif r.get("problems"):  # one suggestion per ad (ads_analysis.one_per_ad): the fix follows the problem
            ad, p = r["ad"], r["problems"]
            if r.get("spend_share", 1) < 0.1:
                steps(f"Pause {q(ad)}", f"{AM} → Ads → find {q(ad)} → switch the toggle off. It gets under 10% of your spend, "
                      "so fixing it isn't worth it; the budget moves to your stronger ads.")
            elif "lead" in p:
                steps("Edit the ad text", f"{AM} → Ads → open {q(ad)} → Edit → Primary text → add: “{ad_line()}” → Publish. "
                      "The chats are cheap but the wrong people: saying the donation up front filters them before they message.")
            elif "quality" in p or "tiring" in p:
                creative("Generate a new creative", ad)
            else:
                steps("Re-cut the first 3 seconds", f"{AM} → Ads → Duplicate {q(ad)} → replace the video with a cut that opens on its strongest moment, "
                      "with a caption on screen → Publish, then pause the old one after 2 days if the new one holds viewers longer.")
        elif re.search(r"tiring|ranks below average|Test 1-2 new creatives|Click rate down", t):
            creative("Generate a new creative", named[0] if named else None)
        elif "drop off" in t:
            steps("Re-cut the first 3 seconds", f"{AM} → Ads → Duplicate the ad → replace the video with a cut that opens on its strongest moment.")
        elif "unqualified" in t or "donation" in t:
            who = ", ".join(q(n) for n in named) or "each ad"
            steps("Edit the ad text", f"{AM} → Ads → open {who} → Edit → Primary text → add: “{ad_line()}” → Publish. "
                  "Editing text can briefly restart learning; do it once, for all ads together.")
        elif r["kind"] == "ops":
            acts.append({"do": "calls", "label": "Open today's call list", "agent": "CP"})
        elif "Learning limited" in t:
            steps("Fix learning limited", f"{AM} → Ad sets → merge small ad sets into one, or widen the audience, so it gets about 50 results a week.")
        elif "costs" in t and "more" in t and "Reaching" in t:
            steps("Widen the audience", f"{AM} → Ad sets → Edit → Audience → turn on Advantage+ audience (or drop narrow interests) → Publish. "
                  "Rising cost to reach people usually means the same small group is seeing your ads again and again.")
        elif "cheapest audience" in t:
            steps("Target more of it", f"{AM} → Ad sets → Duplicate your best ad set → Audience → set the age and gender named here → ₹100/day → Publish. "
                  "Keep the original running so you can compare cost per High Intent lead after 3 days.")
        elif r.get("steps"):
            label = ("Exclude it" if re.search(r"cut back|Cut ", t) else "Target more of it" if "cheapest" in t else "Show me the steps")
            steps(label, r["steps"])
        r["actions"] = acts
    return recs

# ---------- drafts store ----------
def _load():
    try:
        return json.loads(drafts_file().read_text())
    except Exception:
        return []

def _save(items):
    f = drafts_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(items, ensure_ascii=False, indent=1))

# ---------- the Creative agent ----------
def ad_line():
    """The line to add to an ad so people know what they're signing up for, from the program's own details."""
    f = programs.facts()
    return " ".join(x for x in [f"{f['where'][0].upper() + f['where'][1:]}" + (f", {f['dates']}." if f["dates"] else "."),
                                f"{f['donation_text']}." if f["donation_text"] else ""] if x)

def fallback():
    """Plain concept templates when Claude isn't reachable, built from the program's details."""
    f = programs.facts()
    d = f["dates"] or "the next batch"
    span = f"{f['days']} days" if f["days"] else "A few days"
    fmt = ("Live, from home", f"{span}. Live with a teacher.", f"Cameras on, from your own home, {d}.", "live from home") \
        if f["format"] == "online" else ("Come in person", f"{span}. With a teacher, in a small group.",
                                         f"{d}" + (f" at {f['venue']}" if f["venue"] else "") + ".", "in person")
    first = (f["batch_names"] or ["Evening"])[-1]
    return {
        "Unsure about the format": fmt,
        "Price / donation": ("Clear on price", f"{f['donation_text'] or 'Small donation'}. {span}.", f"{d}, {f['where']}, {f['batch_text'] or 'pick your batch'}.", f"{d} batch"),
        "Timing / schedule": ("Fits after work", "2 hours a day.", f"{first} batch, {d}, {f['where']}.", f"{first.lower()} batch"),
        "Wants a later date": ("Seat for later", f"Can't make {d}?", "Tell us and we'll hold a seat in the next batch.", "next batch dates"),
        "Needs to ask family": ("Bring someone along", "Do it together.", f"Join with family, {d}, {f['where']}.", "family"),
    }

def _concepts(target, best, worries, mode, say):
    """Three ad concepts. Claude writes them when it's reachable; plain templates otherwise."""
    if llm.available():
        say("Asking Claude to write 3 concepts")
        try:
            out = llm.ask_json(
                "You write Meta ad concepts for this Art of Living program in India: " + programs.facts()["summary"] +
                " Ads open a WhatsApp chat. Never make health claims "
                "(no cure, heal, treat, anxiety, depression, guarantees). Never invent numbers or testimonials. Plain, warm words.",
                f"Mode: {'3 variations of the best ad' if mode == 'variations' else 'replace a tiring ad'}.\n"
                f"Ad to {'vary' if mode == 'variations' else 'replace'}: {json.dumps(target, ensure_ascii=False)}\n"
                f"Best ad by High Intent leads: {json.dumps(best, ensure_ascii=False)}\n"
                f"Top worries leads raise on calls: {worries}\n"
                "Return {\"concepts\": [3 x {\"name\": 2-4 words, \"answers\": which worry or idea it answers (short), "
                "\"headline\": <=7 words for the image, \"sub\": <=12 words, \"primary_text\": <=40 words, "
                "\"opening\": a 2-4 word phrase for the WhatsApp opening message 'Hi, I saw the <opening> ad', unique per concept}]}",
                max_tokens=900)
            cs = [c for c in (out.get("concepts") or []) if c.get("headline") and c.get("opening")][:3]
            if len(cs) == 3:
                return cs, True
        except Exception as e:
            say(f"Claude unavailable, using plain templates ({str(e)[:60]})")
    cs, FALLBACK = [], fallback()
    for w in worries + list(FALLBACK):
        if w in FALLBACK and len(cs) < (2 if mode != "variations" else 3) and FALLBACK[w][0] not in [c["name"] for c in cs]:
            n, h, s, o = FALLBACK[w]
            cs.append({"name": n, "answers": f"Answers: {w.lower()}", "headline": h, "sub": s, "opening": o,
                       "primary_text": f"{h} {s} Message us on WhatsApp to pick your batch."})
    if mode != "variations" and best:
        cs.append({"name": f"{best['name']}, new look", "answers": "A variation of your best ad", "headline": best.get("title") or "4 days that change your week",
                   "sub": ad_line(), "opening": "new look",
                   "primary_text": (best.get("body") or "")[:200] or ad_line()})
    return cs[:3], False

def _image_for(name):
    from .meta_ads import local_image
    return local_image(name)

def _run(job, path):
    programs.bind(path)  # this thread works on the program the job was started from
    say = lambda text, ok=None: (job["log"].append({"t": round(time.time() - job["t0"], 1), "text": text, "ok": ok}), time.sleep(PACE))
    try:
        from . import ads_analysis
        say("Reading which ads bring High Intent leads (from the ad card on each WhatsApp chat)")
        a = ads_analysis.analyse(path)
        ads = a["ads"]
        target = next((x for x in ads if x["name"] == job["ad"]), None)
        ranked = sorted([x for x in ads if x.get("exact_purple")], key=lambda x: x["cost_per_purple"] or 1e9)
        best = ranked[0] if ranked else (ads[0] if ads else None)
        if best:
            say(f"Best ad: “{best['name']}”, {best.get('exact_purple', best['purple'])} High Intent at ₹{best['cost_per_purple'] or '–'} each")
        say("Reading what leads worry about on calls")
        c = insights.counts(path)
        worries = [k for k, _ in c["worries"][:3]] or ["Unsure about the format", "Price / donation"]
        say("Top worries: " + ", ".join(w.lower() for w in worries))
        keep = lambda x: {k: x.get(k) for k in ("name", "title", "body", "cost_per_purple", "exact_purple", "exact")} if x else None
        cs, used = _concepts(keep(target), keep(best), worries, job["do"], lambda t: say(t))
        say(f"Wrote 3 concepts{' with Claude' if used else ''}: " + ", ".join(x["name"] for x in cs))
        say("Making the images and a WhatsApp opening message for each")
        used_phrases = {_norm(d.get("opening")) for d in _load()}
        img = _image_for(job["ad"] or "") or (_image_for(best["name"]) if best else None)
        drafts = []
        for i, x in enumerate(cs):
            op = x["opening"].strip().strip('"')
            base, n = op, 2
            while _norm(op) in used_phrases:
                op, n = f"{base} {n}", n + 1
            used_phrases.add(_norm(op))
            drafts.append({**x, "opening": op, "image": img, "message": f"Hi, I saw the {op} ad"})
        # Reviewer
        bad = [d["name"] for d in drafts if CLAIMS.search(" ".join(str(d.get(k, "")) for k in ("headline", "sub", "primary_text")))]
        for d in drafts:
            if d["name"] in bad:
                d["flag"] = "Possible health claim: reword before using"
        say("Reviewer: " + ("no health claims" if not bad else f"health claim in {', '.join(bad)}, flagged"), ok=not bad)
        don = programs.facts().get("donation")
        if don:
            price = any(f"{don:,}" in t or str(don) in t for t in (d.get("headline", "") + d.get("sub", "") + d.get("primary_text", "") for d in drafts))
            say(f"Reviewer: the ₹{don:,} donation is " + ("stated" if price else "not stated in any draft; add it to the primary text"), ok=price)
        job["drafts"] = drafts
        job["status"] = "done"
        job["log"].append({"t": round(time.time() - job["t0"], 1), "text": "Drafts ready for you to approve", "ok": True})
    except Exception as e:
        job["status"] = "error"
        job["log"].append({"t": round(time.time() - job["t0"], 1), "text": f"Stopped: {str(e)[:200]}", "ok": False})

def start(do, ad=None, path=None):
    jid = uuid.uuid4().hex[:10]
    JOBS[jid] = {"id": jid, "do": do, "ad": ad, "status": "running", "log": [], "drafts": [], "t0": time.time(),
                 "agent": "Creative agent", "fixing": ad}
    threading.Thread(target=_run, args=(JOBS[jid], path), daemon=True).start()
    return {"job": jid}

def job(jid):
    j = JOBS.get(jid)
    return {k: v for k, v in j.items() if k != "t0"} if j else {"error": "not found"}

def approve(jid, i):
    j = JOBS.get(jid)
    if not j or not (0 <= i < len(j["drafts"])):
        return {"error": "Draft not found. Run the agent again."}
    d = j["drafts"][i]
    items = _load()
    items.append({**d, "id": uuid.uuid4().hex[:8], "replaces": j["ad"], "mode": j["do"],
                  "approved_at": dt.datetime.now().isoformat(timespec="minutes")})
    _save(items)
    d["approved"] = True
    return {"ok": True, "message": d["message"]}

# ---------- closing the loop ----------
def phrase_map(ads):
    """{opening phrase: Meta ad id} for approved drafts already live in Meta (found by their headline or opening)."""
    out = {}
    for d in _load():
        for a in ads:
            text = _norm(" ".join(str(a.get(k) or "") for k in ("name", "title", "body")))
            if _norm(d.get("headline"))[:30] and _norm(d.get("headline"))[:30] in text or _norm(d.get("opening")) in text:
                out[_norm(d["opening"])] = a["ad_id"]
    return out

def tracking(ads, path=None):
    """Each approved draft: is it live, its leads and High Intent leads (matched by its opening message), vs the ad it replaces."""
    items = _load()
    if not items:
        return []
    with db.conn(path) as c:
        leads = [dict(r) for r in c.execute("select state, verdict, inquiry_at, ad_message, ad_id from leads where state<>'not_lead'")]
    by_id = {a["ad_id"]: a for a in ads}
    by_name = {a["name"]: a for a in ads}
    pm = phrase_map(ads)
    out = []
    today = dt.date.today()
    for d in items:
        ph = _norm(d.get("opening"))
        mine = [l for l in leads if (l["inquiry_at"] or "") >= d["approved_at"][:10] and
                (ph and ph in _norm(l["ad_message"]) or (pm.get(ph) and l["ad_id"] == pm.get(ph)))]
        purple = sum(1 for l in mine if l["verdict"] == "purple" or l["state"] == "registered")
        reached = sum(1 for l in mine if l["verdict"] in ("purple", "yellow", "blue", "low", "spam") or l["state"] == "registered")
        live = by_id.get(pm.get(ph))
        first = min((l["inquiry_at"] for l in mine), default=None)
        old = by_name.get(d.get("replaces") or "")
        cpp = round(live["spend"] / purple) if live and purple else None
        row = {"name": d["name"], "headline": d["headline"], "message": d.get("message"), "replaces": d.get("replaces"),
               "approved_at": d["approved_at"], "leads": len(mine), "purple": purple, "reached": reached,
               "live_ad": live["name"] if live else None, "cost_per_purple": cpp,
               "old_cost_per_purple": old["cost_per_purple"] if old else None}
        if not mine and not live:
            row["status"] = "Approved. Waiting for it to go live in Ads Manager."
        else:
            start_day = dt.date.fromisoformat(first[:10]) if first else today
            due = start_day + dt.timedelta(days=CHECK_DAYS)
            if today < due:
                row["status"] = f"Live: {len(mine)} lead{'s' if len(mine) != 1 else ''}, {purple} High Intent so far. Verdict on {due:%b %-d}."
            elif cpp and row["old_cost_per_purple"]:
                better = cpp < row["old_cost_per_purple"]
                row["status"] = (f"₹{cpp} per High Intent vs ₹{row['old_cost_per_purple']} for “{d['replaces']}”: "
                                 + ("it's winning. Move the old ad's budget here." if better else "the old ad still does better. Try the next draft."))
                row["winner"] = better
            else:
                row["status"] = f"{len(mine)} leads, {purple} High Intent in {CHECK_DAYS}+ days" + ("" if purple else ": not working yet, try another draft.")
        out.append(row)
    return out
