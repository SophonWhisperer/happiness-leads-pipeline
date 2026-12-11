"""Read-only Meta Ads data: daily spend and results per ad, plus each ad's creative.

Needs META_TOKEN (scope ads_read only) and META_AD_ACCOUNT in settings.env. Nothing here can
change a campaign: it only calls GET endpoints of the Marketing API.
"""
import json, urllib.request, urllib.parse, urllib.error, datetime as dt
from . import config, db, net, programs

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
create table if not exists account_daily(day text primary key, spend real, impressions integer, clicks integer, conversations integer);
"""
# Meta leaves deleted and archived ads out of insights unless asked, but their spend is still in the account total.
ALL_STATUSES = ["ACTIVE", "PAUSED", "DELETED", "ARCHIVED", "PENDING_REVIEW", "DISAPPROVED", "PREAPPROVED",
                "PENDING_BILLING_INFO", "CAMPAIGN_PAUSED", "ADSET_PAUSED", "IN_PROCESS", "WITH_ISSUES"]
EVERY_AD = json.dumps([{"field": "ad.effective_status", "operator": "IN", "value": ALL_STATUSES}])

def local_image(ad_name):
    """/creatives/<file> for her own copy of this ad's picture in data/creatives, or None."""
    import re as _re
    root = programs.DATA / "creatives"
    name = (ad_name or "").strip()
    if not name or not root.is_dir():
        return None
    want = {_re.sub(r"[^a-z0-9]+", "", name.lower())}
    if LOCAL_CREATIVES.get(name.lower()):
        want.add(_re.sub(r"[^a-z0-9]+", "", LOCAL_CREATIVES[name.lower()].rsplit(".", 1)[0]))
    for f in sorted(root.iterdir()):
        stem, _, ext = f.name.rpartition(".")
        if ext.lower() in ("png", "jpg", "jpeg", "webp") and _re.sub(r"[^a-z0-9]+", "", stem.lower()) in want \
                and _re.fullmatch(r"[\w.-]+", f.name):
            return f"/creatives/{f.name}"
    return None

def every_ad(camps=None):
    """Every ad, deleted ones too; only in these campaigns when a program has its own (None = whole account)."""
    if camps is None:
        return EVERY_AD
    return json.dumps([{"field": "ad.effective_status", "operator": "IN", "value": ALL_STATUSES},
                       {"field": "campaign.id", "operator": "IN", "value": sorted(camps)}])

def _by_day(rows):
    out = {}
    for r in rows:
        d = out.setdefault(r["date_start"], {"date_start": r["date_start"], "spend": 0.0, "impressions": 0, "clicks": 0, "actions": []})
        d["spend"] += float(r.get("spend", 0) or 0)
        d["impressions"] += int(r.get("impressions", 0) or 0)
        d["clicks"] += int(r.get("clicks", 0) or 0)
        d["actions"] += r.get("actions") or []
    return list(out.values())
# Her own copies of the creatives (data/creatives/, not in git) look better than Meta's small thumbnails.
# Any ad works: save the picture as data/creatives/<ad name>.png (or .jpg), e.g. "Tree Ad.png". The four
# OMBW ads also keep their old short file names below.
LOCAL_CREATIVES = {"tree ad": "tree.png", "statistics ad": "statistics.png", "pieces of mind ad": "pieces.png",
                   "genuine smile video ad": "video.jpg"}
FRESH_MINUTES = 10  # the Ads tab and Diagnose pull from Meta again when the last pull is older than this

class AdsError(Exception):
    pass

def init(path=None):
    with db.conn(path) as c:
        c.executescript(SCHEMA)
        if "refs" not in {r[1] for r in c.execute("pragma table_info(ads)")}:
            c.execute("alter table ads add column refs text")  # JSON list: post/video ids, links, ad texts (to match WhatsApp's ad card)

def creative_refs(ad_id, cr):
    """Everything about an ad that WhatsApp's ad card might repeat: ids, links, headlines, texts."""
    out = [ad_id]
    def walk(v):
        if isinstance(v, dict):
            for k, x in v.items():
                if k in ("image_hash", "image_crop", "call_to_action_type"):
                    continue
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
        elif isinstance(v, (str, int)) and len(str(v)) >= 6:
            out.append(str(v))
    for k in ("effective_object_story_id", "object_story_id", "video_id", "instagram_permalink_url", "object_url",
              "link_url", "body", "title", "object_story_spec", "asset_feed_spec"):
        walk(cr.get(k))
    sid = cr.get("effective_object_story_id") or ""
    if "_" in sid:
        out.append(sid.split("_", 1)[1])  # the post id on its own
    return list(dict.fromkeys(out))[:60]

def _first_text(cr, keys):
    spec = cr.get("object_story_spec") or {}
    feed = cr.get("asset_feed_spec") or {}
    for k in keys:
        for v in ((spec.get("link_data") or {}).get(k), (spec.get("video_data") or {}).get(k)):
            if v:
                return v
    for k, f in (("message", "bodies"), ("name", "titles"), ("title", "titles")):
        if k in keys and feed.get(f):
            return (feed[f][0] or {}).get("text")
    return None

