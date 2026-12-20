"""One-time export: every lead a program has in the app goes into its Google Sheet as new rows.

    python scripts/sheet_export.py "OMBW Dec 31 - Jan 3"      (program name or id; default: the program the app opens on)

Safe to run again: a number already in the sheet is skipped, and existing rows are never changed.
After this, the app's "Sync to Google Sheet" button adds new WhatsApp leads and reads the sheet back.
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from swarm import programs, gsheet

want = " ".join(sys.argv[1:]).strip().lower()
p = next((x for x in programs.every() if want in (x["id"].lower(), x["name"].lower())), None) if want else programs.current()
if not p:
    sys.exit("No program called %r. Programs: %s" % (want, ", ".join(x["name"] for x in programs.every())))
if not p.get("sheet"):
    sys.exit(f"{p['name']} has no Google Sheet yet: open the app, Programs, paste the sheet link, Save.")
try:
    r = gsheet.push_new(p)
except gsheet.SheetError as e:
    sys.exit(str(e))
print(f"{p['name']}: {r['added']} leads added to the sheet, {r['already_there']} were already there.")
