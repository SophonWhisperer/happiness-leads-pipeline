"""Programs: each course you run leads for (OMBW Dec 3-6, the Dec 17-20 Offline program, ...).

Every program keeps its own leads database, so its Calls list, All leads board, numbers and
Strategic insights start fresh. A program also has its own Meta campaigns and start date (all programs share one ad account).
The list lives in data/programs.json (not in git). Which program a request is about comes from the
picker in the app (sent as the X-Program header) and is held per request thread, so two people
looking at different programs at the same time don't mix them up.
"""
import json, re, threading, contextlib, datetime as dt
from pathlib import Path
from . import config, db

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
FILE = DATA / "programs.json"
_lock = threading.Lock()
_local = threading.local()

# What every program can say about itself. Everything the app writes for a program (call lines, the Grader's
# rules, ad suggestions, the chat) comes from these, never from text about one particular batch.
FIELDS = {"name": "", "course": "Happiness Program", "campaigns": [], "leads_from": "", "ads_from": "", "starts_on": "", "ends_on": "",
          "donation": None, "format": "online", "venue": "", "batches": [], "pitch": "", "sheet": ""}

# The two programs that existed when programs were added. Filled in under any field the saved file lacks.
KNOWN = {
    "ombw-dec-3-6": {"name": "OMBW Dec 3-6", "db": "leads.db", "leads_from": "2026-11-15", "ads_from": "2026-11-15",
                     "starts_on": "2026-12-03", "ends_on": "2026-12-06", "donation": int(config.get("DONATION", "3000")), "format": "online",
                     "batches": [{"name": "Morning", "time": "6:30-8:30am"}, {"name": "Evening", "time": "6:30-8:30pm"}],
                     "pitch": "Sudarshan Kriya breathing technique, live with a teacher; people report better sleep, less stress, more energy."},
    "offline-dec-17-20": {"name": "Dec 17-20 Offline program", "db": "program-offline-dec-17-20.db", "leads_from": "2026-12-11",
                          "ads_from": "2026-12-01", "starts_on": "2026-12-17", "ends_on": "2026-12-20", "format": "offline",
                          "batches": [{"name": "Morning", "time": ""}, {"name": "Evening", "time": ""}]},
}

def _defaults():
    # Everything before programs existed belongs to OMBW Dec 3-6 and stays in data/leads.db.
    old = {**KNOWN["ombw-dec-3-6"], "id": "ombw-dec-3-6"}
    return {"current": "offline-dec-17-20", "programs": [old, {**KNOWN["offline-dec-17-20"], "id": "offline-dec-17-20"}]}

def _fill(p):
    return {**FIELDS, **KNOWN.get(p["id"], {}), **{k: v for k, v in p.items() if v not in (None, "", [])}}

def load():
    """The saved list, or the two starting programs until something is changed (only then is the file written)."""
    with _lock:
        d = json.loads(FILE.read_text()) if FILE.exists() else _defaults()
    d["programs"] = [_fill(p) for p in d["programs"]]
    return d

def _save(d):
    with _lock:
        DATA.mkdir(parents=True, exist_ok=True)
        FILE.write_text(json.dumps(d, indent=2, ensure_ascii=False))

def every():
    return [{**p, "path": str(DATA / p["db"])} for p in load()["programs"]]

def get(pid):
    return next((p for p in every() if p["id"] == pid), None)

def current():
    d = load()
    return get(d.get("current")) or every()[0]

def for_path(path):
    """The program whose database is `path` (None for replay or test databases)."""
    path = str(Path(path or getattr(db.ACTIVE, "path", None) or config.DB_PATH).resolve())
    return next((p for p in every() if str(Path(p["path"]).resolve()) == path), None)

def use(pid):
    """Point this request thread at a program; db.conn() without a path then opens its database."""
    p = get(pid) if pid else None
    p = p or current()
    _local.pid = p["id"]
    db.ACTIVE.path = p["path"]
    db.init(p["path"])
    return p

