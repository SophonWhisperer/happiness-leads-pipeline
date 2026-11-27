"""Fetch new inquiries from the WhatsApp (Business) desktop app on this Mac.

The Mac app keeps a synced copy of your chats in a local SQLite file. We copy that file and read
it; nothing is sent, and WhatsApp itself is never touched. A "new lead" is a one-to-one chat whose
first message came from the other person, after the last fetch.

macOS may ask "Terminal would like to access data from other apps" the first time: click Allow.
"""
import glob, os, shutil, sqlite3, tempfile, datetime as dt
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

def to_dt(apple_seconds):
    # Stored in UTC seconds since 2001-01-01; shown in the Mac's local time.
    utc = APPLE_EPOCH + dt.timedelta(seconds=float(apple_seconds or 0))
    return utc.replace(tzinfo=dt.timezone.utc).astimezone().replace(tzinfo=None)

def new_inquiries(since, store_path=None, first_hour_msgs=3):
    """Return [{name, phone, message, at}] for chats started by the other person after `since`."""
    snap = _copy(find_store(store_path))
    c = sqlite3.connect(snap)
    c.row_factory = sqlite3.Row
    try:
        cols = {r[1] for r in c.execute("pragma table_info(ZWAMESSAGE)")}
        if not {"ZCHATSESSION", "ZISFROMME", "ZTEXT", "ZMESSAGEDATE"} <= cols:
            raise FetchError("This WhatsApp version stores chats differently; send the error to Claude to adapt the fetcher.")
        since_s = (since.astimezone(dt.timezone.utc).replace(tzinfo=None) - APPLE_EPOCH).total_seconds()
        chats = c.execute("""
            select s.Z_PK id, s.ZCONTACTJID jid, s.ZPARTNERNAME name,
                   min(m.ZMESSAGEDATE) first_at
            from ZWACHATSESSION s join ZWAMESSAGE m on m.ZCHATSESSION = s.Z_PK
            where s.ZCONTACTJID like '%@s.whatsapp.net'
            group by s.Z_PK having first_at > ?""", (since_s,)).fetchall()
        out = []
        for ch in chats:
            msgs = c.execute("""select ZISFROMME me, ZTEXT text, ZMESSAGEDATE at from ZWAMESSAGE
                                where ZCHATSESSION=? order by ZMESSAGEDATE limit 20""", (ch["id"],)).fetchall()
            if not msgs or msgs[0]["me"]:
                continue  # you started this chat, so it isn't an ad inquiry
            first = msgs[0]["at"]
            texts = [m["text"].strip() for m in msgs
                     if not m["me"] and m["text"] and m["at"] - first < 3600][:first_hour_msgs]
            out.append({"name": ch["name"] or "", "phone": ch["jid"].split("@")[0],
                        "message": " / ".join(texts), "at": to_dt(first).isoformat(timespec="minutes")})
        return sorted(out, key=lambda x: x["at"])
    finally:
        c.close()
        shutil.rmtree(snap.parent, ignore_errors=True)
