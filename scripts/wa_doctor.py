"""Why does Fetch find 0 leads? Prints counts only: no names, numbers or messages.
Usage: python scripts/wa_doctor.py"""
import sys, glob, os, sqlite3, datetime as dt
from collections import Counter
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from swarm import wa_desktop as w

print("WhatsApp files on this Mac:")
for pat in w.CANDIDATES:
    for h in sorted(set(glob.glob(os.path.expanduser(pat)))):
        print("  ", h.replace(os.path.expanduser("~"), "~"), f"{os.path.getsize(h)//1024} KB",
              "modified", dt.datetime.fromtimestamp(os.path.getmtime(h)).strftime("%b %d %H:%M"))
from swarm import config
store = w.find_store(config.get("WA_STORE"))
print("Fetch uses:", str(store).replace(os.path.expanduser("~"), "~"))
snap = w._copy(store)
c = sqlite3.connect(snap)
tables = [r[0] for r in c.execute("select name from sqlite_master where type='table'")]
print("Tables with chats/messages:", [t for t in tables if "CHAT" in t or "MESSAGE" in t][:12])
cols = lambda t: [r[1] for r in c.execute(f"pragma table_info({t})")]
if "ZWACHATSESSION" in tables:
    print("chat columns:", [x for x in cols("ZWACHATSESSION") if x.startswith("Z")][:25])
    print("chats:", c.execute("select count(*) from ZWACHATSESSION").fetchone()[0])
    print("chat id kinds:", Counter((j or "").split("@")[-1] for (j,) in c.execute("select ZCONTACTJID from ZWACHATSESSION")).most_common(8))
if "ZWAMESSAGE" in tables:
    print("message columns:", [x for x in cols("ZWAMESSAGE") if x.startswith("Z")][:30])
    n, lo, hi = c.execute("select count(*), min(ZMESSAGEDATE), max(ZMESSAGEDATE) from ZWAMESSAGE").fetchone()
    print("messages:", n, "| oldest:", w.to_dt(lo) if lo else None, "| newest:", w.to_dt(hi) if hi else None)
    since = (dt.datetime(2026, 11, 15) - w.APPLE_EPOCH).total_seconds()
    rows = c.execute("""select s.ZCONTACTJID, (select ZISFROMME from ZWAMESSAGE m where m.ZCHATSESSION=s.Z_PK
                        order by ZMESSAGEDATE limit 1), (select min(ZMESSAGEDATE) from ZWAMESSAGE m where m.ZCHATSESSION=s.Z_PK)
                        from ZWACHATSESSION s""").fetchall()
    recent = [r for r in rows if r[2] and r[2] > since]
    print("chats started after Nov 15:", len(recent), "| first msg from them:", sum(1 for r in recent if r[1] == 0),
          "| by kind:", Counter((r[0] or "").split("@")[-1] for r in recent).most_common(5))
if "ZWAMESSAGEDATAITEM" in tables:
    print("data item columns:", [x for x in cols("ZWAMESSAGEDATAITEM") if x.startswith("Z")][:30])
    found_ads = sum(1 for f in w.new_inquiries(dt.datetime(2026, 11, 15).astimezone(), config.get("WA_STORE")) if f.get("ad_ref"))
    print("new chats that carry an ad preview:", found_ads)
print("other WhatsApp data files:", [f.name for f in Path(store).parent.glob("*.sqlite")])
m, where = w.lid_map(store)
print("privacy id -> phone lookup:", where or "NOT FOUND", "| ids resolved:", len(m))
print("name columns in WhatsApp's files (table.column: real names / phone-like):")
for f in sorted(Path(store).parent.glob("*.sqlite")):
    try:
        sn = w._copy(f); cc = sqlite3.connect(sn)
        for (t,) in cc.execute("select name from sqlite_master where type='table'"):
            for col in [r[1] for r in cc.execute(f'pragma table_info("{t}")') if "NAME" in r[1].upper()]:
                vals = [v for (v,) in cc.execute(f'select "{col}" from "{t}" limit 20000') if isinstance(v, str) and v.strip()]
                if vals:
                    print(f"   {f.name}:{t}.{col}: {sum(1 for v in vals if w.real_name(v))} / {sum(1 for v in vals if not w.real_name(v))}")
        cc.close()
    except Exception as e:
        print("   ", f.name, "unreadable:", type(e).__name__)
names = w.name_map(store)
print("names found in WhatsApp's files:", len(names))
found = w.new_inquiries(dt.datetime(2026, 11, 15).astimezone(), config.get("WA_STORE"))
print("fetch would see:", len(found), "chats |", sum(1 for f in found if f["phone"]), "with phone numbers |",
      sum(1 for f in found if f["name"]), "with names")
print("\nPaste everything above to Claude.")