def _get(url, params=None):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        with net.urlopen(url, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read() or b"{}").get("error", {})
        except ValueError:
            err = {}
        raise AdsError(explain(err, e.reason))

def explain(err, reason=""):
    """Meta's error in plain words, always with Meta's own message and code so the real cause is visible."""
    code, sub, msg = err.get("code"), err.get("error_subcode"), err.get("message") or reason or "unknown error"
    tag = f" (Meta: “{msg}”, code {code}" + (f"/{sub}" if sub else "") + ")"
    if code == 190:
        return "Your Meta token has expired or was revoked. Generate a new one and update META_TOKEN in settings.env." + tag
    if sub == 5258005 or "api access blocked" in msg.lower():
        return ("Meta has blocked API access for the app this token belongs to, so no ad numbers can be pulled. "
                "Open the app on developers.facebook.com → App Dashboard / Alerts, clear the restriction or verification it asks for, "
                "then make a new token with ads_read and put it in settings.env as META_TOKEN." + tag)
    if code in (4, 17, 32, 613, 80000, 80004):
        return "Meta is rate-limiting this ad account. It clears on its own within an hour; the app will try again." + tag
    if code in (10, 200, 294):
        return "The Meta token doesn't have ads_read permission for this ad account." + tag
    return f"Meta said: {msg}" + tag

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

NO_ACCOUNT = "This program has no Meta ad account yet. Add its ad account id under Programs (top left)."

def account_campaigns(token, acct):
    """Every campaign in the ad account (any status), newest first. Kept in data/ so the Programs panel
    can show them even when Meta can't be reached."""
    cache = programs.DATA / f"meta_campaigns_{acct}.json"
    try:
        rows = _pages(f"{API}/act_{acct}/campaigns", {"access_token": token, "limit": 200,
                      "fields": "id,name,effective_status,start_time",
                      "filtering": json.dumps([{"field": "effective_status", "operator": "IN", "value": ALL_STATUSES}])})
        rows = [{k: r.get(k) for k in ("id", "name", "effective_status", "start_time")} for r in rows]
        rows.sort(key=lambda r: r.get("start_time") or "", reverse=True)
        cache.write_text(json.dumps(rows))
        return rows
    except AdsError:
        if cache.exists():
            return json.loads(cache.read_text())
        raise

def program_campaigns(path, acct, token):
    """Which campaigns belong to this program: the ones ticked for it under Programs. A program with none
    ticked gets every campaign that no other program on the same ad account has ticked, so one program alone
    on an account needs no ticking. None means the whole account (no filter)."""
    p = programs.for_path(path)
    if p is None:
        return None
    if p.get("campaigns"):
        return set(p["campaigns"])
    taken = {c for o in programs.every() if o["id"] != p["id"] and programs.clean_account(o.get("ad_account")) == acct
             for c in (o.get("campaigns") or [])}
    sharing = [o for o in programs.every() if o["id"] != p["id"] and programs.clean_account(o.get("ad_account")) == acct]
    if not sharing:
        return None
    return {c["id"] for c in account_campaigns(token, acct)} - taken

