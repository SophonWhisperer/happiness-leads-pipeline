"""Google Sheet sync for programs whose leads live in a Google Sheet (set "Google Sheet" on the program).

For such a program the sheet is the source of truth, because collaborators work there:
  * push_new()  adds leads the sheet hasn't had yet as new rows at the top (newest first, under the header). It never changes a row
                that is already there, so nobody's notes or statuses get overwritten. The first run is the
                one-time export of every lead already in the app; after that it only adds new WhatsApp leads.
  * write_back() when someone changes a lead in the app (logs a call, taps a colour, edits a card), that
                lead's Status, Notes, Name, Batch and Follow-up on cells are updated, so the sheet stays the truth.
  * pull()      reads Status, Notes, Name, Volunteer owner, Batch and Follow-up on back into the app. The sheet always wins.
                A row someone typed into the sheet by hand becomes a lead in the app too.

Columns are found by their header, so collaborators can reorder them or add their own columns.
Auth: a Google service account key (JSON) next to settings.env, shared as Editor on the sheet. See README.
"""
import re, json, time, threading, contextlib, datetime as dt
from pathlib import Path
from . import config, db, programs

ROOT = Path(__file__).resolve().parent.parent
KEY_FILE = "google-service-account.json"
TIMEOUT = 30  # seconds for any one call to Google

# The sheet's columns, left to right, as written when the sheet is empty.
PHONE, NAME, STATUS, NOTES, BATCH, NEXT = "Phone", "Name", "Status", "Notes", "Batch", "Follow-up on"
OWNER = "Volunteer owner"  # who is calling this lead: the app's claim ("I'm calling this")
HEADER = [PHONE, NAME, OWNER, STATUS, NOTES, BATCH, NEXT, "First message", "Ad", "Asked on", "Earlier program", "Added by"]

# Status words in the sheet (a dropdown on the Status column) and the app state each one means.
# (state, verdict); verdict None keeps whatever the lead had.
STATUSES = {
    "To call": ("ready_to_call", None),
    "DNP": ("dnp", None),
    "High Intent": ("follow_up", "purple"),
    "Mid Intent": ("follow_up", "yellow"),
    "Next course high intent": ("follow_up", "blue"),
    "Registered": ("registered", "purple"),
    "Unqualified": ("closed", "low"),
    "Spam": ("spam", "spam"),
    "Closed": ("closed", None),
    "Not a lead": ("not_lead", None),
}
ALIASES = {"new": "To call", "to call": "To call", "dnp": "DNP", "did not pick": "DNP", "no pickup": "DNP",
           "purple": "High Intent", "high": "High Intent", "yellow": "Mid Intent", "mid": "Mid Intent",
           "blue": "Next course high intent", "next course": "Next course high intent",
           "low": "Unqualified", "not interested": "Unqualified", "repeater": "Unqualified"}
TO_CALL = {"new", "screened", "needs_review", "ready_to_call", "calling"}


class SheetError(Exception):
    pass


def sheet_ref(url):
    """(spreadsheet id, tab id or None) from a Google Sheets link, or a bare id."""
    url = (url or "").strip()
    m = re.search(r"/spreadsheets/d/([\w-]+)", url)
    key = m.group(1) if m else (url if re.fullmatch(r"[\w-]{20,}", url) else None)
    g = re.search(r"[#&?]gid=(\d+)", url)
    return key, (int(g.group(1)) if g else None)


def status_of(lead):
    """The Status word the sheet shows for a lead in the app."""
    s, v = lead["state"], lead["verdict"]
    if s == "not_lead":
        return "Not a lead"
    if s == "registered":
        return "Registered"
    if s == "dnp":
        return "DNP"
    if s in TO_CALL:
        return "To call"
    if s == "spam" or v == "spam":
        return "Spam"
    if v in ("low", "repeater"):
        return "Unqualified"
    if s in ("closed", "duplicate"):
        return "Closed"
    return {"purple": "High Intent", "yellow": "Mid Intent", "blue": "Next course high intent"}.get(v, "To call")


def read_status(text):
    t = re.sub(r"\s+", " ", (text or "").strip())
    if not t:
        return None
    for k in STATUSES:
        if k.lower() == t.lower():
            return k
    return ALIASES.get(t.lower())


def key_path():
    return Path(config.get("GOOGLE_SERVICE_ACCOUNT_FILE") or (ROOT / KEY_FILE))


