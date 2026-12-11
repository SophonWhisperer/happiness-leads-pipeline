"""Everything else Meta reports on the account, beyond spend per ad per day: placements, regions, devices,
time of day, ad quality rankings, video retention, ad set settings (learning status, optimisation, budget)
and budget changes. Read-only, like meta_ads. Each pull is separate, so one refused field never blocks the rest.

Turned into recommendations by insight_recs(): each one names the numbers behind it.
"""
import json, re, datetime as dt
from collections import defaultdict
from pathlib import Path
from . import db, meta_ads

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = """
create table if not exists ad_breakdown(dim text, key text, ad_id text, spend real, impressions integer, reach integer,
  clicks integer, conversations integer, primary key(dim, key, ad_id));
create table if not exists ad_health(ad_id text primary key, quality text, engagement text, conversion text, cpm real,
  ctr real, link_clicks integer, plays integer, p25 integer, p50 integer, p75 integer, p100 integer, thruplays integer);
create table if not exists adset_info(adset_id text primary key, name text, status text, daily_budget real,
  optimization_goal text, bid_strategy text, learning text, targeting text);
create table if not exists budget_history(adset text, day text, old real, new real, source text, primary key(adset, day, source));
"""
DIMS = {"placement": "publisher_platform,platform_position", "region": "region", "device": "impression_device",
        "hour": "hourly_stats_aggregated_by_advertiser_time_zone"}
LABEL = {"placement": "Placement", "region": "Region", "device": "Device", "hour": "Time of day"}
STEPS = {"placement": "Ads Manager → Ad sets → Edit → Placements → Manual placements → untick it.",
         "region": "Ads Manager → Ad sets → Edit → Audience → Locations → exclude or add it.",
         "device": "Ads Manager → Ad sets → Edit → Placements → Devices.",
         "hour": "Ads Manager → Ad sets → Edit → Budget & schedule → Run ads on a schedule (needs a lifetime budget)."}

def init(path=None):
    meta_ads.init(path)
    with db.conn(path) as c:
        c.executescript(SCHEMA)

def _v(r, key):
    """Video metrics come as [{'action_type': 'video_view', 'value': '12'}]."""
    return int(sum(float(a.get("value", 0)) for a in (r.get(key) or [])))

def _key(dim, r):
    if dim == "placement":
        return f"{r.get('publisher_platform', '?')} · {r.get('platform_position', '?')}".replace("_", " ")
    if dim == "hour":
        h = int((r.get(DIMS["hour"]) or "00")[:2])
        return "Night (10pm-6am)" if h >= 22 or h < 6 else "Morning (6am-12)" if h < 12 else "Afternoon (12-5pm)" if h < 17 else "Evening (5-10pm)"
    return (r.get(DIMS[dim]) or "?").replace("_", " ")

