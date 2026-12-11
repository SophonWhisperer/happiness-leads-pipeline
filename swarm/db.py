"""Single source of truth: one leads table, one append-only events log, and a strict state machine.

Every agent reads and writes leads only through move(), so an illegal jump (say, calling a
lead marked spam) raises instead of silently happening, and every change is replayable.
"""
import sqlite3, json, re, threading, datetime as dt
from pathlib import Path
from . import config

# Colour codes from the READ ME tab: purple = "Will do", yellow = "Okay"/"Okay-Okay",
# blue = interested but another date, green = registered.
TRANSITIONS = {
    "new":           {"screened", "spam", "duplicate", "needs_review"},
    "needs_review":  {"screened", "spam"},                 # human taps one
    "screened":      {"ready_to_call", "repeater", "spam"},
    "ready_to_call": {"calling"},
    "calling":       {"graded", "dnp"},
    "dnp":           {"calling", "closed"},                # retry, or give up after N tries + nudge
    "graded":        {"purple", "yellow", "blue", "low", "spam", "repeater"},
    "purple":        {"follow_up", "registered"},
    "yellow":        {"follow_up", "closed"},
    "blue":          {"follow_up", "closed"},              # re-offer the date they asked for
    "follow_up":     {"calling", "registered", "closed", "purple", "yellow", "blue"},
    "low":           {"closed"},
    "repeater":      {"closed", "follow_up"},              # past participants: send follow-up info
}
STATES = sorted(set(TRANSITIONS) | {s for v in TRANSITIONS.values() for s in v} | {"not_lead"})
TERMINAL = {"spam", "duplicate", "registered", "closed", "not_lead"}
NOT_LEAD = "not_lead"  # a friend or a wrong number: never an inquiry, so it's left out of every count

SCHEMA = """
create table if not exists leads(
  id integer primary key, name text, phone text unique, name_key text,
  state text not null default 'new', verdict text, reason text, call_remarks text, batch text,
  inquiry_at text, ad_message text, ad_id text, consent integer default 0,
  attempts integer default 0, next_action_at text, transcript text,
  human_verdict text, created_at text, updated_at text);
create table if not exists events(
  id integer primary key, lead_id integer, at text, agent text,
  from_state text, to_state text, detail text);
create index if not exists ix_state on leads(state, next_action_at);
"""

CLOCK = None  # replay sets a simulated clock so days of follow-ups run in seconds
ACTIVE = threading.local()  # the program a request is about (set by programs.use); conn() opens its database

def now_dt():
    return CLOCK or dt.datetime.now()

def now():
    return now_dt().isoformat(timespec="seconds")

def conn(path=None):
    path = path or getattr(ACTIVE, "path", None) or config.DB_PATH
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    return c

def init(path=None):
    with conn(path) as c:
        c.executescript(SCHEMA)
        if "ad_ref" not in {r[1] for r in c.execute("pragma table_info(leads)")}:
            c.execute("alter table leads add column ad_ref text")  # ad preview text from WhatsApp
        cols = {r[1] for r in c.execute("pragma table_info(leads)")}
        for col in ("claimed_by", "claimed_at"):  # who's calling this lead, when several people share the app
            if col not in cols:
                c.execute(f"alter table leads add column {col} text")
        if "past" not in {r[1] for r in c.execute("pragma table_info(leads)")}:
            c.execute("alter table leads add column past text")  # what happened when they asked about an earlier program

def norm_phone(p):
    if str(p or "").startswith("lid:"):  # WhatsApp privacy id when the number couldn't be found
        return p
    d = re.sub(r"\D", "", p or "")
    return d[-10:] if len(d) >= 10 else d

def name_key(name):
    """Catches lead 98 vs 94: same WhatsApp name, different phone."""
    k = re.sub(r"[^a-z0-9]", "", (name or "").lower())
    return k if len(k) >= 6 else None  # short names like "B" or "Dy" are too common to match on

def log(c, lead_id, agent, frm, to, detail=None):
    c.execute("insert into events(lead_id,at,agent,from_state,to_state,detail) values(?,?,?,?,?,?)",
              (lead_id, now(), agent, frm, to, json.dumps(detail, ensure_ascii=False) if detail else None))

