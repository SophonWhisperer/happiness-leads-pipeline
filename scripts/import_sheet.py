"""Turn an .xlsx export of the call sheet into data/past_leads.json, with a gold label per lead.

The gold label is the cell colour, not the remark prefix: the colour is what Aparna updates after
follow-ups (e.g. a "Will do" that later went quiet is yellow), so it is the truer outcome.
Usage: python scripts/import_sheet.py path/to/sheet.xlsx
"""
import sys, json, re, datetime as dt
from pathlib import Path
import openpyxl

COLOURS = {"FFB4A7D6": "purple", "FFFFE599": "yellow", "FF93C47D": "registered",
           "FF9FC5E8": "blue", "FFCFE2F3": "blue", "FF6FA8DC": "blue"}

def gold(verdict, fill, remarks):
    if verdict == "DNP":
        return "dnp"
    if verdict == "Unqualified":
        return "unqualified"
    if fill in COLOURS:
        return COLOURS[fill]
    r = (remarks or "").lower()
    return "purple" if r.startswith("will do") else "yellow"

def main(path, out="data/past_leads.json"):
    ws = openpyxl.load_workbook(path)["Leads"]
    rows, prev = [], dt.datetime(2026, 11, 15, 9)
    for r in reversed(list(ws.iter_rows(min_row=2))):  # sheet is newest-first
        if r[0].value is None:
            continue
        sno, name, phone, verdict, remarks, batch, when, msg = [c.value for c in r[:8]]
        if when is None:
            when = prev  # a few rows have no timestamp; assume just after the previous one
        elif not isinstance(when, dt.datetime):
            when = dt.datetime.strptime(str(when).strip(), "%d %b %Y, %H:%M")
        prev = when
        rows.append({"sno": int(sno), "name": name or "", "phone": str(phone), "verdict": verdict,
                     "remarks": (remarks or "").strip(), "batch": (batch or "").strip().title(),
                     "inquiry_at": when.isoformat(timespec="minutes"), "ad_message": (msg or "").strip(),
                     "gold": gold(verdict, r[0].fill.fgColor.rgb, remarks),
                     "dnp_tries": len(re.findall(r"\bdnp\b", (remarks or "").lower()))})
    rows.sort(key=lambda x: x["sno"])
    Path(out).parent.mkdir(exist_ok=True)
    Path(out).write_text(json.dumps(rows, indent=1, ensure_ascii=False))
    # Budget tab: daily ad spend, used for cost per lead / per purple lead on the dashboard.
    budget, day = {}, None
    for r in openpyxl.load_workbook(path)["Budget"].iter_rows(min_row=1, values_only=True):
        # Only the first date is a value; later rows are "=B2+1" formulas, so count days on.
        if isinstance(r[1], dt.datetime):
            day = r[1]
        elif day is not None and isinstance(r[1], str) and r[1].startswith("="):
            day = day + dt.timedelta(days=1)
        else:
            continue
        if isinstance(r[2], (int, float)):
            budget[day.date().isoformat()] = float(r[2])
    Path("data/budget.json").write_text(json.dumps(budget, indent=1))
    from collections import Counter
    print(f"{len(rows)} leads -> {out}", dict(Counter(r["gold"] for r in rows)))

if __name__ == "__main__":
    main(sys.argv[1])
