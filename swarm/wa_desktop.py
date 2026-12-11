"""Fetch new inquiries from the WhatsApp (Business) desktop app on this Mac.

The Mac app keeps a synced copy of your chats in a local SQLite file. We copy that file and read
it; nothing is sent, and WhatsApp itself is never touched. A "new lead" is a one-to-one chat whose
first message came from the other person, after the last fetch.

macOS may ask "Terminal would like to access data from other apps" the first time: click Allow.
"""
import glob, os, re, shutil, sqlite3, tempfile, datetime as dt
from pathlib import Path

APPLE_EPOCH = dt.datetime(2001, 1, 1)
CANDIDATES = [  # Business app first: that's the number the ads point to
    "~/Library/Group Containers/group.net.whatsapp.WhatsAppSMB.shared/ChatStorage.sqlite",
    "~/Library/Group Containers/group.net.whatsapp.WhatsApp.shared/ChatStorage.sqlite",
    "~/Library/Group Containers/*whatsapp*/ChatStorage.sqlite",
]

class FetchError(Exception):
    pass

def find_store(override=None):
    if override:
        return Path(override).expanduser()
    for pat in CANDIDATES:
        hits = sorted(glob.glob(os.path.expanduser(pat)))
        if hits:
            return Path(hits[0])
    raise FetchError("Couldn't find WhatsApp on this Mac. Install WhatsApp Business from the App Store, "
                     "link it to your ad number, and let it finish syncing.")

def _copy(store):
    """Copy the database and its write-ahead log so we read a consistent snapshot without locking WhatsApp."""
    tmp = Path(tempfile.mkdtemp(prefix="wa-"))
    try:
        for suffix in ("", "-wal", "-shm"):
            src = Path(str(store) + suffix)
            if src.exists():
                shutil.copy2(src, tmp / (store.name + suffix))
    except PermissionError:
        raise FetchError("macOS blocked access to WhatsApp's data. Open System Settings → Privacy & Security → "
                         "Full Disk Access, turn on Terminal, then restart run.sh.")
    return tmp / store.name

PHONE_RE = re.compile(r"^\+?(\d{10,15})(@s\.whatsapp\.net)?$")

def _phone_of(v):
    m = PHONE_RE.match(str(v or "").strip())
    return m.group(1) if m else None

def lid_map(store):
    """Newer WhatsApp keys chats by a privacy id ("123...@lid") instead of the phone number.
    The phone number still sits in another table (or another .sqlite file in the same folder).
    We look for any table that has a column of "@lid" values next to a column of phone numbers,
    and build lid -> phone from it. Returns ({lid: phone}, where_it_was_found)."""
    best, where = {}, None
    for f in sorted(Path(store).parent.glob("*.sqlite")):
        try:
            snap = _copy(f)
        except FetchError:
            continue
        try:
            c = sqlite3.connect(snap)
            for (t,) in c.execute("select name from sqlite_master where type='table'"):
                cols = [r[1] for r in c.execute(f'pragma table_info("{t}")')]
                text_cols = [x for x in cols if x not in ("Z_PK", "Z_ENT", "Z_OPT")]
                if len(text_cols) < 2:
                    continue
                rows = c.execute(f'select {",".join(chr(34)+x+chr(34) for x in text_cols)} from "{t}" limit 20000').fetchall()
                lid_cols = [i for i, x in enumerate(text_cols) if sum(1 for r in rows if str(r[i] or "").endswith("@lid")) >= 3]
                ph_cols = [i for i, x in enumerate(text_cols) if sum(1 for r in rows if _phone_of(r[i])) >= 3]
                for li in lid_cols:
                    for pi in ph_cols:
                        m = {r[li]: _phone_of(r[pi]) for r in rows if str(r[li] or "").endswith("@lid") and _phone_of(r[pi])}
                        if len(m) > len(best):
                            best, where = m, f"{f.name}:{t}.{text_cols[li]}->{text_cols[pi]}"
            c.close()
        except sqlite3.Error:
            pass
        finally:
            shutil.rmtree(snap.parent, ignore_errors=True)
    return best, where

