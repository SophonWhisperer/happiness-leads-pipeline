"""Live check: is every ad number the app shows the same as Meta's right now, and fresh?

Run on the Mac, with the app's settings.env:   python3 scripts/check_meta.py
It only reads from Meta (GET requests) and from data/leads.db; it changes nothing.
Exit code 0 = all checks pass, 1 = something differs (the lines marked FAIL say what).
"""
import datetime as dt, json, sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from swarm import ads_analysis, config, meta_ads  # noqa: E402

TOL = 1.0  # rupees: the app shows whole rupees

def main():
    token, acct = config.get("META_TOKEN"), (config.get("META_AD_ACCOUNT") or "").replace("act_", "").strip()
    if not token or not acct:
        print("FAIL  Meta isn't connected: add META_TOKEN and META_AD_ACCOUNT to settings.env."); return 1
    a = ads_analysis.analyse()
    m, shown_ads, shown_days = a["summary"], {x["ad_id"]: x for x in a["ads"]}, {d["day"]: d for d in a["days"]}
    at, _ = meta_ads.last_sync()
    since = m.get("spend_from") or "2026-11-15"
    today = dt.date.today().isoformat()
    rng = json.dumps({"since": since, "until": today})
    try:
        acct_days = meta_ads._pages(f"{meta_ads.API}/act_{acct}/insights", {"access_token": token, "level": "account",
                                    "time_increment": 1, "time_range": rng, "fields": "spend,impressions,clicks,actions", "limit": 500})
        per_ad = meta_ads._pages(f"{meta_ads.API}/act_{acct}/insights", {"access_token": token, "level": "ad", "filtering": meta_ads.EVERY_AD,
                                 "time_range": rng, "fields": "ad_id,ad_name,spend,impressions,clicks,actions", "limit": 500})
    except meta_ads.AdsError as e:
        print(f"FAIL  Can't read Meta: {e}"); return 1
    bad = 0
    def check(ok, label, detail):
        nonlocal bad
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {label}: {detail}")

    # Freshness
    last_day = m.get("spend_to")
    pulled = dt.datetime.fromisoformat(at) if at else None
    check(bool(pulled) and pulled > dt.datetime.now() - dt.timedelta(hours=1), "Pulled from Meta in the last hour",
          f"last pull {at or 'never'}")
    meta_last = max((r["date_start"] for r in acct_days if float(r.get("spend", 0)) > 0), default=None)
    check(last_day == meta_last, "Latest day with spend", f"app {last_day}, Meta {meta_last}")

    # Totals over the app's range
    in_range = [r for r in acct_days if last_day and r["date_start"] <= last_day]
    meta_spend = sum(float(r["spend"]) for r in in_range)
    check(abs(m["spend"] - meta_spend) <= TOL, f"Total spend {since} to {last_day}", f"app ₹{m['spend']}, Meta ₹{meta_spend:.2f}")
    meta_conv = sum(meta_ads._conv(r) for r in in_range)
    check(m["conversations"] == meta_conv, "WhatsApp chats", f"app {m['conversations']}, Meta {meta_conv}")
    if not last_day or last_day < today:
        later = sum(float(r["spend"]) for r in acct_days if not last_day or r["date_start"] > last_day)
        check(later < TOL, "Spend after the app's last day", f"Meta has ₹{later:.2f} the app hasn't pulled yet")

    # Per day
    for r in acct_days:
        d = r["date_start"]
        if last_day and d <= last_day:
            mine = shown_days.get(d, {}).get("spend", 0)
            check(abs(mine - float(r["spend"])) <= TOL, f"Spend on {d}", f"app ₹{mine}, Meta ₹{float(r['spend']):.2f}")

    # Per ad (Meta's figures for the same range as the app)
    if last_day and last_day < today:
        rng2 = json.dumps({"since": since, "until": last_day})
        per_ad = meta_ads._pages(f"{meta_ads.API}/act_{acct}/insights", {"access_token": token, "level": "ad", "filtering": meta_ads.EVERY_AD,
                                 "time_range": rng2, "fields": "ad_id,ad_name,spend,impressions,clicks,actions", "limit": 500})
    tot = defaultdict(lambda: defaultdict(float))
    for r in per_ad:
        t = tot[r["ad_id"]]
        t["name"] = r["ad_name"]
        for k in ("spend", "impressions", "clicks"):
            t[k] += float(r.get(k, 0) or 0)
        t["conv"] += meta_ads._conv(r)
    for ad_id, t in tot.items():
        x = shown_ads.get(ad_id)
        if not x:
            check(t["spend"] < TOL, f"{t['name']}", f"in Meta (₹{t['spend']:.2f}) but missing from the app"); continue
        check(abs(x["spend"] - t["spend"]) <= TOL, f"{t['name']} spend", f"app ₹{x['spend']}, Meta ₹{t['spend']:.2f}")
        check(x["impressions"] == int(t["impressions"]), f"{t['name']} impressions", f"app {x['impressions']}, Meta {int(t['impressions'])}")
        check(x["conversations"] == int(t["conv"]), f"{t['name']} chats", f"app {x['conversations']}, Meta {int(t['conv'])}")
        ctr = round(100 * t["clicks"] / t["impressions"], 2) if t["impressions"] else None
        check(x["ctr"] == ctr, f"{t['name']} CTR", f"app {x['ctr']}%, Meta {ctr}%")
        cpc = round(t["spend"] / t["conv"]) if t["conv"] else None
        check(x["cost_per_conv"] is None and cpc is None or abs((x["cost_per_conv"] or 0) - (cpc or 0)) <= 1,
              f"{t['name']} cost per chat", f"app ₹{x['cost_per_conv']}, Meta ₹{cpc}")
    print(f"\n{'All checks pass.' if not bad else f'{bad} check(s) failed.'}")
    return 1 if bad else 0

if __name__ == "__main__":
    sys.exit(main())
