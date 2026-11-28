"""Read-only Meta Ads data: daily spend and results per ad, plus each ad's creative.

Needs META_TOKEN (scope ads_read only) and META_AD_ACCOUNT in settings.env. Nothing here can
change a campaign: it only calls GET endpoints of the Marketing API.
"""
import json, urllib.request, urllib.parse, urllib.error, datetime as dt
from . import config, db

API = "https://graph.facebook.com/v21.0"
CONV = "onsite_conversion.messaging_conversation_started_7d"

SCHEMA = """
create table if not exists ads(ad_id text primary key, name text, campaign text, adset text,
  status text, thumbnail text, body text, title text, sample integer default 0);
create table if not exists ad_daily(ad_id text, day text, spend real, impressions integer, reach integer,
  clicks integer, conversations integer, frequency real, primary key(ad_id, day));
"""

class AdsError(Exception):
    pass

def init(path=None):
    with db.conn(path) as c:
        c.executescript(SCHEMA)

def _get(url, params=None):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        err = json.loads(e.read() or b"{}").get("error", {})
        if err.get("code") == 190:
            raise AdsError("Your Meta token has expired. Generate a new one and update META_TOKEN in settings.env.")
        if err.get("code") in (10, 200, 294):
            raise AdsError("The Meta token doesn't have ads_read permission for this ad account.")
        raise AdsError(f"Meta said: {err.get('message', e.reason)}")

def sync(since="2026-11-15", until=None, path=None):
    token, acct = config.get("META_TOKEN"), (config.get("META_AD_ACCOUNT") or "").replace("act_", "")
    if not token or not acct:
        raise AdsError("Meta isn't connected yet. Add META_TOKEN and META_AD_ACCOUNT to settings.env.")
    until = until or dt.date.today().isoformat()
    init(path)
    params = {"access_token": token, "level": "ad", "time_increment": 1, "limit": 500,
              "time_range": json.dumps({"since": since, "until": until}),
              "fields": "ad_id,ad_name,adset_name,campaign_name,spend,impressions,reach,clicks,frequency,actions"}
    rows, page = [], _get(f"{API}/act_{acct}/insights", params)
    while True:
        rows += page.get("data", [])
        nxt = page.get("paging", {}).get("next")
        if not nxt:
            break
        page = _get(nxt)
    ads = {}
    with db.conn(path) as c:
        c.execute("delete from ads where sample=1")
        c.execute("delete from ad_daily where ad_id like 'sample-%'")
        for r in rows:
            conv = sum(int(float(a["value"])) for a in r.get("actions", []) if a["action_type"] == CONV)
            c.execute("insert or replace into ad_daily values(?,?,?,?,?,?,?,?)",
                      (r["ad_id"], r["date_start"], float(r.get("spend", 0)), int(r.get("impressions", 0)),
                       int(r.get("reach", 0)), int(r.get("clicks", 0)), conv, float(r.get("frequency", 0) or 0)))
            ads[r["ad_id"]] = r
    for ad_id, r in ads.items():
        try:
            a = _get(f"{API}/{ad_id}", {"access_token": token,
                                        "fields": "name,effective_status,creative{thumbnail_url,body,title}"})
        except AdsError:
            a = {}
        cr = a.get("creative", {})
        with db.conn(path) as c:
            c.execute("insert or replace into ads values(?,?,?,?,?,?,?,?,0)",
                      (ad_id, r["ad_name"], r.get("campaign_name"), r.get("adset_name"), a.get("effective_status"),
                       cr.get("thumbnail_url"), cr.get("body"), cr.get("title")))
    return {"ads": len(ads), "rows": len(rows), "since": since, "until": until}

# ---- No-token route: an Ads Manager export (Reports -> Export table data -> .csv, broken down by Day) ----
import csv, re as _re
from pathlib import Path as _Path

