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
create table if not exists ad_audience(ad_id text, day text, age text, gender text, spend real,
  impressions integer, reach integer, conversations integer, primary key(ad_id, day, age, gender));
create table if not exists ad_budget(adset text primary key, daily_budget real, source text);
create table if not exists meta_sync(id integer primary key check (id = 1), at text, error text);
"""
# Her own copies of the creatives (data/creatives/, not in git) look better than Meta's small thumbnails.
LOCAL_CREATIVES = {"tree ad": "tree.png", "statistics ad": "statistics.png", "pieces of mind ad": "pieces.png",
                   "genuine smile video ad": "video.jpg"}
FRESH_MINUTES = 10  # the Ads tab and Diagnose pull from Meta again when the last pull is older than this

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

def _pages(url, params):
    rows, page = [], _get(url, params)
    while True:
        rows += page.get("data", [])
        nxt = page.get("paging", {}).get("next")
        if not nxt:
            return rows
        page = _get(nxt)

def _conv(r):
    return sum(int(float(a["value"])) for a in r.get("actions", []) if a["action_type"] == CONV)

def sync(since="2026-11-15", until=None, path=None):
    """Pull everything the Ads tab and the Ads Analyst use, straight from Meta: results per ad per day,
    the same split by age and gender, each ad's creative, and each ad set's daily budget."""
    token, acct = config.get("META_TOKEN"), (config.get("META_AD_ACCOUNT") or "").replace("act_", "").strip()
    if not token or not acct:
        raise AdsError("Meta isn't connected yet. Add META_TOKEN and META_AD_ACCOUNT to settings.env.")
    until = until or dt.date.today().isoformat()
    init(path)
    base = {"access_token": token, "level": "ad", "time_increment": 1, "limit": 500,
            "time_range": json.dumps({"since": since, "until": until})}
    try:
        rows = _pages(f"{API}/act_{acct}/insights", {**base, "fields": "ad_id,ad_name,adset_name,campaign_name,spend,impressions,reach,clicks,frequency,actions"})
        aud = _pages(f"{API}/act_{acct}/insights", {**base, "breakdowns": "age,gender", "fields": "ad_id,spend,impressions,reach,actions"})
        sets = _pages(f"{API}/act_{acct}/adsets", {"access_token": token, "limit": 200, "fields": "name,daily_budget,effective_status"})
    except AdsError as e:
        with db.conn(path) as c:
            c.execute("insert or replace into meta_sync values(1, (select at from meta_sync where id=1), ?)", (str(e),))
        raise
    ads = {}
    with db.conn(path) as c:
        # Meta is the only source: clear sample ads and anything from an old import before writing.
        for t in ("ads", "ad_daily", "ad_audience", "ad_budget"):
            c.execute(f"delete from {t}")
        for r in rows:
            c.execute("insert or replace into ad_daily values(?,?,?,?,?,?,?,?)",
                      (r["ad_id"], r["date_start"], float(r.get("spend", 0)), int(r.get("impressions", 0)),
                       int(r.get("reach", 0)), int(r.get("clicks", 0)), _conv(r), float(r.get("frequency", 0) or 0)))
            ads[r["ad_id"]] = r
        for r in aud:
            c.execute("insert or replace into ad_audience values(?,?,?,?,?,?,?,?)",
                      (r["ad_id"], r["date_start"], r.get("age") or "?", r.get("gender") or "?", float(r.get("spend", 0)),
                       int(r.get("impressions", 0)), int(r.get("reach", 0)), _conv(r)))
        for a in sets:
            if a.get("daily_budget") and a.get("effective_status") == "ACTIVE":
                c.execute("insert or replace into ad_budget values(?,?,'api')", (a["name"], int(a["daily_budget"]) / 100))
    for ad_id, r in ads.items():
        try:
            a = _get(f"{API}/{ad_id}", {"access_token": token,
                                        "fields": "name,effective_status,creative{thumbnail_url,body,title}"})
        except AdsError:
            a = {}
        cr = a.get("creative", {})
        local = LOCAL_CREATIVES.get((r["ad_name"] or "").strip().lower())
        root = __import__("pathlib").Path(__file__).resolve().parent.parent / "data" / "creatives"
        thumb = f"/creatives/{local}" if local and (root / local).exists() else cr.get("thumbnail_url")
        with db.conn(path) as c:
            c.execute("insert or replace into ads values(?,?,?,?,?,?,?,?,0)",
                      (ad_id, r["ad_name"], r.get("campaign_name"), r.get("adset_name"), a.get("effective_status"),
                       thumb, cr.get("body"), cr.get("title")))
    from . import meta_insights
    extra_errors = meta_insights.sync_extra(token, acct, since, until, path)
    with db.conn(path) as c:
        c.execute("insert or replace into meta_sync values(1, ?, ?)", (dt.datetime.now().isoformat(timespec="seconds"),
                  ("Some Meta data couldn't be read: " + ", ".join(extra_errors)) if extra_errors else None))
    return {"ads": len(ads), "rows": len(rows), "since": since, "until": until, "partial": extra_errors}

def last_sync(path=None):
    init(path)
    with db.conn(path) as c:
        r = c.execute("select at, error from meta_sync where id=1").fetchone()
    return (r["at"], r["error"]) if r else (None, None)

def ensure_fresh(path=None, max_minutes=FRESH_MINUTES):
    """Pull from Meta if the last pull is older than max_minutes. Returns an error message, or None."""
    if not config.get("META_TOKEN"):
        return "Meta isn't connected yet. Add META_TOKEN and META_AD_ACCOUNT to settings.env."
    at, _ = last_sync(path)
    if at and max_minutes and dt.datetime.fromisoformat(at) > dt.datetime.now() - dt.timedelta(minutes=max_minutes):
        return None
    try:
        sync(path=path)
        return None
    except AdsError as e:
        return str(e)
    except Exception as e:  # no internet, Meta down: keep showing the last numbers
        return f"Couldn't reach Meta ({e.__class__.__name__}). Showing the last numbers pulled."
