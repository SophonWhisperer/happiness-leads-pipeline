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
from . import db, llm
from .agents import insights
from .agents.reviewer import CLAIMS

ROOT = Path(__file__).resolve().parent.parent
DRAFTS = ROOT / "data" / "creative_drafts.json"
JOBS = {}
PACE = 0.7  # seconds between visible steps, so the panel reads like an agent at work
CHECK_DAYS = 3

def _norm(t):
    return " ".join((t or "").lower().split())

# ---------- quick actions on recommendations ----------
def actions_for(recs, ads):
    names = [a["name"] for a in ads if a.get("name")]
    for r in recs:
        t = r.get("title", "")
        named = [n for n in names if f"“{n}”" in t or f'"{n}"' in t]
        acts = []
        if r["kind"] == "creative":
            if re.search(r"cheapest|brings the most|Move budget", t) and named:
                acts.append({"do": "variations", "label": "Make 3 variations of it", "agent": "CR", "ad": named[-1]})
            elif named or "new creative" in t.lower():
                acts.append({"do": "creative", "label": "Generate a new creative", "agent": "CR", "ad": named[0] if named else None})
        if r["kind"] == "ops":
            acts.append({"do": "calls", "label": "Open today's call list", "agent": "CP"})
        if r.get("steps"):
            acts.append({"do": "steps", "label": "Show me the steps", "agent": "AA"})
        r["actions"] = acts
    return recs

# ---------- drafts store ----------
def _load():
    try:
        return json.loads(DRAFTS.read_text())
    except Exception:
        return []

def _save(items):
    DRAFTS.parent.mkdir(parents=True, exist_ok=True)
    DRAFTS.write_text(json.dumps(items, ensure_ascii=False, indent=1))

# ---------- the Creative agent ----------
FALLBACK = {
    "Unsure about online format": ("Live, from home", "4 evenings. Live with a teacher.", "Cameras on, from your own home, Dec 3-6.", "live from home"),
    "Price / donation": ("Clear on price", "₹3,000 donation. 4 days.", "Dec 3-6, online, morning or evening batch.", "Dec 3-6 batch"),
    "Timing / schedule": ("Fits after work", "2 hours. After office.", "Evening batch, Dec 3-6, live online.", "evening batch"),
    "Wants a later date": ("Seat for later", "Can't make Dec 3-6?", "Tell us and we'll hold a seat in the next batch.", "next batch dates"),
    "Needs to ask family": ("Bring someone along", "Do it together.", "Join with family, Dec 3-6, live online.", "family"),
}

def _concepts(target, best, worries, mode, say):
    """Three ad concepts. Claude writes them when it's reachable; plain templates otherwise."""
    if llm.available():
        say("Asking Claude to write 3 concepts")
        try:
            out = llm.ask_json(
                "You write Meta ad concepts for an Art of Living Happiness Program in India: online, live with a teacher, "
                "Dec 3-6, morning or evening batch, Rs 3000 donation. Ads open a WhatsApp chat. Never make health claims "
                "(no cure, heal, treat, anxiety, depression, guarantees). Never invent numbers or testimonials. Plain, warm words.",
                f"Mode: {'3 variations of the best ad' if mode == 'variations' else 'replace a tiring ad'}.\n"
                f"Ad to {'vary' if mode == 'variations' else 'replace'}: {json.dumps(target, ensure_ascii=False)}\n"
                f"Best ad by purple leads: {json.dumps(best, ensure_ascii=False)}\n"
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
    cs = []
    for w in worries + list(FALLBACK):
        if w in FALLBACK and len(cs) < (2 if mode != "variations" else 3) and FALLBACK[w][0] not in [c["name"] for c in cs]:
            n, h, s, o = FALLBACK[w]
            cs.append({"name": n, "answers": f"Answers: {w.lower()}", "headline": h, "sub": s, "opening": o,
                       "primary_text": f"{h} {s} Message us on WhatsApp to pick your batch."})
    if mode != "variations" and best:
        cs.append({"name": f"{best['name']}, new look", "answers": "A variation of your best ad", "headline": best.get("title") or "4 days that change your week",
                   "sub": "Live online with a teacher, Dec 3-6.", "opening": "new look",
                   "primary_text": (best.get("body") or "")[:200] or "Live online with a teacher, Dec 3-6. ₹3,000 donation."})
    return cs[:3], False

def _image_for(name):
    from .meta_ads import LOCAL_CREATIVES
    f = LOCAL_CREATIVES.get(_norm(name))
    return f"/creatives/{f}" if f and (ROOT / "data" / "creatives" / f).exists() else None

def _run(job, path):
    say = lambda text, ok=None: (job["log"].append({"t": round(time.time() - job["t0"], 1), "text": text, "ok": ok}), time.sleep(PACE))
    try:
        from . import ads_analysis
        say("Reading which ads bring purple leads (from the ad card on each WhatsApp chat)")
        a = ads_analysis.analyse(path)
        ads = a["ads"]
        target = next((x for x in ads if x["name"] == job["ad"]), None)
        ranked = sorted([x for x in ads if x.get("exact_purple")], key=lambda x: x["cost_per_purple"] or 1e9)
        best = ranked[0] if ranked else (ads[0] if ads else None)
        if best:
            say(f"Best ad: “{best['name']}”, {best.get('exact_purple', best['purple'])} purple at ₹{best['cost_per_purple'] or '–'} each")
        say("Reading what leads worry about on calls")
        c = insights.counts(path)
        worries = [k for k, _ in c["worries"][:3]] or ["Unsure about online format", "Price / donation"]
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
        price = any("3,000" in (d.get("headline", "") + d.get("sub", "") + d.get("primary_text", "")) or "3000" in d.get("primary_text", "") for d in drafts)
        say("Reviewer: the ₹3,000 donation is " + ("stated" if price else "not stated in any draft; add it to the primary text"), ok=price)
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
    """Each approved draft: is it live, its leads and purples (matched by its opening message), vs the ad it replaces."""
    items = _load()
    if not items:
        return []
    with db.conn(path) as c:
        leads = [dict(r) for r in c.execute("select state, verdict, inquiry_at, ad_message, ad_id from leads")]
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
                row["status"] = f"Live: {len(mine)} lead{'s' if len(mine) != 1 else ''}, {purple} purple so far. Verdict on {due:%b %-d}."
            elif cpp and row["old_cost_per_purple"]:
                better = cpp < row["old_cost_per_purple"]
                row["status"] = (f"₹{cpp} per purple vs ₹{row['old_cost_per_purple']} for “{d['replaces']}”: "
                                 + ("it's winning. Move the old ad's budget here." if better else "the old ad still does better. Try the next draft."))
                row["winner"] = better
            else:
                row["status"] = f"{len(mine)} leads, {purple} purple in {CHECK_DAYS}+ days" + ("" if purple else ": not working yet, try another draft.")
        out.append(row)
    return out
