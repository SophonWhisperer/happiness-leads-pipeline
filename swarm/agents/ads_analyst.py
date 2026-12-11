"""Ads Analyst agent: diagnoses each ad by cost per High Intent lead (not just cost per message) and turns the
numbers into a few ranked changes with the steps to make them in Ads Manager. Read-only: it never
changes a campaign. Numbers come from swarm/ads_analysis.py; Claude (if connected) ranks and explains."""
from .. import config, llm, ads_analysis, meta_ads, programs

STEPS = {"budget": "Ads Manager → Campaigns → tick the campaign → Edit → Budget.",
         "creative": "Ads Manager → Ads → tick the ad → toggle it off, or Duplicate it and swap the image or text.",
         "audience": "Ads Manager → Ad sets → tick the ad set → Edit → Audience → Age / Gender.",
         "ops": "No Ads Manager change: this one is about calling."}

def run(path=None, say=lambda *a: None, brief=None, phase="numbers", data=None):
    if phase == "numbers":
        if config.get("META_TOKEN"):
            say("Pulling the latest results from your Meta ad account")
            err = meta_ads.ensure_fresh(path, max_minutes=0)
            if err:
                say(f"Meta pull failed: {err[:90]}")
            else:
                say(f"Meta up to date: {meta_ads.last_sync(path)[0][11:16]}")
        else:
            ads_analysis.ensure_sample(path)
            say("Meta isn't connected: using the labelled sample ads")
        a = ads_analysis.analyse(path)
        s = a["summary"]
        say(f"₹{s['spend']:,} spent, {s['leads']} leads, ₹{s['cost_per_purple'] or '–'} per High Intent lead")
        bd = a.get("breakdowns") or {}
        if bd:
            say("Also read: " + ", ".join(f"{len(v)} {k} segments" for k, v in bd.items()))
        ch = a.get("budget_changes") or []
        if ch and ch[-1].get("old"):
            say(f"Budget changed ₹{round(ch[-1]['old'])} → ₹{round(ch[-1]['new'])} on {ch[-1]['day'][5:]}")
        for r in (a.get("audience") or [])[:1]:
            say(f"Audience: {r.get('gender', '')} {r.get('age', '')} costs ₹{r.get('cost_per_conv') or '–'} per chat")
        for ad in a["ads"][:3]:
            say(f"{ad['name']}: ₹{ad['cost_per_purple'] or '–'} per High Intent lead"
                + (f", click rate {ad['ctr']}%" if ad.get("ctr") else "")
                + (f", ₹{ad['cost_per_conv']} per chat" if ad.get("cost_per_conv") else "")
                + (f", frequency {ad['frequency']}" if ad.get("frequency") else ""))
        return a
    a = data
    recs = [{**r, "steps": r.get("steps") or STEPS.get(r["kind"], "")} for r in a["recommendations"]]
    used = False
    if llm.available():
        say("Asking Claude to rank the changes, using the Lead Insights brief")
        table = [{k: ad[k] for k in ("name", "spend", "ctr", "frequency", "leads", "purple", "unqualified", "cost_per_purple", "quality")}
                 for ad in a["ads"]]
        try:
            out = llm.ask_json(
                "You are a Meta ads analyst for an Art of Living campaign in India. The program: " + programs.facts(path)["summary"] + " Ads send people to "
                "WhatsApp; a volunteer calls them and grades them High Intent (will register; purple in the data), Mid Intent (maybe; yellow in the data) or unqualified. Say High Intent / Mid Intent, never the colour names. "
                "The goal is more registrations per rupee, so judge ads by cost per High Intent lead, not cost per message. "
                "Only recommend; never claim to have changed anything. Use only the numbers given. "
                "Meta rules: no health claims (no 'cure', 'treat', 'anxiety-free').",
                f"Summary: {a['summary']}\nAds: {table}\nAudience by age and gender: {(a.get('audience') or [])[:12]}\nOther breakdowns: { {k: v[:8] for k, v in (a.get('breakdowns') or {}).items()} }\nAd health: {a.get('health') or []}\nAd sets: {[{k: x.get(k) for k in ('name', 'daily_budget', 'optimization_goal', 'learning')} for x in a.get('adsets') or []]}\nBudget changes: {a.get('budget_changes') or []}\nRule-based suggestions: {[{k: r[k] for k in ('kind', 'title', 'why')} for r in recs]}\n"
                f"Lead Insights brief: {brief}\n\nReturn {{\"recs\": [3 to 5 items, most valuable first: "
                f"{{\"kind\": \"budget|creative|targeting|ops\", \"title\": \"short action\", \"why\": \"the numbers behind it\", "
                f"\"steps\": \"exact clicks in Ads Manager, or what to do\"}}]}}", max_tokens=1500)
            got = [r for r in out.get("recs", []) if r.get("title")]
            if got:
                recs = [{**r, "priority": i + 1} for i, r in enumerate(got)]
                used = True
        except Exception as e:
            say(f"Claude unavailable, using the plain rules ({str(e)[:60]})")
    for b in (brief or {}).get("for_ads", [])[:1]:
        if not used and b:
            recs.append({"kind": "creative", "title": b, "why": "From the Lead Insights brief on your call notes.",
                         "priority": 3, "steps": STEPS["creative"]})
    recs = recs[:5]
    say(f"{len(recs)} ad changes ready")
    return {"summary": a["summary"], "ads": a["ads"], "recs": recs, "sample": a["summary"]["sample"], "llm": used}
