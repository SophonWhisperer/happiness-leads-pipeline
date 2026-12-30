"""Daily suggestions for Aparna, built from her own call notes. Rules are plain and visible, so she can
check any suggestion against the card. First rule set: what to do with leads that did not pick up."""
import datetime as dt
import re

from . import db

MAX_TRIES, MIN_DAYS = 3, 2          # 3 calls on at least 2 different days with no pickup -> unqualify
NO_PICKUP = re.compile(r"\bdnp\b|\bsame (on|at)\b|unavailable|switch(ed)? ?off|not reachable|busy|disconnect|cut the call", re.I)
DATE = re.compile(r"\b(Oct|Nov|Dec|Jan)\s+(\d{1,2})\b", re.I)
TIME = re.compile(r"\b(\d{1,2}):(\d{2})\s*([ap]m)\b", re.I)
MONTH = {"Oct": 10, "Nov": 11, "Dec": 12, "Jan": 1}

STAMP = re.compile(r"\b(Oct|Nov|Dec|Jan)\s+(\d{1,2})\s+\d{1,2}:\d{2}\s*[ap]m", re.I)

def note_date(month, day, today):
    """A date typed in a note ("Dec 30", "dec 30"), in the season around today: seen from January, "Dec" is last
    year; seen from December, "Jan" is next year. None when there is no such day ("Dec 32")."""
    n = MONTH[month.title()]
    year = today.year + (1 if n == 1 and today.month >= 10 else -1 if n >= 10 and today.month < 10 else 0)
    try:
        return dt.date(year, n, int(day))
    except ValueError:
        return None

def last_day(remarks, today=None):
    """When she last followed up: the latest call stamp in her notes ("Nov 28 3:45pm"; every saved call gets one).
    Plain dates are a fallback, and anything after today is a plan ("call on Jan 7"), not a call."""
    today = today or db.now_dt().date()
    def days(rx):
        ds = (note_date(m.group(1), m.group(2), today) for m in rx.finditer(remarks or ""))
        return [d for d in ds if d and d <= today]
    found = days(STAMP) or days(DATE)
    return max(found).isoformat() if found else None

def tries(remarks, today):
    """Calls with no pickup since she last spoke to them, read from the notes (newest entry first).
    Each time stamp inside a no-pickup note is one call; a time with no date belongs to the last date seen."""
    calls = []
    for entry in (remarks or "").split("-----"):
        if not entry.strip():
            continue
        if not NO_PICKUP.search(entry):
            break                          # she spoke to them here: older DNPs no longer count
        day, found = None, []
        for m in re.finditer(r"%s|%s" % (DATE.pattern, TIME.pattern), entry, re.I):
            if m.group(1):
                day = note_date(m.group(1), m.group(2), today) or day
            elif day:
                h = int(m.group(3)) % 12 + (12 if m.group(5).lower() == "pm" else 0)
                found.append((day, h))
        calls += found or ([(day, None)] if day else [(None, None)])
    return calls

def dnp_suggestions(path=None, today=None):
    today = today or db.now_dt().date()
    at = db.now()
    with db.conn(path) as c:
        rows = [dict(r) for r in c.execute(
            "select id,name,phone,state,verdict,call_remarks,inquiry_at,attempts,ad_message,next_action_at"
            " from leads where state='dnp'")]
    unqualify, call_now, later = [], [], []
    for r in rows:
        calls = tries(r["call_remarks"], today)
        n = max(len(calls), r["attempts"] or 0)
        days = sorted({d for d, _ in calls if d})
        last = days[-1] if days else None
        hours = [h for _, h in calls if h is not None]
        r.update(tries=n, days=len(days), last_day=last.isoformat() if last else None,
                 first_day=days[0].isoformat() if days else None,
                 last_note=(r["call_remarks"] or "").split("-----")[0].strip())
        back = r["next_action_at"]
        if n >= MAX_TRIES and len(days) >= MIN_DAYS:
            r["why"] = f"{n} calls on {len(days)} different days, never picked up"
            unqualify.append(r)
        elif back and back > at:
            # No pickup on the last try: off the list until the retry time (6 hours later by default).
            r["back_at"] = back
            r["why"] = f"No pickup ({n} call{'s' if n != 1 else ''} so far). Back on your list {when_back(back, today)}."
            later.append(r)
        else:
            left = MAX_TRIES - n
            when = ("" if not hours else
                    " Every try so far was in the evening, so try the morning." if min(hours) >= 15 else
                    " Every try so far was before 3pm, so try the evening." if max(hours) < 15 else
                    " Tried both morning and evening.")
            r["why"] = (f"{n} call{'s' if n != 1 else ''} so far" + (f" on {len(days)} days" if len(days) > 1 else "")
                        + (f", last on {last.strftime('%b')} {last.day}" if last else "")
                        + "." + when
                        + (f" {left} more before you unqualify." if left > 0 else " One more day of trying before you unqualify."))
            call_now.append(r)
    # Oldest inquiry first: when they first messaged on WhatsApp.
    first = lambda r: r["inquiry_at"] or ""
    call_now.sort(key=first)
    later.sort(key=lambda r: r["back_at"])
    unqualify.sort(key=lambda r: r["last_day"] or "")
    return [
        {"key": "call_again", "title": "Call these DNPs again today", "action": "call", "leads": call_now,
         "rule": "Leads that haven't picked up and are due for another try. Grouped by the day you first called them."},
        {"key": "unqualify", "title": "Unqualify: no pickup after 3 tries", "action": "unqualify", "leads": unqualify,
         "rule": f"{MAX_TRIES} or more calls across at least {MIN_DAYS} different days with no pickup."},
        {"key": "later", "title": "Called, no pickup: back later", "action": "call", "leads": later,
         "rule": f"No pickup on the last try. Each one comes back to the top list {db.config.DNP_RETRY_HOURS:g} hours after that call."},
    ]

def when_back(iso, today):
    t = dt.datetime.fromisoformat(iso)
    clock = t.strftime("%I:%M%p").lstrip("0").replace(":00", "").lower()
    if t.date() == today:
        return f"at {clock}"
    if t.date() == today + dt.timedelta(days=1):
        return "tomorrow morning" if t.hour < 10 else f"tomorrow at {clock}"
    return f"on {t.strftime('%b')} {t.day}"