def _open(p):
    """The worksheet for program p (the tab in its link, else the first tab)."""
    key, gid = sheet_ref(p.get("sheet"))
    if not key:
        raise SheetError("This program has no Google Sheet. Paste its link in Programs.")
    f = key_path()
    if not f.exists():
        raise SheetError(f"The Google key file isn't there yet: put it at {f} (README, Google Sheet setup).")
    try:
        import gspread
    except ImportError:
        raise SheetError("Run: pip install -r requirements.txt (gspread is missing).")
    try:
        gc = gspread.service_account(filename=str(f))
        gc.set_timeout(TIMEOUT)  # without this a dropped connection waits forever and the Sync button never comes back
        sh = gc.open_by_key(key)
        return sh.get_worksheet_by_id(gid) if gid is not None else sh.sheet1
    except Exception as e:
        email = ""
        try:
            email = json.loads(f.read_text()).get("client_email", "")
        except Exception:
            pass
        raise SheetError(f"Couldn't open the sheet ({type(e).__name__}: {str(e)[:160]}). "
                         f"Is it shared as Editor with {email or 'the service account email'}?")


# Other headers a sheet may already use for our columns (matched ignoring case, spaces and punctuation).
ALSO = {
    PHONE: ["phone number", "phone no", "ph no", "mobile", "mobile number", "mobile no", "whatsapp", "whatsapp number",
            "whatsapp no", "number", "contact", "contact number", "contact no", "cell"],
    NAME: ["full name", "lead name", "contact name", "whatsapp name", "participant", "participant name"],
    STATUS: ["colour", "color", "grade", "lead status", "call status", "intent"],
    NOTES: ["remarks", "call remarks", "comments", "comment", "note", "call notes"],
    OWNER: ["volunteer", "owner", "volunteer name", "assigned to", "assigned", "caller", "called by", "claimed by", "collaborator"],
    BATCH: ["batch timing", "batch time", "timing", "preferred batch"],
    NEXT: ["follow up", "follow-up", "follow up date", "follow-up date", "next call", "next follow up", "call back on"],
    "First message": ["message", "inquiry", "enquiry", "query"],
    "Asked on": ["date", "inquiry date", "enquiry date", "lead date", "first message date", "asked at"],
}


def _key(h):
    return re.sub(r"[^a-z0-9]", "", (h or "").lower())


def _columns(head):
    """{our column name, lower case: index} for a header row, matching our names first, then the usual alternatives."""
    keys = [_key(h) for h in head]
    cols, used = {}, set()
    for name in HEADER:
        for want in [name] + ALSO.get(name, []):
            i = next((i for i, k in enumerate(keys) if k and k == _key(want) and i not in used), None)
            if i is not None:
                cols[name.lower()] = i
                used.add(i)
                break
    return cols


def _layout(ws, rows):
    """Header row -> {column name: index}. Writes the header on an empty sheet and adds any missing columns at the end."""
    head = [h.strip() for h in (rows[0] if rows else [])]
    while head and not head[-1]:
        head.pop()
    cols = _columns(head)
    missing = [h for h in HEADER if h.lower() not in cols]
    if missing:
        start = len(head)
        head = head + missing
        ws.update(values=[head], range_name="A1")
        cols.update({h.lower(): start + i for i, h in enumerate(missing)})
        if STATUS in missing:
            _dropdown(ws, len(head), cols[STATUS.lower()])
    return cols


def _dropdown(ws, ncols, col):
    """Status column gets a dropdown of the status words (typing something else still works)."""
    try:
        ws.spreadsheet.batch_update({"requests": [{"setDataValidation": {
            "range": {"sheetId": ws.id, "startRowIndex": 1, "endRowIndex": 5000, "startColumnIndex": col, "endColumnIndex": col + 1},
            "rule": {"condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": s} for s in STATUSES]},
                     "showCustomUi": True, "strict": False}}}]})
    except Exception:
        pass


def _cell(row, cols, name):
    i = cols.get(name.lower())
    return (row[i] if i is not None and i < len(row) else "").strip()


def _sheet_phones(rows, cols):
    return {db.norm_phone(_cell(r, cols, PHONE)) for r in rows[1:] if _cell(r, cols, PHONE)}