def real_name(n):
    """WhatsApp shows unsaved contacts as their number ("+91 76196 67590"); that isn't a name."""
    n = (n or "").strip().strip("\u202a\u202c\u200e\u200f").strip()
    return n if n and len(re.sub(r"\D", "", n)) < 7 else ""

# Where WhatsApp keeps names, best first: your saved contact name, then the name people set on
# their own profile (also stamped on each message they send), then the chat's own title.
NAME_SOURCES = [("ZWAADDRESSBOOKCONTACT", "ZFULLNAME"), ("ZWAPROFILEPUSHNAME", "ZPUSHNAME"),
                ("ZWAMESSAGE", "ZPUSHNAME"), ("ZWACHATSESSION", "ZPARTNERNAME")]

def name_map(store):
    """{id: name} for every WhatsApp id (…@lid, …@s.whatsapp.net) and bare phone number we can name."""
    found = {src: {} for src in NAME_SOURCES}
    for f in sorted(Path(store).parent.glob("*.sqlite")):
        try:
            snap = _copy(f)
        except FetchError:
            continue
        try:
            c = sqlite3.connect(snap)
            tables = {t for (t,) in c.execute("select name from sqlite_master where type='table'")}
            for t, nc in NAME_SOURCES:
                if t not in tables:
                    continue
                cols = [r[1] for r in c.execute(f'pragma table_info("{t}")')]
                if nc not in cols:
                    continue
                where = " where ZISFROMME=0" if t == "ZWAMESSAGE" and "ZISFROMME" in cols else ""
                rows = c.execute(f'select * from "{t}"{where} limit 200000').fetchall()
                idx = {x: i for i, x in enumerate(cols)}
                id_cols = [x for x in cols if x != nc and sum(
                    1 for r in rows[:500] if str(r[idx[x]] or "").endswith(("@lid", "@s.whatsapp.net")) or _phone_of(r[idx[x]])) >= 3]
                for r in rows:
                    nm = real_name(r[idx[nc]]) if isinstance(r[idx[nc]], str) else ""
                    if not nm:
                        continue
                    for ic in id_cols:
                        key = r[idx[ic]]
                        if not key:
                            continue
                        found[(t, nc)].setdefault(str(key), nm)
                        if _phone_of(key):
                            found[(t, nc)].setdefault(_phone_of(key), nm)
            c.close()
        except sqlite3.Error:
            pass
        finally:
            shutil.rmtree(snap.parent, ignore_errors=True)
    names = {}
    for src in reversed(NAME_SOURCES):  # later (better) sources overwrite earlier ones
        names.update(found[src])
    return names

def _strings(blob, min_len=4):
    """Readable text runs inside a binary blob (WhatsApp keeps the ad card as a small binary record)."""
    if blob is None:
        return []
    if isinstance(blob, str):
        return [blob]
    text = bytes(blob).decode("utf-8", "ignore")
    return [s.strip() for s in re.split(r"[\x00-\x1f\x7f]+", text) if len(s.strip()) >= min_len]

def _card(c, table, message_pk, want):
    try:
        cols = [r[1] for r in c.execute(f"pragma table_info({table})")]
    except sqlite3.Error:
        return []
    want = [x for x in want if x in cols]
    if "ZMESSAGE" not in cols or not want:
        return []
    out = []
    for r in c.execute(f"select {','.join(want)} from {table} where ZMESSAGE=?", (message_pk,)).fetchall():
        for v in r:
            out += _strings(v)
    return out

