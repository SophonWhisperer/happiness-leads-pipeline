"""Lead Insights agent: reads every lead's colour and call notes and finds the patterns behind
High Intent leads, unqualified leads and the worries people raise on calls. Counting is plain Python;
Claude (if connected) only turns the counts into a short brief in Aparna's words."""
import re
from collections import Counter, defaultdict
from .. import db, llm, programs
from ..ads_analysis import bucket

UNQUAL = [("Messaged by mistake", r"mistake|how it got clicked|doesn't remember clicking"),
          ("Spam or blocked", r"spam|block"),
          ("Number not working", r"out of service|invalid|not reachable|switch(ed)? ?off|wrong number|duplicate"),
          ("Wanted a free program", r"\bfree\b"),
          ("Already did the program", r"repeater|done the (program|course)|has done|already done"),
          ("Wants in person or another program", r"in person|hyderabad|pune|bangalore|yltp|teacher training|sirsa"),
          ("Hung up or not keen", r"not interested|uninterested|doesn't want|not keen|didn't seem keen|cut the call|disconnect|busy|call back|call after")]
WORRIES = [("Price / donation", r"\b\d{1,2},?\d00\b|donation|fee|price|money|cost|expensive|afford"),
           ("Timing clashes with work", r"timing|time|office|job|work|busy|shift"),
           ("Unsure about the format", r"online|zoom|in person|offline|centre|center|venue|far|travel"),
           ("Wants a later date", r"next batch|later|january|jan\b|next month|other date|december end"),
           ("Needs to ask family", r"husband|wife|family|parents|ask (my|her|his)|discuss")]

def msg_type(m):
    m = (m or "").lower()
    if "more info on this" in m and "/" not in m:
        return "Tapped the ad's ready-made question"
    if re.search(r"tim|date|when|batch", m):
        return "Asked about dates or timings"
    if re.search(r"fee|cost|price|charge|paid|free", m):
        return "Asked about price"
    return "Wrote their own message"

def part_of_day(t):
    h = int((t or "T12")[11:13] or 12)
    return "Morning (before 12)" if h < 12 else "Afternoon (12 to 5pm)" if h < 17 else "Evening (after 5pm)"

def counts(path=None):
    with db.conn(path) as c:
        leads = [dict(r) for r in c.execute(
            "select id,state,verdict,call_remarks,inquiry_at,ad_message,attempts,next_action_at,ad_id from leads where state<>'not_lead'")]
    b = Counter(bucket(l) for l in leads)
    reached = [l for l in leads if bucket(l) in ("purple", "yellow", "blue", "registered", "unqualified")]
    def rate(group_fn):
        g = defaultdict(lambda: [0, 0])
        for l in reached:
            k = group_fn(l)
            g[k][1] += 1
            g[k][0] += bucket(l) in ("purple", "registered")
        return sorted(({"group": k, "purple": p, "reached": n, "rate": round(100 * p / n)} for k, (p, n) in g.items() if n >= 3),
                      key=lambda x: -x["rate"])
    unq = Counter()
    for l in leads:
        if bucket(l) == "unqualified":
            r = (l["call_remarks"] or "").lower()
            unq[next((k for k, p in UNQUAL if re.search(p, r)), "Other reason")] += 1
    worries = Counter()
    for l in leads:
        if bucket(l) in ("yellow", "blue", "purple"):
            r = (l["call_remarks"] or "").lower()
            for k, p in WORRIES:
                if re.search(p, r):
                    worries[k] += 1
    return {"total": len(leads), "buckets": dict(b), "reached": len(reached),
            "by_message": rate(lambda l: msg_type(l["ad_message"])), "by_time": rate(lambda l: part_of_day(l["inquiry_at"])),
            "unqualified_why": unq.most_common(), "worries": worries.most_common(), "_leads": leads}

def rule_brief(c):
    pats = []
    if c["by_message"]:
        best, worst = c["by_message"][0], c["by_message"][-1]
        if best is not worst:
            pats.append(f"“{best['group']}” leads turn High Intent {best['rate']}% of the time vs {worst['rate']}% for “{worst['group']}” ({best['reached']} and {worst['reached']} reached).")
    if c["by_time"]:
        t = c["by_time"][0]
        pats.append(f"Inquiries in the {t['group'].split(' (')[0].lower()} convert best: {t['rate']}% High Intent of {t['reached']} reached.")
    named = [x for x in c["unqualified_why"] if x[0] != "Other reason"]
    if named:
        k, n = named[0]
        u = c["buckets"].get("unqualified", 0)
        pats.append(f"{u} of {c['reached']} reached leads were unqualified; the top reason is “{k}” ({n}).")
    dnp = c["buckets"].get("dnp", 0)
    if c["total"]:
        pats.append(f"{dnp} of {c['total']} leads ({round(100 * dnp / c['total'])}%) never picked up.")
    return {"patterns": pats[:4], "worries": [k for k, _ in c["worries"][:3]],
            "for_ads": [f"Mention the {programs.facts()['donation_text'] or 'donation'} in the ad so free-program seekers filter themselves out."] if any(
                k == "Wanted a free program" for k, _ in c["unqualified_why"]) or any(k.startswith("Price") for k, _ in c["worries"]) else []}

def run(path=None, say=lambda *a: None):
    say("Reading every lead's colour and call notes")
    c = counts(path)
    say(f"{c['total']} leads, {c['reached']} reached on a call")
    brief = rule_brief(c)
    used_llm = False
    if llm.available():
        say("Asking Claude to write the brief")
        notes = [f"[{bucket(l)}] {(l['call_remarks'] or '').split('-----')[0][:160]}" for l in c["_leads"]
                 if l["call_remarks"] and bucket(l) != "not_called"][:120]
        try:
            out = llm.ask_json(
                "You analyse call notes for an Art of Living sales team in India (WhatsApp ads). The program: "
                + programs.facts(path)["summary"] + " Be specific and use the numbers given. Never invent numbers.",
                "Counts:\n" + str({k: v for k, v in c.items() if k != "_leads"}) + "\n\nLatest note per lead:\n" + "\n".join(notes) +
                "\n\nReturn {\"patterns\": [3-4 one-sentence findings with numbers], \"worries\": [top 3 worries people raise, short], "
                "\"for_ads\": [1-2 concrete ad copy or targeting changes these notes suggest]}", max_tokens=800)
            brief = {k: out.get(k) or brief[k] for k in brief}
            used_llm = True
        except Exception as e:
            say(f"Claude unavailable, using plain rules ({str(e)[:60]})")
    for p in brief["patterns"][:2]:
        say(p)
    stats = {k: v for k, v in c.items() if k != "_leads"}
    return {"brief": brief, "stats": stats, "llm": used_llm}
