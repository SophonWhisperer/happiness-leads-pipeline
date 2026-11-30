"""Can the app tell which ad each WhatsApp lead came from? Prints counts and your ad names only:
no lead names, numbers or messages.
Usage: python3 scripts/wa_find_ads.py"""
import sys, sqlite3, datetime as dt
from collections import Counter
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from swarm import wa_desktop as w, config, db, ads_analysis

with db.conn() as c:
    ads = [dict(r) for r in c.execute("select * from ads where coalesce(sample,0)=0")]
print(f"{len(ads)} ads from Meta:", ", ".join(a["name"] for a in ads))
for a in ads:
    strong, text = ads_analysis.ad_keys(a)
    print(f"  {a['name']}: {len(strong)} ids/links, {len(text)} texts to look for")
since = dt.datetime.fromisoformat(config.get("FETCH_SINCE", "2026-11-15")).astimezone()
found = w.new_inquiries(since, config.get("WA_STORE"))
cards = [f for f in found if f.get("ad_ref")]
print(f"\nChats started by them since {since:%b %d}: {len(found)} | with an ad card: {len(cards)}")
res = Counter()
names = {a["ad_id"]: a["name"] for a in ads}
for f in cards:
    hit = ads_analysis.best_ad(f["ad_ref"], ads)
    if hit:
        res[names[hit]] += 1
    else:
        ref = ads_analysis._norm(f["ad_ref"])
        many = [a["name"] for a in ads if any(k and k.lower() in ref for k in set().union(*ads_analysis.ad_keys(a)))]
        res["(matches several: " + " / ".join(many) + ")" if many else "(matches no ad)"] += 1
print("Ad card -> ad:")
for k, v in res.most_common():
    print(f"  {v:4d}  {k}")
# What kind of things the unmatched cards hold (types only, never the text)
kinds = Counter()
for f in cards:
    if not ads_analysis.best_ad(f["ad_ref"], ads):
        for p in f["ad_ref"].split(" | "):
            kinds["link fb.me" if "fb.me" in p else "link instagram" if "instagram" in p else "link facebook" if "facebook" in p
                  else "long number" if p.replace("_", "").isdigit() and len(p) >= 8 else "other link" if p.startswith("http") else "text"] += 1
if kinds:
    print("Unmatched cards contain:", dict(kinds))
print("\nDone. Paste everything above into the chat.")