def add_lead(name, phone, ad_message="", ad_id=None, inquiry_at=None, agent="intake", path=None):
    """Insert a lead, or return the existing id if this phone was seen before (idempotent)."""
    phone = norm_phone(phone)
    with conn(path) as c:
        row = c.execute("select id from leads where phone=?", (phone,)).fetchone()
        if row:
            c.execute("update leads set ad_message=trim(coalesce(ad_message,'')||' / '||?), updated_at=? where id=?",
                      (ad_message, now(), row["id"]))
            return row["id"], False
        cur = c.execute(
            "insert into leads(name,phone,name_key,ad_message,ad_id,inquiry_at,created_at,updated_at,next_action_at)"
            " values(?,?,?,?,?,?,?,?,?)",
            (name, phone, name_key(name), ad_message, ad_id, inquiry_at or now(), now(), now(), now()))
        log(c, cur.lastrowid, agent, None, "new", {"ad_message": ad_message, "ad_id": ad_id})
        return cur.lastrowid, True

def get(lead_id, path=None):
    with conn(path) as c:
        return c.execute("select * from leads where id=?", (lead_id,)).fetchone()

def move(lead_id, to_state, agent, detail=None, path=None, **fields):
    with conn(path) as c:
        cur = c.execute("select state from leads where id=?", (lead_id,)).fetchone()["state"]
        if to_state not in TRANSITIONS.get(cur, set()):
            raise ValueError(f"lead {lead_id}: illegal transition {cur} -> {to_state} by {agent}")
        fields["updated_at"] = now()
        sets = ", ".join(["state=?"] + [f"{k}=?" for k in fields])
        # Compare-and-set on the old state: two workers can't both move the same lead.
        n = c.execute(f"update leads set {sets} where id=? and state=?",
                      (to_state, *fields.values(), lead_id, cur)).rowcount
        if n == 0:
            raise ValueError(f"lead {lead_id}: state changed under {agent}")
        log(c, lead_id, agent, cur, to_state, detail)
        return cur

def dnp_retry_at():
    """When a lead that didn't pick up comes back onto the calling list."""
    return (now_dt() + dt.timedelta(hours=config.DNP_RETRY_HOURS)).isoformat(timespec="seconds")

def due(states, path=None, at=None):
    at = at or now()
    q = ",".join("?" * len(states))
    with conn(path) as c:
        return c.execute(f"select * from leads where state in ({q}) and next_action_at is not null and next_action_at<=?"
                         " order by inquiry_at", (*states, at)).fetchall()

def possible_duplicate(lead, path=None):
    if not lead["name_key"]:
        return None
    with conn(path) as c:
        r = c.execute("select id from leads where name_key=? and id<>? and id<? limit 1",
                      (lead["name_key"], lead["id"], lead["id"])).fetchone()
        return r["id"] if r else None

# Imported leads get next_action_at = NULL, which due() never returns: history is shown, not re-worked.
# Final state for a past lead, from Aparna's sheet colour. Imported history skips the state
# machine (it already happened) but is still logged, so the audit trail says where it came from.
GOLD_TO_STATE = {"registered": "registered", "purple": "follow_up", "yellow": "follow_up",
                 "blue": "follow_up", "dnp": "dnp", "unqualified": "closed"}

def import_lead(l, path=None):
    phone = norm_phone(l["phone"])
    state = GOLD_TO_STATE[l["gold"]]
    verdict = {"registered": "purple", "unqualified": "low"}.get(l["gold"], l["gold"])
    r = (l["remarks"] or "").lower()
    if l["gold"] == "unqualified":
        verdict = "spam" if ("spam" in r or "invalid" in r or "duplicate" in r) else \
                  "repeater" if ("repeater" in r or "done the program" in r) else "low"
    with conn(path) as c:
        if c.execute("select 1 from leads where phone=?", (phone,)).fetchone():
            return None
        cur = c.execute(
            "insert into leads(name,phone,name_key,state,verdict,call_remarks,batch,inquiry_at,ad_message,"
            "consent,attempts,human_verdict,created_at,updated_at,next_action_at) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (l["name"], phone, name_key(l["name"]), state, verdict, l["remarks"], l["batch"], l["inquiry_at"],
             l["ad_message"], 1, max(1, l.get("dnp_tries", 0)), l["gold"], now(), now(), None))
        log(c, cur.lastrowid, "import", None, state, {"from": "Leads sheet", "sno": l["sno"], "colour": l["gold"]})
        return cur.lastrowid
