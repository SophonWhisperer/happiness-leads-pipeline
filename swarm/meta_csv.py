"""Import a Meta Ads Manager export (Reports > Export > CSV) until the API token is connected.

Expects the ad-level export broken down by day, age and gender: columns "Reporting starts", "Ad name",
"Age", "Gender", "Results", "Result indicator", "Amount spent (INR)", "Impressions", "Reach",
"Ad set name", "Ad set budget". Rows are summed per ad per day into the same tables the API sync fills,
and kept per age/gender in ad_audience. Re-importing replaces the CSV data; nothing is sent anywhere.
"""
import csv, io, re
from collections import defaultdict
from . import db, meta_ads

CONV = "messaging_conversation_started"
AUDIENCE = """
create table if not exists ad_audience(ad_id text, day text, age text, gender text, spend real,
  impressions integer, reach integer, conversations integer, primary key(ad_id, day, age, gender));
create table if not exists ad_budget(adset text primary key, daily_budget real, source text);
"""
# What each of her creatives is, so the Ads tab can show it next to the numbers (files in data/creatives/).
CREATIVES = {
    "tree ad": ("tree.png", "Blossom your body & consciousness: bare tree vs blossoming tree, life before/after Sudarshan Kriya"),
    "statistics ad": ("statistics.png", "Program takeaways: deep sleep +218%, depression remission 70%, immunity +33%, cortisol -56%"),
    "pieces of mind ad": ("pieces.png", "From pieces of mind to peace of mind: puzzle illustration, morning & evening batches"),
    "genuine smile video ad": ("video.jpg", "Video testimonial: participant on how much she smiled in 3 days, captioned \"Online Happiness Program\""),
}

class CsvError(Exception):
    pass

def init(path=None):
    meta_ads.init(path)
    with db.conn(path) as c:
        c.executescript(AUDIENCE)

def _num(x):
    try:
        return float(str(x).replace(",", "") or 0)
    except ValueError:
        return 0.0

def import_text(text, path=None):
    rows = list(csv.DictReader(io.StringIO(text.lstrip("﻿"))))
    if not rows or "Reporting starts" not in rows[0]:
        raise CsvError("This doesn't look like a Meta Ads Manager export (no 'Reporting starts' column).")
    if "Ad name" not in rows[0]:
        raise CsvError("This is the campaign-level export. Upload the Ads export (it has an 'Ad name' column) so each creative can be compared.")
    init(path)
    daily = defaultdict(lambda: defaultdict(float))
    ads, budgets = {}, {}
    with db.conn(path) as c:
        c.execute("delete from ads where sample=1 or ad_id like 'csv:%'")
        c.execute("delete from ad_daily where ad_id like 'sample-%' or ad_id like 'csv:%'")
        c.execute("delete from ad_audience where ad_id like 'csv:%'")
        for r in rows:
            name = r["Ad name"].strip()
            ad_id = "csv:" + re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
            day = r["Reporting starts"][:10]
            conv = _num(r.get("Results")) if CONV in (r.get("Result indicator") or "") else 0
            spend, impr, reach = _num(r.get("Amount spent (INR)")), _num(r.get("Impressions")), _num(r.get("Reach"))
            d = daily[(ad_id, day)]
            d["spend"] += spend; d["impressions"] += impr; d["reach"] += reach; d["conversations"] += conv
            c.execute("insert or replace into ad_audience values(?,?,?,?,?,?,?,?)",
                      (ad_id, day, r.get("Age") or "?", r.get("Gender") or "?", spend, int(impr), int(reach), int(conv)))
            ads[ad_id] = (name, r.get("Campaign name") or "", r.get("Ad set name") or "", r.get("Ad delivery") or "")
            if r.get("Ad set name") and r.get("Ad set budget") and (r.get("Ad set budget type") or "").lower() == "daily":
                budgets[r["Ad set name"]] = _num(r["Ad set budget"])
        for (ad_id, day), d in daily.items():
            c.execute("insert or replace into ad_daily values(?,?,?,?,?,?,?,?)",
                      (ad_id, day, round(d["spend"], 2), int(d["impressions"]), int(d["reach"]), 0,
                       int(d["conversations"]), round(d["impressions"] / d["reach"], 2) if d["reach"] else None))
        for ad_id, (name, camp, adset, status) in ads.items():
            thumb, body = CREATIVES.get(name.lower(), (None, None))
            c.execute("insert or replace into ads values(?,?,?,?,?,?,?,?,0)",
                      (ad_id, name, camp, adset, (status or "").upper() or None,
                       f"/creatives/{thumb}" if thumb else None, body, None))
        for adset, b in budgets.items():
            c.execute("insert or replace into ad_budget values(?,?,'csv')", (adset, b))
    days = sorted({d for _, d in daily})
    return {"ads": len(ads), "rows": len(rows), "since": days[0] if days else None, "until": days[-1] if days else None,
            "spend": round(sum(d["spend"] for d in daily.values())),
            "conversations": int(sum(d["conversations"] for d in daily.values()))}

def import_file(p, path=None):
    with open(p, encoding="utf-8-sig") as f:
        return import_text(f.read(), path)
