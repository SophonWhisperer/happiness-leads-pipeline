"""Programs: each course you run leads for (OMBW Dec 3-6, the Dec 17-20 Offline program, ...).

Every program keeps its own leads database, so its Calls list, All leads board, numbers and
Strategic insights start fresh. A program also has its own Meta ad account and start date.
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

def _defaults():
    # Everything before programs existed belongs to OMBW Dec 3-6 and stays in data/leads.db.
    return {"current": "offline-dec-17-20", "programs": [
        {"id": "ombw-dec-3-6", "name": "OMBW Dec 3-6", "db": "leads.db",
         "ad_account": (config.get("META_AD_ACCOUNT") or "").replace("act_", "").strip(),
         "leads_from": config.get("FETCH_SINCE", "2026-11-15")[:10], "ads_from": "2026-11-15", "starts_on": config.get("COURSE_START", "2026-12-03")},
        {"id": "offline-dec-17-20", "name": "Dec 17-20 Offline program", "db": "program-offline-dec-17-20.db",
         "ad_account": "", "leads_from": "2026-12-11", "ads_from": "2026-12-01", "starts_on": "2026-12-17"},
    ]}

def load():
    """The saved list, or the two starting programs until something is changed (only then is the file written)."""
    with _lock:
        return json.loads(FILE.read_text()) if FILE.exists() else _defaults()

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

@contextlib.contextmanager
def using(pid):
    before_pid, before_path = getattr(_local, "pid", None), getattr(db.ACTIVE, "path", None)
    try:
        yield use(pid)
    finally:
        _local.pid, db.ACTIVE.path = before_pid, before_path

def ad_account(path=None):
    p = for_path(path)
    if p is not None:
        return (p.get("ad_account") or "").replace("act_", "").strip()
    return (config.get("META_AD_ACCOUNT") or "").replace("act_", "").strip()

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

def save(body):
    """Add a program, or change one (name, dates, Meta ad account), and optionally make it the current one."""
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
        p = {"id": pid, "name": name, "db": f"program-{pid}.db", "ad_account": "", "leads_from": today.isoformat(),
             "ads_from": (today - dt.timedelta(days=14)).isoformat(), "starts_on": ""}
        d["programs"].append(p)
    if name:
        p["name"] = name
    for k in ("leads_from", "starts_on"):
        if k in body and body[k] is not None:
            v = (body[k] or "").strip()
            if v and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
                raise ValueError(f"{k.replace('_', ' ')} must be a date like 2026-12-17")
            p[k] = v
    if "ad_account" in body:
        v = re.sub(r"\D", "", (body["ad_account"] or "").replace("act_", ""))
        if v != p.get("ad_account") and (DATA / p["db"]).exists():
            try:  # a different ad account: pull from Meta again on the next look at Strategic insights
                with db.conn(str(DATA / p["db"])) as c:
                    c.execute("delete from meta_sync")
            except Exception:
                pass
        p["ad_account"] = v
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
                    n = c.execute("select count(*) from leads").fetchone()[0]
            except Exception:
                n = 0
        out.append({k: p.get(k) for k in ("id", "name", "ad_account", "leads_from", "starts_on")} | {"leads": n})
    return {"programs": out, "current": d.get("current")}

def elsewhere(phone, pid):
    """This number's lead in the other programs, newest program first: [(program, lead row)]."""
    phone = db.norm_phone(phone)
    found = []
    for p in reversed(every()):
        if p["id"] == pid or not Path(p["path"]).exists():
            continue
        try:
            with db.conn(p["path"]) as c:
                r = c.execute("select * from leads where phone=?", (phone,)).fetchone()
        except Exception:
            r = None
        if r:
            found.append((p, dict(r)))
    return found