def ad_context(c, message_pks):
    """Click-to-WhatsApp chats open with the ad card (headline, text, link to the ad). WhatsApp keeps it with
    the chat's first messages: as a media item's metadata (newer app) or a data item (older). Returns its text, or None."""
    if isinstance(message_pks, int):
        message_pks = [message_pks]
    parts = []
    for pk in message_pks:
        parts += _card(c, "ZWAMEDIAITEM", pk, ("ZMETADATA", "ZMEDIAURL", "ZTITLE", "ZAUTHORNAME"))
        parts += _card(c, "ZWAMESSAGEDATAITEM", pk, ("ZTITLE", "ZSUMMARY", "ZMATCHEDTEXT", "ZCONTENT1", "ZCONTENT2"))
        if parts:
            break
    seen = []
    for p in parts:
        if p not in seen:
            seen.append(p)
    return " | ".join(seen)[:2000] or None

def to_dt(apple_seconds):
    # Stored in UTC seconds since 2001-01-01; shown in the Mac's local time.
    utc = APPLE_EPOCH + dt.timedelta(seconds=float(apple_seconds or 0))
    return utc.replace(tzinfo=dt.timezone.utc).astimezone().replace(tzinfo=None)

def new_inquiries(since, store_path=None, first_hour_msgs=3, floor=None):
    """Return [{name, phone, message, at}] for chats started by the other person after `since`.
    With `floor` (earlier than since): also chats they started after `floor` and wrote in again after
    `since`, so someone who first messaged a day before a program's start date and follows up isn't missed."""
    store = find_store(store_path)
    lids, _ = lid_map(store)
    names = name_map(store)
    snap = _copy(store)
    c = sqlite3.connect(snap)
    c.row_factory = sqlite3.Row
    try:
        cols = {r[1] for r in c.execute("pragma table_info(ZWAMESSAGE)")}
        if not {"ZCHATSESSION", "ZISFROMME", "ZTEXT", "ZMESSAGEDATE"} <= cols:
            raise FetchError("This WhatsApp version stores chats differently; send the error to Claude to adapt the fetcher.")
        secs = lambda t: (t.astimezone(dt.timezone.utc).replace(tzinfo=None) - APPLE_EPOCH).total_seconds()
        since_s = secs(since)
        floor_s = min(secs(floor), since_s) if floor else since_s
        chats = c.execute("""
            select s.Z_PK id, s.ZCONTACTJID jid, s.ZPARTNERNAME name,
                   min(m.ZMESSAGEDATE) first_at, max(case when m.ZISFROMME=0 then m.ZMESSAGEDATE end) last_them
            from ZWACHATSESSION s join ZWAMESSAGE m on m.ZCHATSESSION = s.Z_PK
            where (s.ZCONTACTJID like '%@s.whatsapp.net' or s.ZCONTACTJID like '%@lid')
            group by s.Z_PK having first_at > ? and (first_at > ? or last_them > ?)""", (floor_s, since_s, since_s)).fetchall()
        out = []
        for ch in chats:
            msgs = c.execute("""select Z_PK pk, ZISFROMME me, ZTEXT text, ZMESSAGEDATE at from ZWAMESSAGE
                                where ZCHATSESSION=? order by ZMESSAGEDATE limit 20""", (ch["id"],)).fetchall()
            if not msgs or msgs[0]["me"]:
                continue  # you started this chat, so it isn't an ad inquiry
            first = msgs[0]["at"]
            texts = [m["text"].strip() for m in msgs
                     if not m["me"] and m["text"] and m["at"] - first < 3600][:first_hour_msgs]
            ad_ref = ad_context(c, [m["pk"] for m in msgs[:3]])
            jid = ch["jid"]
            phone = lids.get(jid) if jid.endswith("@lid") else jid.split("@")[0]
            name = real_name(ch["name"]) or names.get(jid) or names.get(jid.split("@")[0]) or (names.get(phone) if phone else None) or ""
            out.append({"name": name, "phone": phone or "", "lid": jid if jid.endswith("@lid") else None,
                        "message": " / ".join(texts), "ad_ref": ad_ref, "at": to_dt(first).isoformat(timespec="minutes"),
                        "early": first <= since_s})  # started before `since`, counted because they wrote again
        return sorted(out, key=lambda x: x["at"])
    finally:
        c.close()
        shutil.rmtree(snap.parent, ignore_errors=True)