def sync_extra(token, acct, since, until, path=None, camps=None):
    """camps: this program's campaign ids when several programs share the ad account (None = whole account)."""
    init(path)
    rng = json.dumps({"since": since, "until": until})
    errors = {}
    def pull(name, url, params):
        try:
            return meta_ads._pages(url, {"access_token": token, "limit": 500, **params})
        except Exception as e:
            errors[name] = str(e)[:200]
            return []
    got = {dim: pull(dim, f"{meta_ads.API}/act_{acct}/insights",
                     {"level": "ad", "time_range": rng, "filtering": meta_ads.every_ad(camps), "breakdowns": bd, "fields": "ad_id,spend,impressions,reach,clicks,actions"})
           for dim, bd in DIMS.items()}
    health = pull("health", f"{meta_ads.API}/act_{acct}/insights", {"level": "ad", "time_range": rng, "filtering": meta_ads.every_ad(camps), "fields":
                  "ad_id,quality_ranking,engagement_rate_ranking,conversion_rate_ranking,cpm,ctr,inline_link_clicks,video_play_actions,"
                  "video_p25_watched_actions,video_p50_watched_actions,video_p75_watched_actions,video_p100_watched_actions,video_thruplay_watched_actions"})
    sets = pull("adsets", f"{meta_ads.API}/act_{acct}/adsets",
                {"fields": "id,name,effective_status,daily_budget,optimization_goal,bid_strategy,learning_stage_info,targeting,campaign_id"})
    if camps is not None:
        sets = [s for s in sets if s.get("campaign_id") in camps]
    acts = pull("activities", f"{meta_ads.API}/act_{acct}/activities",
                {"since": since, "fields": "event_type,event_time,object_name,extra_data"})
    with db.conn(path) as c:
        c.execute("delete from ad_breakdown")
        for dim, rows in got.items():
            agg = defaultdict(lambda: defaultdict(float))
            for r in rows:
                a = agg[(_key(dim, r), r["ad_id"])]
                for k in ("spend", "impressions", "reach", "clicks"):
                    a[k] += float(r.get(k, 0) or 0)
                a["conversations"] += meta_ads._conv(r)
            for (k, ad_id), a in agg.items():
                c.execute("insert into ad_breakdown values(?,?,?,?,?,?,?,?)", (dim, k, ad_id, a["spend"], int(a["impressions"]),
                          int(a["reach"]), int(a["clicks"]), int(a["conversations"])))
        if health:
            c.execute("delete from ad_health")
        for r in health:
            c.execute("insert or replace into ad_health values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (r["ad_id"], r.get("quality_ranking"), r.get("engagement_rate_ranking"), r.get("conversion_rate_ranking"),
                       float(r.get("cpm") or 0), float(r.get("ctr") or 0), int(float(r.get("inline_link_clicks") or 0)),
                       _v(r, "video_play_actions"), _v(r, "video_p25_watched_actions"), _v(r, "video_p50_watched_actions"),
                       _v(r, "video_p75_watched_actions"), _v(r, "video_p100_watched_actions"), _v(r, "video_thruplay_watched_actions")))
        if sets:
            c.execute("delete from adset_info")
        today = dt.date.today().isoformat()
        for s in sets:
            b = int(s["daily_budget"]) / 100 if s.get("daily_budget") else None
            c.execute("insert or replace into adset_info values(?,?,?,?,?,?,?,?)",
                      (s["id"], s["name"], s.get("effective_status"), b, s.get("optimization_goal"), s.get("bid_strategy"),
                       (s.get("learning_stage_info") or {}).get("status"), json.dumps(s.get("targeting") or {})))
            last = c.execute("select new from budget_history where adset=? order by day desc limit 1", (s["name"],)).fetchone()
            if b and (not last or last["new"] != b):  # our own record, in case the activity log isn't readable
                c.execute("insert or replace into budget_history values(?,?,?,?,'seen')", (s["name"], today, last["new"] if last else None, b))
        mine = {s["name"] for s in sets}
        for a in acts:
            if "budget" not in (a.get("event_type") or ""):
                continue
            if camps is not None and a.get("object_name") not in mine:
                continue  # another program's ad set
            nums = [int(n) for n in re.findall(r'"(?:old|new)_value"\s*:\s*"?(\d+)', a.get("extra_data") or "")]
            old = re.search(r'"old_value"\s*:\s*"?(\d+)', a.get("extra_data") or "")
            new = re.search(r'"new_value"\s*:\s*"?(\d+)', a.get("extra_data") or "")
            if new:
                c.execute("insert or replace into budget_history values(?,?,?,?,'meta')",
                          (a.get("object_name") or "?", (a.get("event_time") or "")[:10],
                           int(old.group(1)) / 100 if old else None, int(new.group(1)) / 100))
    return errors

def budget_changes(path=None):
    """Daily budget changes, newest last: Meta's activity log, else data/budget_changes.json, else what syncs saw."""
    init(path)
    with db.conn(path) as c:
        rows = [dict(r) for r in c.execute("select day, old, new, source from budget_history order by day")]
    meta = [r for r in rows if r["source"] == "meta"]
    if meta:
        return meta
    f = ROOT / "data" / "budget_changes.json"
    if f.exists():
        try:
            pts = sorted(json.loads(f.read_text()), key=lambda x: x["day"])
            return [{"day": p["day"], "old": pts[i - 1]["daily_budget"] if i else None, "new": p["daily_budget"], "source": "notes"}
                    for i, p in enumerate(pts)]
        except Exception:
            pass
    return rows

