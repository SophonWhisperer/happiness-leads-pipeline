"""Ask-about-your-ads chat on the Swarm tab. Each question is answered by Claude with a fresh snapshot of
the numbers (Meta results and breakdowns, lead grades, the latest Diagnose plan) pasted into the prompt.
Claude can't change anything: it only reads that snapshot and answers."""
import json
from . import config, db, llm, ads_analysis, meta_ads, diagnose

SYSTEM = ("You are the analyst for an Art of Living Happiness Program campaign in India run by Aparna. Meta ads send people to "
          "WhatsApp; she calls them and colours them purple (will register), yellow (maybe), blue (another date), green (registered) "
          "or unqualified. Program: Dec 3-6, online, Rs 3000 donation. Answer her question using ONLY the data snapshot given; "
          "quote the numbers you rely on; if the data can't answer it, say what's missing. Be concise: short paragraphs or a few "
          "bullets, plain words, rupees as ₹. End with the one next action you'd take, if there is one. You can't change her ads; "
          "say where in Ads Manager she'd do it. No health claims in any ad copy you suggest.")

def snapshot(path=None):
    if config.get("META_TOKEN"):
        meta_ads.ensure_fresh(path)
    a = ads_analysis.analyse(path)
    keep = lambda d, ks: {k: d.get(k) for k in ks}
    snap = {
        "today": a["today"],
        "summary": a["summary"],
        "ads": [keep(x, ("name", "status", "spend", "conversations", "cost_per_conv", "ctr", "frequency", "leads", "purple",
                         "unqualified", "dnp", "cost_per_purple", "quality")) for x in a["ads"]],
        "daily": a["days"][-14:],
        "audience_age_gender": a.get("audience", [])[:16],
        "breakdowns": {k: v[:12] for k, v in (a.get("breakdowns") or {}).items()},
        "ad_health": a.get("health", []),
        "ad_sets": [keep(s, ("name", "status", "daily_budget", "optimization_goal", "bid_strategy", "learning")) for s in a.get("adsets", [])],
        "budget_changes": a.get("budget_changes", []),
        "recommendations": [keep(r, ("kind", "title", "why")) for r in a["recommendations"]],
    }
    run = diagnose.CURRENT.get("run")
    if run and run.plan:
        p = run.plan
        snap["latest_diagnose"] = {"made": p.get("made"), "insights": p["insights"]["brief"],
                                   "calls_today": [keep(c, ("n", "kind", "why", "when")) for c in p["calls"]["calls"][:15]],
                                   "to_unqualify": len(p["calls"]["drop"])}
    return snap

def ask(question, history=(), path=None):
    if not llm.available():
        return {"answer": "I can't reach Claude from this Mac. Make sure Claude Code is installed and signed in, then try again."}
    snap = snapshot(path)
    convo = "".join(f"\n{m['role'].title()}: {m['text']}" for m in list(history)[-6:])
    prompt = (f"Data snapshot (JSON):\n{json.dumps(snap, ensure_ascii=False, default=str)}\n\nConversation so far:{convo or ' (none)'}"
              f"\n\nAparna asks: {question}")
    try:
        return {"answer": llm.ask_text(SYSTEM, prompt).strip()}
    except Exception as e:
        return {"answer": f"Couldn't get an answer just now ({str(e)[:120]}). Try again in a moment."}