def active():
    return get(getattr(_local, "pid", None)) or current()

def bind(path):
    """For a background thread (Diagnose, the Creative agent): work on the program whose database is `path`."""
    if path:
        db.ACTIVE.path = path

@contextlib.contextmanager
def using(pid):
    before_pid, before_path = getattr(_local, "pid", None), getattr(db.ACTIVE, "path", None)
    try:
        yield use(pid)
    finally:
        _local.pid, db.ACTIVE.path = before_pid, before_path

def clean_account(v):
    return (v or "").replace("act_", "").strip()

def ad_account(path=None):
    """The one Meta ad account every program runs from: META_AD_ACCOUNT in settings.env."""
    return clean_account(config.get("META_AD_ACCOUNT"))

def rest_owner():
    """The program that unticked campaigns count for: the newest one (latest start date) with none ticked,
    so a new program picks up its campaign on its own and older ones don't count it twice."""
    free = [p for p in every() if not p.get("campaigns")]
    if not free:
        return None
    return max(free, key=lambda p: (p.get("starts_on") or "", p.get("leads_from") or ""))["id"]

def course_start(path=None):
    """This program's start date, or None if it isn't set yet."""
    p = for_path(path)
    if p is not None:
        return p.get("starts_on") or None
    return config.get("COURSE_START", "2026-12-03")

def ads_from(path=None):
    p = for_path(path)
    return (p or {}).get("ads_from") or (p or {}).get("leads_from") or "2026-11-15"

def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:40] or "program"

def _resync(p):
    """Its Meta setup changed: pull again on the next look at Strategic insights."""
    if (DATA / p["db"]).exists():
        try:
            with db.conn(str(DATA / p["db"])) as c:
                c.execute("delete from meta_sync")
        except Exception:
            pass

def save(body):
    """Add a program, or change one (name, dates, Meta campaigns), and optionally make it the current one."""
    d = load()
    name = (body.get("name") or "").strip()
    pid = body.get("id")
    p = next((x for x in d["programs"] if x["id"] == pid), None) if pid else None
    if p is None:
        if not name:
            raise ValueError("Give the program a name")
        pid = slug(name)
        while any(x["id"] == pid for x in d["programs"]):
            pid += "-2"
        today = dt.date.today()
        p = {**FIELDS, "id": pid, "name": name, "db": f"program-{pid}.db", "leads_from": today.isoformat(),
             "ads_from": (today - dt.timedelta(days=14)).isoformat(),
             "batches": [{"name": "Morning", "time": ""}, {"name": "Evening", "time": ""}]}
        d["programs"].append(p)
    if name:
        p["name"] = name
    for k in ("leads_from", "starts_on", "ends_on"):
        if k in body and body[k] is not None:
            v = (body[k] or "").strip()
            if v and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
                raise ValueError(f"{k.replace('_', ' ')} must be a date like 2026-12-17")
            p[k] = v
    for k in ("venue", "pitch", "course"):
        if k in body:
            p[k] = (body[k] or "").strip()[:400]
    if "sheet" in body:  # Google Sheet link: this program's leads live there (swarm/gsheet.py)
        v = (body["sheet"] or "").strip()[:400]
        if v and not re.search(r"/spreadsheets/d/[\w-]+", v):
            raise ValueError("Paste the whole Google Sheet link (it has /spreadsheets/d/ in it)")
        p["sheet"] = v
    if body.get("format") in ("online", "offline"):
        p["format"] = body["format"]
    if "donation" in body:
        v = re.sub(r"[^\d]", "", str(body["donation"] or ""))
        p["donation"] = int(v) if v else None
    if isinstance(body.get("batches"), list):
        p["batches"] = [{"name": str(b.get("name") or "").strip()[:30], "time": str(b.get("time") or "").strip()[:40]}
                        for b in body["batches"] if str(b.get("name") or "").strip()][:6]
    if isinstance(body.get("campaigns"), list):
        camps = [str(x) for x in body["campaigns"] if re.fullmatch(r"\d+", str(x))]
        if sorted(camps) != sorted(p.get("campaigns") or []):
            for o in d["programs"]:  # every program shares the one ad account, so they all split it differently now
                _resync({**o, "db": o.get("db") or KNOWN.get(o["id"], {}).get("db", "")})
        p["campaigns"] = camps
    if body.get("make_current"):
        d["current"] = p["id"]
    _save(d)
    return get(p["id"])

