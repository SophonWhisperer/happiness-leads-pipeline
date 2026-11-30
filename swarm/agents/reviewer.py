"""Reviewer agent: checks the plan before Aparna sees it. Plain rules, so every check is explainable."""
import re
from .. import db

CLAIMS = re.compile(r"\b(cure[sd]?|heal(s|ed)?|treat(s|ment)?|guarantee[sd]?|100%|anxiety[- ]free|depression|diabetes|BP\b)", re.I)

def run(plan, say=lambda *a: None):
    checks = []
    def check(ok, text):
        checks.append({"ok": ok, "text": text})
        say(("✓ " if ok else "⚠ ") + text)
    calls = plan["calls"]["calls"]
    seen, dups = set(), 0
    for p in list(calls):
        k = db.norm_phone(p["phone"])
        if k in seen:
            calls.remove(p)
            dups += 1
        seen.add(k)
    check(dups == 0, "No one is on the call list twice" if not dups else f"Removed {dups} duplicate numbers from the call list")
    dropped = {d["id"] for d in plan["calls"]["drop"]}
    clash = [p for p in calls if p["id"] in dropped]
    for p in clash:
        calls.remove(p)
    check(not clash, "No one to unqualify is also on the call list" if not clash else f"Took {len(clash)} people off the list who are due to be unqualified")
    for i, p in enumerate(calls, 1):
        p["n"] = i
    bad = [p for p in calls if CLAIMS.search(p.get("say") or "")]
    for p in bad:
        p["flag"] = "Health claim: reword before saying it"
    bad_ads = [r for r in plan["ads"]["recs"] if CLAIMS.search(r.get("title", "") + " " + r.get("why", ""))]
    for r in bad_ads:
        r["flag"] = "Meta may reject health claims in ads"
    check(not bad and not bad_ads, "No health claims in talk lines or ad changes" if not bad and not bad_ads
          else f"Flagged {len(bad) + len(bad_ads)} lines with health claims")
    h = db.now_dt().hour
    check(9 <= h < 21, "It's within calling hours (9am to 9pm)" if 9 <= h < 21 else "It's outside 9am to 9pm: start the list tomorrow morning")
    s = plan["ads"]["summary"]
    check(not s.get("sample"), "Ad numbers are your real Meta results" if not s.get("sample")
          else "Ad numbers use sample ads until Meta is connected")
    check(True, f"Plan ready: {len(plan['ads']['recs'])} ad changes, {len(calls)} calls, {len(plan['calls']['drop'])} to unqualify")
    return checks
