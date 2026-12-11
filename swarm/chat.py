"""Ask-about-your-ads chat on the Swarm tab. Each question is answered by Claude with a fresh snapshot of
the numbers (Meta results and breakdowns, lead grades, the latest Diagnose plan) pasted into the prompt.
Claude can't change anything: it only reads that snapshot and answers."""
import json, re
from . import config, db, llm, ads_analysis, meta_ads, diagnose, programs

SYSTEM = ("You are the analyst for an Art of Living campaign in India. The program is described under 'program' in the "
          "snapshot; talk only about that program. Meta ads send people to WhatsApp; the team calls them and grades them High Intent (will register; stored as purple), Mid Intent (maybe; stored as yellow), "
          "Next course high intent (wants a later date; stored as blue), Registered (green) "
          "or unqualified. Always call the grades High Intent, Mid Intent and Next course high intent in answers, never purple/yellow/blue. "
          "Answer the question using ONLY the data snapshot given; "
          "quote the numbers you rely on; if the data can't answer it, say what's missing. Be concise: short paragraphs or a few "
          "bullets, plain words, rupees as ₹. End with the one next action you'd take, if there is one. You can't change the ads; "
          "say where in Ads Manager to do it. No health claims in any ad copy you suggest. "
          "Per-ad 'exact', 'exact_purple' and 'exact_reached' count leads matched to their ad from the ad card on their WhatsApp chat: "
          "trust those over 'leads'/'purple', which also include day-split estimates for unmatched leads.")

def snapshot(path=None):
    if config.get("META_TOKEN"):
        meta_ads.ensure_fresh(path)
    a = ads_analysis.analyse(path)
    keep = lambda d, ks: {k: d.get(k) for k in ks}
    p = programs.for_path(path) or {}
    snap = {
        "program": programs.facts(path),  # each program has its own leads, ad campaigns and details
        "today": a["today"],
        "summary": a["summary"],
        "ads": [keep(x, ("name", "status", "spend", "conversations", "cost_per_conv", "ctr", "frequency", "leads", "purple",
                         "unqualified", "dnp", "cost_per_purple", "quality", "exact", "exact_purple", "exact_reached")) for x in a["ads"]],
        "daily": a["days"][-14:],
        "audience_age_gender": a.get("audience", [])[:16],
        "breakdowns": {k: v[:12] for k, v in (a.get("breakdowns") or {}).items()},
        "ad_health": a.get("health", []),
        "ad_sets": [keep(s, ("name", "status", "daily_budget", "optimization_goal", "bid_strategy", "learning")) for s in a.get("adsets", [])],
        "budget_changes": a.get("budget_changes", []),
        "recommendations": [keep(r, ("kind", "title", "why")) for r in a["recommendations"]],
        "approved_creative_drafts": a.get("launched", []),
    }
    run = diagnose.CURRENT.get("run")
    if run and run.plan:
        p = run.plan
        snap["latest_diagnose"] = {"made": p.get("made"), "insights": p["insights"]["brief"],
                                   "calls_today": [keep(c, ("n", "kind", "why", "when")) for c in p["calls"]["calls"][:15]],
                                   "to_unqualify": len(p["calls"]["drop"])}
    return snap

def ask(question, history=(), path=None, who=None):
    if not llm.available():
        return {"answer": "I can't find Claude Code on this Mac. In Terminal, run: which claude\n"
                          "• If it prints a path, add CLAUDE_BIN=<that path> to settings.env and restart ./run.sh.\n"
                          "• If it prints nothing, install it with: curl -fsSL https://claude.ai/install.sh | bash\n"
                          "  then run claude once to sign in with your Max plan, and restart ./run.sh."}
    snap = snapshot(path)
    convo = "".join(f"\n{m['role'].title()}: {m['text']}" for m in list(history)[-6:])
    prompt = (f"Data snapshot (JSON):\n{json.dumps(snap, ensure_ascii=False, default=str)}\n\nConversation so far:{convo or ' (none)'}"
              f"\n\n{who or 'The user'} asks: {question}")
    try:
        return {"answer": llm.ask_text(SYSTEM, prompt).strip()}
    except Exception as e:
        msg = str(e)
        if re.search(r"log ?in|sign ?in|auth|credential|/login", msg, re.I):
            return {"answer": "Claude Code is installed but not signed in. In Terminal run: claude  then type /login and pick your Max plan. Then ask again."}
        return {"answer": f"Couldn't get an answer just now ({msg[:300]}). Try again in a moment."}