def _num(v):
    v = _re.sub(r"[^\d.\-]", "", str(v or ""))
    try:
        return float(v) if v not in ("", "-", ".") else 0.0
    except ValueError:
        return 0.0

def _col(header, *names):
    low = {h.lower().strip(): h for h in header}
    for n in names:
        for k, h in low.items():
            if k == n or k.startswith(n):
                return h
    return None

def _is_export(f):
    try:
        with open(f, newline="", encoding="utf-8-sig") as fh:
            head = fh.readline().lower()
        return "amount spent" in head and ("ad name" in head or "campaign name" in head)
    except Exception:
        return False

def find_export():
    """data/meta_export.csv, else the newest Ads Manager export in ~/Downloads."""
    root = _Path(__file__).resolve().parent.parent
    cands = [root / "data" / "meta_export.csv"] + sorted((_Path.home() / "Downloads").glob("*.csv"),
                                                        key=lambda p: p.stat().st_mtime, reverse=True)[:30]
    found = [f for f in cands if f.exists() and _is_export(f)]
    return max(found, key=lambda p: p.stat().st_mtime) if found else None

def import_csv(f, path=None):
    init(path)
    with open(f, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        raise AdsError(f"{_Path(f).name} has no rows")
    h = list(rows[0].keys())
    c_name, c_id = _col(h, "ad name", "campaign name"), _col(h, "ad id")
    c_day = _col(h, "day", "reporting starts", "date")
    c_spend = _col(h, "amount spent")
    c_impr, c_reach, c_freq = _col(h, "impressions"), _col(h, "reach"), _col(h, "frequency")
    c_clicks = _col(h, "link clicks", "clicks (all)", "clicks")
    c_conv = _col(h, "messaging conversations started", "new messaging contacts")
    c_res, c_ind = _col(h, "results"), _col(h, "result indicator", "result type")
    c_camp, c_set, c_status = _col(h, "campaign name"), _col(h, "ad set name"), _col(h, "ad delivery", "delivery")
    if not (c_name and c_spend and c_day):
        raise AdsError("The export needs Ad name, Day and Amount spent columns. In Ads Manager use Breakdown -> By time -> Day.")
    n, ads = 0, {}
    with db.conn(path) as c:
        c.execute("delete from ads where sample=1")
        c.execute("delete from ad_daily where ad_id like 'sample-%'")
        for r in rows:
            name = (r.get(c_name) or "").strip()
            day = (r.get(c_day) or "").strip()[:10]
            if not name or not _re.match(r"\d{4}-\d{2}-\d{2}", day):
                continue  # the export's totals row has no day
            ad_id = (r.get(c_id) or "").strip() if c_id else ""
            ad_id = ad_id or "csv:" + name
            conv = _num(r.get(c_conv)) if c_conv else 0
            if not conv and c_res and c_ind and "messag" in (r.get(c_ind) or "").lower():
                conv = _num(r.get(c_res))
            c.execute("insert or replace into ad_daily values(?,?,?,?,?,?,?,?)",
                      (ad_id, day, _num(r.get(c_spend)), int(_num(r.get(c_impr))), int(_num(r.get(c_reach))),
                       int(_num(r.get(c_clicks))), int(conv), _num(r.get(c_freq))))
            ads[ad_id] = (name, r.get(c_camp) if c_camp else None, r.get(c_set) if c_set else None,
                          ((r.get(c_status) or "active").upper() if c_status else "ACTIVE"))
            n += 1
        for ad_id, (name, camp, aset, status) in ads.items():
            c.execute("insert or replace into ads values(?,?,?,?,?,?,?,?,0)",
                      (ad_id, name, camp, aset, "ACTIVE" if status in ("ACTIVE", "") else status, None, None, None))
    if not n:
        raise AdsError("No daily rows found. In Ads Manager use Breakdown -> By time -> Day before exporting.")
    return {"ads": len(ads), "rows": n, "file": _Path(f).name}