def _row(lead, cols):
    out = [""] * (max(cols.values()) + 1)
    nxt = (lead["next_action_at"] or "")[:10] if lead["state"] == "follow_up" else ""
    vals = {PHONE: lead["phone"], NAME: lead["name"] or "", STATUS: status_of(lead), NOTES: lead["call_remarks"] or "",
            BATCH: lead["batch"] or "", NEXT: nxt, OWNER: lead.get("claimed_by") or "", "First message": lead["ad_message"] or "", "Ad": lead["ad_ref"] or "",
            "Asked on": (lead["inquiry_at"] or "")[:16].replace("T", " "), "Earlier program": lead["past"] or "",
            "Added by": "app " + dt.datetime.now().strftime("%b %d")}
    for k, v in vals.items():
        i = cols.get(k.lower())
        if i is not None:
            out[i] = str(v)
    return out


def _init(path):
    db.init(path)
    with db.conn(path) as c:
        if "in_sheet" not in {r[1] for r in c.execute("pragma table_info(leads)")}:
            c.execute("alter table leads add column in_sheet text")  # when this lead was first written to the sheet


def push_new(p, ws=None):
    """Add every lead the sheet hasn't had yet (not "Not a lead" ones) as new rows. Never edits existing rows.
    A lead whose row someone deleted from the sheet is not added again."""
    ws = ws or _open(p)
    _init(p["path"])
    rows = ws.get_all_values()
    cols = _layout(ws, rows)
    have = _sheet_phones(rows, cols)
    with db.conn(p["path"]) as c:
        leads = [dict(r) for r in c.execute("select * from leads where in_sheet is null and state<>'not_lead' order by inquiry_at desc")]
        new = [l for l in leads if db.norm_phone(l["phone"]) not in have]
        if new:  # newest leads on top, right under the header; rows already there just move down
            ws.insert_rows([_row(l, cols) for l in new], row=2, value_input_option="RAW")
        stamp = db.now()
        c.executemany("update leads set in_sheet=? where id=?", [(stamp, l["id"]) for l in leads])
    return {"added": len(new), "already_there": len(leads) - len(new)}


def pull(p, ws=None):
    """Sheet -> app. Status, Notes, Name, Batch and Follow-up on from the sheet replace the app's.
    Rows typed into the sheet that the app doesn't know become leads. Blank cells change nothing."""
    ws = ws or _open(p)
    _init(p["path"])
    rows = ws.get_all_values()
    if not rows:
        return {"changed": 0, "added": 0, "unknown_status": []}
    cols = _columns(rows[0])
    if PHONE.lower() not in cols:
        return {"changed": 0, "added": 0, "unknown_status": [],
                "note": "No Phone column in the sheet's first row yet, so nothing was read back."}
    changed, added, odd = 0, 0, []
    for r in rows[1:]:
        phone = db.norm_phone(_cell(r, cols, PHONE))
        if not phone:
            continue
        with db.conn(p["path"]) as c:
            l = c.execute("select * from leads where phone=?", (phone,)).fetchone()
        if l is None:
            lid, _ = db.add_lead(_cell(r, cols, NAME), phone, _cell(r, cols, "First message"), agent="google sheet", path=p["path"])
            with db.conn(p["path"]) as c:
                c.execute("update leads set in_sheet=?, state='ready_to_call' where id=?", (db.now(), lid))
                l = c.execute("select * from leads where id=?", (lid,)).fetchone()
            added += 1
        ch = _apply(p, dict(l), r, cols, odd)
        changed += bool(ch)
    return {"changed": changed, "added": added, "unknown_status": sorted(set(odd))[:10]}


def _apply(p, l, r, cols, odd):
    sets = {}
    for col, field in ((NAME, "name"), (NOTES, "call_remarks"), (BATCH, "batch"), (OWNER, "claimed_by")):
        v = _cell(r, cols, col)
        if v and v != (l[field] or ""):
            sets[field] = v
    if "claimed_by" in sets:
        sets["claimed_at"] = db.now()
    if "name" in sets:
        sets["name_key"] = db.name_key(sets["name"])
    raw = _cell(r, cols, STATUS)
    st = read_status(raw)
    if raw and not st:
        odd.append(raw)
    to = l["state"]
    if st and st != status_of(l):
        to, verdict = STATUSES[st]
        sets["state"] = to
        if verdict:
            sets["verdict"] = sets["human_verdict"] = verdict
        if to in db.TERMINAL:
            sets["next_action_at"] = None
        elif to == "follow_up" and not (l["state"] == "follow_up" and l["next_action_at"]):
            days = config.FOLLOW_UP_DAYS.get(verdict or l["verdict"] or "", 2)
            sets["next_action_at"] = (dt.datetime.now() + dt.timedelta(days=days)).replace(hour=10, minute=0, second=0).isoformat(timespec="seconds")
        elif to in ("ready_to_call", "dnp"):
            sets["next_action_at"] = db.now()
    nxt = _cell(r, cols, NEXT)
    d = _date(nxt)
    if d and to == "follow_up" and (l["next_action_at"] or "")[:10] != d:
        sets["next_action_at"] = d + "T10:00:00"
    if not sets:
        return False
    sets["updated_at"] = db.now()
    with db.conn(p["path"]) as c:
        c.execute("update leads set %s where id=?" % ", ".join(f"{k}=?" for k in sets), (*sets.values(), l["id"]))
        shown = {k: v for k, v in sets.items() if k not in ("name_key", "updated_at", "human_verdict")}
        if "call_remarks" in shown:
            shown["call_remarks"] = "notes from the sheet"
        db.log(c, l["id"], "google sheet", l["state"], sets.get("state", l["state"]), shown)
    if "state" in sets and (sets["state"] == db.NOT_LEAD) != (l["state"] == db.NOT_LEAD):
        programs.set_not_lead(l["phone"], sets["state"] == db.NOT_LEAD)
    return True