def summary():
    d = load()
    out = []
    for p in every():
        n = 0
        if Path(p["path"]).exists():
            try:
                with db.conn(p["path"]) as c:
                    n = c.execute("select count(*) from leads where state<>'not_lead'").fetchone()[0]
            except Exception:
                n = 0
        out.append({k: p.get(k) for k in FIELDS if k != "ads_from"} | {"id": p["id"], "leads": n})
    return {"programs": out, "current": d.get("current")}

NOT_LEADS = "not_leads.json"

def not_leads():
    """Numbers marked "Not a lead" in any program: Fetch skips them everywhere."""
    f = DATA / NOT_LEADS
    try:
        return set(json.loads(f.read_text())) if f.exists() else set()
    except Exception:
        return set()

def set_not_lead(phone, on=True):
    phone = db.norm_phone(phone)
    if not phone:
        return
    with _lock:
        have = not_leads()
        have = have | {phone} if on else have - {phone}
        DATA.mkdir(parents=True, exist_ok=True)
        (DATA / NOT_LEADS).write_text(json.dumps(sorted(have)))

def elsewhere(phone, pid):
    """This number's lead in the other programs, newest program first: [(program, lead row)]."""
    phone = db.norm_phone(phone)
    found = []
    for p in reversed(every()):
        if p["id"] == pid or not Path(p["path"]).exists():
            continue
        try:
            with db.conn(p["path"]) as c:
                r = c.execute("select * from leads where phone=? and state<>'not_lead'", (phone,)).fetchone()
        except Exception:
            r = None
        if r:
            found.append((p, dict(r)))
    return found

def _day(iso):
    d = dt.date.fromisoformat(iso)
    return d, f"{d:%b} {d.day}"

def dates_text(p):
    """"Dec 17-20", "Dec 30 - Jan 2", or "" when no dates are set."""
    try:
        a, at = _day(p["starts_on"])
    except Exception:
        return ""
    try:
        b, bt = _day(p.get("ends_on"))
    except Exception:
        return at
    return f"{at}-{b.day}" if (a.year, a.month) == (b.year, b.month) else f"{at} - {bt}"

def facts(path=None):
    """Everything the app says about the program on screen (or the one whose database is `path`)."""
    p = for_path(path) or active()
    batches = [b for b in p.get("batches") or [] if b.get("name")]
    don = p.get("donation")
    f = {"name": p["name"], "course": p.get("course") or "Happiness Program", "dates": dates_text(p), "format": p.get("format") or "online", "venue": p.get("venue") or "",
         "donation": don, "donation_text": f"₹{don:,} donation" if don else "", "batches": batches,
         "batch_names": [b["name"] for b in batches] or ["Morning", "Evening"], "pitch": p.get("pitch") or "",
         "days": None}
    try:
        f["days"] = (dt.date.fromisoformat(p["ends_on"]) - dt.date.fromisoformat(p["starts_on"])).days + 1
    except Exception:
        pass
    f["batch_text"] = " or ".join(f"{b['name'].lower()}" + (f" ({b['time']})" if b.get("time") else "") for b in batches)
    where = ("in person" + (f" at {f['venue']}" if f["venue"] else "")) if f["format"] == "offline" else "live online"
    f["where"] = where
    f["summary"] = ", ".join(x for x in [f"Art of Living {f['course']}", f["dates"], where] if x) + ". " + \
        (f"Batches: {f['batch_text']}. " if f["batch_text"] else "") + \
        (f"{f['donation_text'].replace('₹', 'Rs ')}. " if don else "") + f["pitch"]
    return f
