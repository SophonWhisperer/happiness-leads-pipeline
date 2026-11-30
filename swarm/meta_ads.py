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
        # The live API replaces any CSV import, so creatives aren't counted twice.
        c.execute("delete from ads where ad_id like 'csv:%'")
        c.execute("delete from ad_daily where ad_id like 'csv:%'")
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