def _date(v):
    """A follow-up date typed in the sheet: 2026-12-24, 24/12/2026, 24-12-2026, Dec 24 2026."""
    v = (v or "").strip()
    for f in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%b %d %Y", "%d %b %Y", "%b %d, %Y"):
        try:
            return dt.datetime.strptime(v, f).date().isoformat()
        except ValueError:
            pass
    return None


EDITABLE = (STATUS, NOTES, NAME, BATCH, NEXT, OWNER)


def write_back(p, lead_id):
    """A change made in the app goes to that lead's row (only its Status/Notes/Name/Batch/Follow-up on cells).
    Adds the row if the sheet doesn't have the number. Returns an error text or None."""
    if not p.get("sheet"):
        return None
    try:
        with _held():  # a background read-back can't run halfway through this
            ws = _open(p)
            _init(p["path"])
            with db.conn(p["path"]) as c:
                l = c.execute("select * from leads where id=?", (lead_id,)).fetchone()
            if l is None:
                return None
            l = dict(l)
            rows = ws.get_all_values()
            cols = _layout(ws, rows)
            full = _row(l, cols)
            at = next((i for i, r in enumerate(rows[1:], start=2) if db.norm_phone(_cell(r, cols, PHONE)) == db.norm_phone(l["phone"])), None)
            if at is None:
                ws.insert_rows([full], row=2, value_input_option="RAW")
            else:
                ws.batch_update([{"range": _a1(at, cols[h.lower()]), "values": [[full[cols[h.lower()]]]]} for h in EDITABLE],
                                value_input_option="RAW")
            with db.conn(p["path"]) as c:
                c.execute("update leads set in_sheet=coalesce(in_sheet, ?) where id=?", (db.now(), lead_id))
            LAST.setdefault(p["id"], {"at": 0, "error": None, "result": None})["at"] = time.time()
            return None
    except Exception as e:
        return str(e)


def _a1(row, col):
    s, n = "", col + 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return f"{s}{row}"


# Reading back on every screen refresh, at most once a minute per program, in the background.
LAST = {}
_busy = threading.Lock()


@contextlib.contextmanager
def _held(wait=TIMEOUT * 3):
    """The sheet lock, or a clear error instead of waiting forever behind a stuck read-back."""
    if not _busy.acquire(timeout=wait):
        raise SheetError("The app is still reading the Google Sheet from a minute ago. Try again in a minute.")
    try:
        yield
    finally:
        _busy.release()


def pull_soon(p, every=60):
    if not p.get("sheet"):
        return None
    st = LAST.setdefault(p["id"], {"at": 0, "error": None, "result": None})
    if time.time() - st["at"] >= every and _busy.acquire(blocking=False):
        st["at"] = time.time()

        def run():
            try:
                st["result"], st["error"] = pull(p), None
            except Exception as e:
                st["error"] = str(e)
            finally:
                _busy.release()
        threading.Thread(target=run, daemon=True).start()
    return st


def sync(p):
    """The "Sync to Google Sheet" button: sheet -> app first (the sheet wins), then new leads -> sheet."""
    with _held():
        ws = _open(p)
        got = pull(p, ws)
        sent = push_new(p, ws)
    LAST[p["id"]] = {"at": time.time(), "error": None, "result": got}
    return {"pulled": got, "pushed": sent}