def budget_on(changes, day):
    b = None
    for ch in changes:
        if ch["day"] <= day:
            b = ch["new"]
        elif b is None:
            b = ch["old"]
    return b

def load(path=None):
    init(path)
    with db.conn(path) as c:
        bd = [dict(r) for r in c.execute("select dim, key, sum(spend) spend, sum(impressions) impressions, sum(clicks) clicks,"
                                         " sum(conversations) conversations from ad_breakdown group by dim, key")]
        health = [dict(r) for r in c.execute("select h.*, a.name from ad_health h left join ads a using(ad_id)")]
        sets = [dict(r) for r in c.execute("select * from adset_info")]
    dims = defaultdict(list)
    for r in bd:
        r["cost_per_conv"] = round(r["spend"] / r["conversations"]) if r["conversations"] else None
        r["spend"] = round(r["spend"])
        dims[r["dim"]].append(r)
    for v in dims.values():
        v.sort(key=lambda r: -r["spend"])
    return {"breakdowns": dict(dims), "health": health, "adsets": sets, "budget_changes": budget_changes(path)}

def insight_recs(info, daily, summary, today):
    """Recommendations from the wider Meta data. Returns (kind, title, why, priority, steps) tuples."""
    out = []
    add = lambda kind, title, why, p, steps="": out.append({"kind": kind, "title": title, "why": why, "priority": p, "steps": steps})
    # Budget: judge spend against the budget that was in force each day, and give a fresh raise time.
    ch = info["budget_changes"]
    days = sorted({d["day"] for d in daily if d["day"] < today})[-7:]
    spend_on = defaultdict(float)
    for d in daily:
        spend_on[d["day"]] += d["spend"] or 0
    if ch and ch[-1]["old"] and (dt.date.fromisoformat(today) - dt.date.fromisoformat(ch[-1]["day"])).days <= 3:
        last = ch[-1]
        before = [d for d in days if d < last["day"]][-6:]
        avg = sum(spend_on[d] for d in before) / len(before) if before else None
        used = avg / last["old"] if avg and last["old"] else None
        verdict = ("Meta was already using nearly all of the old budget, so the raise should buy more reach." if used and used >= 0.85 else
                   f"But Meta only spent ₹{round(avg)} a day of the ₹{round(last['old'])} before, so it may not use the extra yet. "
                   "If spend stays under ₹350 a day by Wednesday, widen the audience or add a creative rather than raising more." if used else "")
        add("budget", f"Budget raised from ₹{round(last['old'])} to ₹{round(last['new'])} on {last['day'][5:]}: give it 2-3 days",
            f"A raise over 20% sends the ad set back into Meta's learning phase, so cost per chat often jumps for a couple of days. {verdict}", 1,
            "Nothing to change. Don't edit the ad set again until the learning phase ends.")
    elif ch and days:
        b = [budget_on(ch, d) for d in days]
        pairs = [(spend_on[d], x) for d, x in zip(days, b) if x]
        if pairs and sum(s for s, _ in pairs) < 0.75 * sum(x for _, x in pairs):
            avg_s, avg_b = sum(s for s, _ in pairs) / len(pairs), sum(x for _, x in pairs) / len(pairs)
            add("budget", f"Meta is spending ₹{round(avg_s)} of your ₹{round(avg_b)} daily budget",
                "Raising the budget won't buy more leads right now. Widen the audience (location radius, age) or add creatives so Meta has more to show.", 2)
    # Learning status and settings per ad set.
    for s in info["adsets"]:
        if s["status"] != "ACTIVE":
            continue
        if (s["learning"] or "").upper() in ("FAIL", "LEARNING_LIMITED"):
            add("budget", f"Ad set “{s['name']}” is Learning limited",
                "Meta needs about 50 results a week per ad set to settle; this one gets fewer, so delivery stays unstable. Merge similar ad sets or broaden the audience.", 2,
                "Ads Manager → Ad sets → check the Delivery column; combine ad sets or widen Audience.")
        if s["optimization_goal"] and s["optimization_goal"] not in ("CONVERSATIONS", "REPLIES", "LEAD_GENERATION", "QUALITY_LEAD"):
            add("budget", f"“{s['name']}” optimises for {s['optimization_goal'].replace('_', ' ').lower()}",
                "You want WhatsApp conversations, so tell Meta that: it will find people more likely to message.", 2,
                "Ads Manager → Ad sets → Edit → Conversion → Performance goal: Maximise conversations.")
    # Breakdowns: expensive or wasted segments, and the cheapest ones.
    for dim, rows in info["breakdowns"].items():
        tot_s, tot_c = sum(r["spend"] for r in rows), sum(r["conversations"] for r in rows)
        if not tot_c or tot_s < 300:
            continue
        avg = tot_s / tot_c
        n = 0
        for r in rows:
            if n < 2 and r["spend"] >= max(150, 0.08 * tot_s) and (not r["conversations"] or r["spend"] / r["conversations"] >= 1.6 * avg):
                add("audience", f"{LABEL[dim]}: cut back on {r['key']}",
                    f"₹{r['spend']} spent there for {r['conversations']} chat{'s' if r['conversations'] != 1 else ''}"
                    + (f" (₹{r['cost_per_conv']} each vs ₹{round(avg)} average)." if r["conversations"] else "."), 2, STEPS[dim])
                n += 1
        best = [r for r in rows if r["conversations"] >= 8 and r["spend"] / r["conversations"] <= 0.7 * avg]
        if best:
            r = min(best, key=lambda r: r["spend"] / r["conversations"])
            add("audience", f"{LABEL[dim]}: {r['key']} brings the cheapest chats",
                f"₹{r['cost_per_conv']} per chat over {r['conversations']} chats vs ₹{round(avg)} average"
                f" ({round(100 * r['spend'] / tot_s)}% of spend).", 3, STEPS[dim])
    # Ad quality and video retention.
    for h in info["health"]:
        nm = h.get("name") or h["ad_id"]
        bad = [k for k, label in (("quality", "quality"), ("engagement", "engagement"), ("conversion", "conversion rate"))
               if (h.get(k) or "").startswith("BELOW_AVERAGE")]
        if bad:
            add("creative", f"“{nm}” ranks below average on {', '.join(bad)}",
                "Meta compares it with other ads shown to the same people. Below-average ads cost more per result; refresh the image or first line.", 2,
                "Ads Manager → Ads → Duplicate the ad → change the image or primary text.")
        if h.get("plays", 0) >= 200:
            hold = h["p25"] / h["plays"] if h["plays"] else 0
            if hold < 0.25:
                add("creative", f"“{nm}”: most people drop off in the first seconds",
                    f"Only {round(100 * hold)}% of {h['plays']} plays reach a quarter of the video. Put the strongest moment and a caption in the first 3 seconds.", 2)
    # Cost of reaching people: CPM rising means the audience is getting saturated.
    by_day = defaultdict(lambda: [0.0, 0])
    for d in daily:
        by_day[d["day"]][0] += d["spend"] or 0
        by_day[d["day"]][1] += d["impressions"] or 0
    ds = [d for d in sorted(by_day) if d < today and by_day[d][1] > 300]
    if len(ds) >= 8:
        cpm = lambda xs: 1000 * sum(by_day[d][0] for d in xs) / max(1, sum(by_day[d][1] for d in xs))
        a, b = cpm(ds[:4]), cpm(ds[-4:])
        if b > 1.3 * a:
            add("audience", f"Reaching people costs {round(100 * (b / a - 1))}% more than at the start",
                f"₹{round(a)} per 1,000 views in the first days vs ₹{round(b)} lately: the same people keep seeing your ads. Widen the location radius or age range.", 2)
    return out
