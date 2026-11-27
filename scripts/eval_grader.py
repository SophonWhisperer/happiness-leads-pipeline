"""Score the Grader against Aparna's own grades on past leads.

Input to the grader is her call remark (the closest thing to a transcript we have for past calls);
the answer key is the cell colour. Writes data/grader_eval.json for the dashboard.
Usage: BRAIN=rules python scripts/eval_grader.py   (offline baseline)
       BRAIN=llm   python scripts/eval_grader.py   (Claude; needs ANTHROPIC_API_KEY)
"""
import sys, json
from collections import Counter
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from swarm import config
from swarm.agents import grader

# Predicted grades collapse onto the gold buckets the sheet actually uses.
TO_GOLD = {"purple": "purple", "blue": "purple", "yellow": "yellow", "low": "unqualified",
           "spam": "unqualified", "repeater": "unqualified", "dnp": "dnp"}
ORDER = ["purple", "yellow", "unqualified", "dnp"]

def main():
    src = Path("data/past_leads.json")
    leads = json.loads((src if src.exists() else Path("data/sample_leads.json")).read_text())
    rows, cm = [], Counter()
    for l in leads:
        gold = "purple" if l["gold"] == "registered" else l["gold"]
        g = grader.grade(l["remarks"])
        pred = TO_GOLD.get(g.get("verdict"), "unqualified")
        cm[(gold, pred)] += 1
        rows.append({"sno": l["sno"], "remarks": l["remarks"], "gold": l["gold"], "verdict": g.get("verdict"),
                     "pred": pred, "ok": gold == pred, "reason": g.get("reason")})
    n, ok = len(rows), sum(r["ok"] for r in rows)
    reg = [r for r in rows if r["gold"] == "registered"]
    out = {"brain": config.BRAIN, "n": n, "accuracy": round(ok / n, 3),
           "registered_caught_as_purple": f"{sum(r['pred']=='purple' for r in reg)}/{len(reg)}",
           "confusion": {g: {p: cm[(g, p)] for p in ORDER} for g in ORDER},
           "misses": [r for r in rows if not r["ok"]]}
    Path("data/grader_eval.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(f"brain={config.BRAIN}  accuracy {ok}/{n} = {ok/n:.0%}  registered->purple {out['registered_caught_as_purple']}")
    print("gold \\ pred  " + "  ".join(f"{p:>11}" for p in ORDER))
    for g in ORDER:
        print(f"{g:>11}  " + "  ".join(f"{cm[(g,p)]:>11}" for p in ORDER))
    for r in out["misses"]:
        print(f"  #{r['sno']:>3} gold={r['gold']:<11} got={r['verdict']:<8} {r['remarks'][:70]}")

if __name__ == "__main__":
    main()