def sync(since=None, until=None, path=None, acct=None):
    """Pull everything the Ads tab and the Ads Analyst use, straight from Meta: results per ad per day,
    the same split by age and gender, each ad's creative, and each ad set's daily budget."""
    token = config.get("META_TOKEN")
    acct = (acct or programs.ad_account(path) or "").replace("act_", "").strip()  # each program has its own ad account
    if not token:
        raise AdsError("Meta isn't connected yet. Add META_TOKEN to settings.env.")
    if not acct:
        raise AdsError(NO_ACCOUNT)
    since = since or programs.ads_from(path)
    until = until or dt.date.today().isoformat()
    init(path)
    try:
        camps = program_campaigns(path, acct, token)  # several programs can share one ad account
    except AdsError as e:
        camps = None
        with db.conn(path) as c:
            c.execute("insert or replace into meta_sync values(1, (select at from meta_sync where id=1), ?)", (str(e),))
        raise
    if camps is not None and not camps:
        raise AdsError("No Meta campaigns belong to this program yet. Tick them under Programs.")
    base = {"access_token": token, "level": "ad", "time_increment": 1, "limit": 500, "filtering": every_ad(camps),
            "time_range": json.dumps({"since": since, "until": until})}
    try:
        rows = _pages(f"{API}/act_{acct}/insights", {**base, "fields": "ad_id,ad_name,adset_name,campaign_name,spend,impressions,reach,clicks,frequency,actions"})
        aud = _pages(f"{API}/act_{acct}/insights", {**base, "breakdowns": "age,gender", "fields": "ad_id,spend,impressions,reach,actions"})
        if camps is None:  # Meta's own account total: the figure Ads Manager shows
            acct_rows = _pages(f"{API}/act_{acct}/insights", {**{k: v for k, v in base.items() if k != "filtering"},
                                                              "level": "account", "fields": "spend,impressions,clicks,actions"})
        else:  # this program's campaigns only, summed per day (deleted ones included)
            acct_rows = _by_day(_pages(f"{API}/act_{acct}/insights", {**base, "level": "campaign",
                                       "filtering": json.dumps([{"field": "campaign.id", "operator": "IN", "value": sorted(camps)}]),
                                       "fields": "campaign_id,spend,impressions,clicks,actions"}))
        sets = _pages(f"{API}/act_{acct}/adsets", {"access_token": token, "limit": 200, "fields": "name,daily_budget,effective_status,campaign_id"})
        if camps is not None:
            sets = [s for s in sets if s.get("campaign_id") in camps]
    except AdsError as e:
        with db.conn(path) as c:
            c.execute("insert or replace into meta_sync values(1, (select at from meta_sync where id=1), ?)", (str(e),))
        raise
    ads = {}
    with db.conn(path) as c:
        # Meta is the only source: clear sample ads and anything from an old import before writing.
        for t in ("ads", "ad_daily", "ad_audience", "ad_budget", "account_daily"):
            c.execute(f"delete from {t}")
        for r in acct_rows:  # Meta's own account total per day: the figure Ads Manager shows, used to check ours
            c.execute("insert or replace into account_daily values(?,?,?,?,?)", (r["date_start"], float(r.get("spend", 0)),
                      int(r.get("impressions", 0)), int(r.get("clicks", 0)), _conv(r)))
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
                                        "fields": "name,effective_status,creative{thumbnail_url,body,title,effective_object_story_id,object_story_id,"
                                                  "video_id,instagram_permalink_url,object_url,link_url,object_story_spec,asset_feed_spec}"})
        except AdsError:
            a = {}
        cr = a.get("creative", {})
        thumb = local_image(r["ad_name"]) or cr.get("thumbnail_url")
        with db.conn(path) as c:
            c.execute("insert or replace into ads(ad_id,name,campaign,adset,status,thumbnail,body,title,sample,refs)"
                      " values(?,?,?,?,?,?,?,?,0,?)",
                      (ad_id, r["ad_name"], r.get("campaign_name"), r.get("adset_name"), a.get("effective_status"), thumb,
                       cr.get("body") or _first_text(cr, ("message",)), cr.get("title") or _first_text(cr, ("name", "title")),
                       json.dumps(creative_refs(ad_id, cr), ensure_ascii=False)))
    from . import meta_insights
    extra_errors = meta_insights.sync_extra(token, acct, since, until, path, camps)
    with db.conn(path) as c:
        c.execute("insert or replace into meta_sync values(1, ?, ?)", (dt.datetime.now().isoformat(timespec="seconds"),
                  ("Some Meta data couldn't be read: " + ", ".join(extra_errors)) if extra_errors else None))
    return {"ads": len(ads), "rows": len(rows), "since": since, "until": until, "partial": extra_errors}

def last_sync(path=None):
    init(path)
    with db.conn(path) as c:
        r = c.execute("select at, error from meta_sync where id=1").fetchone()
    return (r["at"], r["error"]) if r else (None, None)

_FAIL = {}  # last failed pull per database, so a blocked token isn't retried on every page load
RETRY_MINUTES = 10

def _stale(msg, path=None):
    at, _ = last_sync(path)
    if not at:
        return msg + " No Meta numbers have been pulled yet."
    t = dt.datetime.fromisoformat(at)
    return msg + f" Showing the last numbers pulled, from {t.strftime('%b')} {t.day} {t.strftime('%I:%M%p').lstrip('0').lower()}."

def ensure_fresh(path=None, max_minutes=FRESH_MINUTES):
    """Pull from Meta if the last pull is older than max_minutes. Returns an error message, or None."""
    if not config.get("META_TOKEN"):
        return "Meta isn't connected yet. Add META_TOKEN to settings.env."
    if not programs.ad_account(path):
        return NO_ACCOUNT
    key = str(path or getattr(db.ACTIVE, "path", None) or config.DB_PATH)
    fail = _FAIL.setdefault(key, {"at": None, "error": None})
    at, _ = last_sync(path)
    if at and max_minutes and dt.datetime.fromisoformat(at) > dt.datetime.now() - dt.timedelta(minutes=max_minutes):
        return None
    if max_minutes and fail["at"] and fail["at"] > dt.datetime.now() - dt.timedelta(minutes=RETRY_MINUTES):
        return _stale(fail["error"], path)
    try:
        sync(path=path)
        fail.update(at=None, error=None)
        return None
    except AdsError as e:
        msg = str(e)
    except Exception as e:  # no internet, Meta down: keep showing the last numbers
        msg = f"Couldn't reach Meta ({e.__class__.__name__})."
    fail.update(at=dt.datetime.now(), error=msg)
    return _stale(msg, path)
