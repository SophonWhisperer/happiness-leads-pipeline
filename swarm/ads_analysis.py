"""Join Meta ad results to lead quality, per creative, and turn it into daily recommendations.

Attribution: if a lead knows its ad (ad_id), use it. Otherwise split each lead across the ads that
ran on the day it arrived, by each ad's share of that day's WhatsApp conversations (spend share if
Meta reported none). Split leads are fractional, so per-ad counts are estimates and are labelled so.
"""
import json, random, re, datetime as dt
from collections import defaultdict
from pathlib import Path
from . import config, db, meta_ads, meta_insights, programs

def donation(path=None):
    """This program's donation per registration (Programs panel); 0 when it isn't set, so ROI shows blank."""
    return float(programs.facts(path).get("donation") or 0)

def bucket(lead):
    if lead["state"] == "registered":
        return "registered"
    if lead["state"] == "dnp" or lead["verdict"] == "dnp":
        return "dnp"
    v = lead["verdict"]
    if v in ("purple", "yellow", "blue"):
        return v
    if v in ("low", "spam", "repeater") or lead["state"] in ("spam", "duplicate", "closed"):
        return "unqualified"
    return "not_called"

def ensure_sample(path=None):
    """No Meta connection yet: create three clearly-labelled sample creatives whose daily spend adds
    up to the real Budget tab, so the view can be explored. Replaced on the first real sync."""
    meta_ads.init(path)
    with db.conn(path) as c:
        if c.execute("select count(*) from ads").fetchone()[0]:
            return
        root = Path(__file__).resolve().parent.parent / "data"
        f = root / "budget.json" if (root / "budget.json").exists() else root / "sample_budget.json"
        budget = json.loads(f.read_text()) if f.exists() else {}
        rnd = random.Random(3)
        ads = [("sample-1", "Sample: Poster, calm sunrise", 0.45, 0.030, 1.0),
               ("sample-2", "Sample: Video, breath & sleep", 0.35, 0.022, 1.3),
               ("sample-3", "Sample: Carousel, testimonials", 0.20, 0.015, 0.8)]
        for ad_id, name, share, ctr, conv_rate in ads:
            c.execute("insert or replace into ads(ad_id,name,campaign,adset,status,thumbnail,body,title,sample) values(?,?,?,?,?,?,?,?,1)",
                      (ad_id, name, "Sample campaign", "Sample ad set", "ACTIVE", None, None, None))
        today = dt.date.today().isoformat()
        for day, spend in budget.items():
            if day > today:
                continue
            n = (dt.date.fromisoformat(day) - dt.date(2026, 11, 15)).days
            for ad_id, name, share, ctr, conv_rate in ads:
                s = round(spend * share * rnd.uniform(0.85, 1.15), 2)
                impr = int(s * rnd.uniform(9, 12))
                fatigue = max(0.5, 1 - 0.04 * n) if ad_id == "sample-1" else 1.0
                clicks = int(impr * ctr * fatigue)
                c.execute("insert or replace into ad_daily values(?,?,?,?,?,?,?,?)",
                          (ad_id, day, s, impr, int(impr / (1.2 + 0.08 * n)), clicks,
                           max(0, int(clicks * 0.25 * conv_rate)), round(1.2 + 0.08 * n, 2)))

def fmt_inr(n):
    return f"{int(round(n)):,}"

def _norm(t):
    return " ".join((t or "").lower().split())

def ad_keys(a):
    """(strong, text) keys for one ad: ids and links are near-certain; headlines and texts can repeat across ads."""
    try:
        refs = json.loads(a.get("refs") or "[]")
    except Exception:
        refs = []
    strong = {a["ad_id"]} | {r for r in refs if re.fullmatch(r"[0-9_]{8,}", r) or r.startswith("http")}
    text = {_norm(x)[:40] for x in [a.get("title"), a.get("body")] + [r for r in refs if r not in strong] if x and len(_norm(x)) >= 10}
    return strong, text

def best_ad(ad_ref, ads):
    """The one ad this WhatsApp ad card points to, or None if it matches none or several equally."""
    ref = _norm(ad_ref)
    scores = {}
    for a in ads:
        strong, text = ad_keys(a)
        s = 10 * sum(1 for k in strong if k and k.lower() in ref) + sum(1 for k in text if k in ref)
        if s:
            scores[a["ad_id"]] = s
    if not scores:
        return None
    top = max(scores.values())
    winners = [k for k, v in scores.items() if v == top]
    return winners[0] if len(winners) == 1 else None

def match_ads(path=None):
    """Link leads to ads using the ad preview WhatsApp saved with the chat (headline or ad id)."""
    norm = lambda t: " ".join((t or "").lower().split())
    with db.conn(path) as c:
        ads = [dict(r) for r in c.execute("select * from ads where sample=0")]
        n = 0
        for l in c.execute("select id, ad_ref from leads where ad_ref is not null and (ad_id is null or ad_id='')").fetchall():
            hit = best_ad(l["ad_ref"], ads)
            if hit:
                c.execute("update leads set ad_id=? where id=?", (hit, l["id"]))
                n += 1
        # Each ad's own opening message: data/ad_tags.json maps a phrase in it to the ad's name or id,
        # e.g. {"smile video": "Genuine Smile Video Ad"}. Matched against the first WhatsApp message.
        f = Path(__file__).resolve().parent.parent / "data" / "ad_tags.json"
        try:
            tags = json.loads(f.read_text()) if f.exists() else {}
        except Exception:
            tags = {}
        by = {a["ad_id"]: a["ad_id"] for a in ads} | {norm(a["name"]): a["ad_id"] for a in ads}
        tags = {norm(k): by.get(norm(v)) for k, v in tags.items() if by.get(norm(v)) and len(norm(k)) >= 3}
        from . import flywheel  # approved drafts that are live in Meta: their opening message names the ad
        tags.update({k: v for k, v in flywheel.phrase_map(ads).items() if len(k) >= 3})
        if tags:
            for l in c.execute("select id, ad_message from leads where ad_message is not null and (ad_id is null or ad_id='')").fetchall():
                msg = norm(l["ad_message"])
                hit = next((ad for k, ad in tags.items() if k in msg), None)
                if hit:
                    c.execute("update leads set ad_id=? where id=?", (hit, l["id"]))
                    n += 1
    return n

def analyse(path=None, today=None):
    today = today or dt.date.today().isoformat()
    DONATION = donation(path)
    db.init(path)
    meta_ads.init(path)
    match_ads(path)
    with db.conn(path) as c:
        ads = {r["ad_id"]: dict(r) for r in c.execute("select * from ads")}
        daily = [dict(r) for r in c.execute("select * from ad_daily order by day")]
        leads = [dict(r) for r in c.execute("select id,state,verdict,inquiry_at,next_action_at,attempts,ad_id from leads where state<>'not_lead'")]
        aud = [dict(r) for r in c.execute("select age, gender, sum(spend) spend, sum(impressions) impressions, sum(conversations) conversations"
                                          " from ad_audience group by age, gender")]
        budget = sum(r[0] for r in c.execute("select daily_budget from ad_budget")) or None
        source = "sample" if any(a["sample"] for a in ads.values()) else ("api" if ads else None)
    sample = any(a["sample"] for a in ads.values())
    by_day = defaultdict(list)
    for d in daily:
        by_day[d["day"]].append(d)
    stats = {a: defaultdict(float) for a in ads}
    for d in daily:
        s = stats[d["ad_id"]]
        for k in ("spend", "impressions", "clicks", "conversations", "reach"):
            s[k] += d[k] or 0
        s["freq_x_impr"] += (d["frequency"] or 0) * (d["impressions"] or 0)
    day_rows = defaultdict(lambda: defaultdict(float))
    for d in daily:
        day_rows[d["day"]]["spend"] += d["spend"] or 0
    unattributed = direct = 0
    # When most leads are matched to their exact ad (WhatsApp's ad card), don't smear the rest across ads:
    # they're counted on their own "not matched" line, so every ad's numbers are whole and real.
    exact_mode = bool(leads) and sum(1 for l in leads if l["ad_id"] in stats) >= 0.6 * len(leads)
    unmatched = defaultdict(float)
    for l in leads:
        day = (l["inquiry_at"] or "")[:10]
        b = bucket(l)
        rows = by_day.get(day)
        day_rows[day]["leads"] += 1
        day_rows[day][b] += 1
        if l["ad_id"] in stats:  # WhatsApp told us which ad the chat started from
            direct += 1
            stats[l["ad_id"]]["exact"] += 1
            stats[l["ad_id"]]["exact_purple"] += b in ("purple", "registered")
            stats[l["ad_id"]]["exact_reached"] += b not in ("dnp", "not_called")
            stats[l["ad_id"]]["leads"] += 1
            stats[l["ad_id"]][b] += 1
            continue
        if exact_mode or not rows:
            unattributed += 1
            unmatched["leads"] += 1
            unmatched[b] += 1
            continue
        tot = sum(r["conversations"] for r in rows) or 0
        key = "conversations" if tot else "spend"
        tot = tot or sum(r["spend"] for r in rows) or 1
        for r in rows:
            w = (r[key] or 0) / tot
            stats[r["ad_id"]]["leads"] += w
            stats[r["ad_id"]][b] += w
    total = defaultdict(float)
    out = []
    for ad_id, s in stats.items():
        purple = s["purple"] + s["registered"]
        reached = s["leads"] - s["dnp"] - s["not_called"]
        row = {"ad_id": ad_id, **{k: ads[ad_id][k] for k in ("name", "status", "thumbnail", "body", "title", "campaign")},
               "spend": round(s["spend"]), "impressions": int(s["impressions"]), "clicks": int(s["clicks"]),
               "conversations": int(s["conversations"]),
               "cost_per_conv": round(s["spend"] / s["conversations"]) if s["conversations"] else None,
               "ctr": round(100 * s["clicks"] / s["impressions"], 2) if s["impressions"] else None,
               "frequency": round(s["freq_x_impr"] / s["impressions"], 2) if s["impressions"] else None,
               "leads": round(s["leads"], 1), "purple": round(purple, 1), "registered": round(s["registered"], 1),
               "yellow": round(s["yellow"] + s["blue"], 1), "unqualified": round(s["unqualified"], 1),
               "dnp": round(s["dnp"], 1), "not_called": round(s["not_called"], 1),
               "exact": int(s["exact"]), "exact_purple": int(s["exact_purple"]), "exact_reached": int(s["exact_reached"]),
               "quality": round(100 * purple / reached) if reached >= 1 else None,
               "cost_per_lead": round(s["spend"] / s["leads"]) if s["leads"] >= 0.5 else None,
               "cost_per_purple": round(s["spend"] / purple) if purple >= 0.5 else None,
               "roi": round(100 * (s["registered"] * DONATION - s["spend"]) / s["spend"]) if s["spend"] and DONATION else None}
        out.append(row)
        for k in ("spend", "leads", "conversations", "impressions", "clicks", "dnp", "not_called", "unqualified"):
            total[k] += s[k]
        total["purple"] += purple
        total["registered"] += s["registered"]
    out.sort(key=lambda r: (r["cost_per_purple"] is None, r["cost_per_purple"] or 0))
    if exact_mode and unmatched["leads"]:
        total["leads"] += unmatched["leads"]
        total["purple"] += unmatched["purple"] + unmatched["registered"]
        total["registered"] += unmatched["registered"]
        for k in ("dnp", "not_called", "unqualified"):
            total[k] += unmatched[k]
    sp = total["spend"]
    summary = {"spend": round(sp), "leads": round(total["leads"]), "conversations": int(total["conversations"]),
               "purple": round(total["purple"]), "registered": round(total["registered"]),
               "cost_per_lead": round(sp / total["leads"]) if total["leads"] else None,
               "cost_per_purple": round(sp / total["purple"]) if total["purple"] else None,
               "revenue": round(total["registered"] * DONATION),
               "roi": round(100 * (total["registered"] * DONATION - sp) / sp) if sp and DONATION else None,
               "unattributed": unattributed, "direct": direct, "sample": sample, "donation": DONATION,
               "attribution": "direct" if leads and direct >= 0.6 * len(leads) else "estimated",
               "total_leads": len(leads)}
    days = [{"day": d, "spend": round(v["spend"]), "leads": int(v["leads"]),
             "graded": int(v["leads"] - v["not_called"] - v["dnp"]),
             "purple": int(v["purple"] + v["registered"]),
             "qualified": int(v["purple"] + v["registered"] + v["yellow"] + v["blue"]),  # still in play: purple, yellow, blue, registered
             "unqualified": int(v["unqualified"]), "dnp": int(v["dnp"]), "not_called": int(v["not_called"])}
            for d, v in sorted(day_rows.items()) if d]
    # Check our total against Meta's own account total for the same days (what Ads Manager shows).
    with db.conn(path) as c:
        acct = c.execute("select sum(spend), min(day), max(day), count(*) from account_daily").fetchone()
    ds = sorted({d["day"] for d in daily})
    summary.update(spend_from=ds[0] if ds else None, spend_to=ds[-1] if ds else None,
                   account_spend=round(acct[0], 2) if acct and acct[3] else None)
    summary["spend_gap"] = round(summary["account_spend"] - sp, 2) if summary["account_spend"] is not None else None
    summary.update(source=source, daily_budget=budget,
                   cost_per_conv=round(sp / total["conversations"]) if total["conversations"] else None)
    audience = audience_rows(aud)
    info = meta_insights.load(path)
    recs = recommend(out, summary, days, daily, leads, today, audience, info, path)
    from . import flywheel  # quick actions on each recommendation, and how approved drafts are doing
    flywheel.actions_for(recs, out)
    recs = reconcile(recs, out, summary)
    launched = flywheel.tracking(out, path)
    if exact_mode and unmatched["leads"]:
        summary["unmatched"] = {"leads": int(unmatched["leads"]), "purple": int(unmatched["purple"] + unmatched["registered"]),
                                "unqualified": int(unmatched["unqualified"]), "dnp": int(unmatched["dnp"]),
                                "yellow": int(unmatched["yellow"] + unmatched["blue"])}
    return {"ads": out, "summary": summary, "days": days, "recommendations": recs, "today": today, "audience": audience,
            "launched": launched, **info}

AGE_GROUPS = [("18-24", ["18-24"]), ("25-34", ["25-34"]), ("35-44", ["35-44"]), ("45-54", ["45-54"]), ("55+", ["55-64", "65+"])]

def audience_rows(aud):
    """Cost per WhatsApp conversation by age group x gender (Meta's numbers; lead grades aren't known per age)."""
    out = []
    for label, ages in AGE_GROUPS:
        for g in ("female", "male"):
            rs = [r for r in aud if r["age"] in ages and r["gender"] == g]
            sp, cv, im = sum(r["spend"] for r in rs), sum(r["conversations"] for r in rs), sum(r["impressions"] for r in rs)
            if sp:
                out.append({"age": label, "gender": g, "spend": round(sp), "conversations": int(cv), "impressions": int(im),
                            "cost_per_conv": round(sp / cv) if cv else None})
    return out

def underspending(summary, daily, today):
    """Average of the last 7 days' spend, if it's under 75% of the daily budget (else None)."""
    ds = sorted({d["day"] for d in daily if d["day"] <= today})[-7:]
    if not summary.get("daily_budget") or not ds:
        return None
    avg = sum(d["spend"] or 0 for d in daily if d["day"] in ds) / len(ds)
    return avg if avg < 0.75 * summary["daily_budget"] else None

def recommend(ads, summary, days, daily, leads, today, audience=(), info=None, path=None):
    """Plain rules, each with the numbers behind it. Nothing here changes a campaign."""
    recs = []
    def add(kind, title, why, priority):
        recs.append({"kind": kind, "title": title, "why": why, "priority": priority})
    avg_cpp = summary["cost_per_purple"]
    active = [a for a in ads if (a["status"] or "ACTIVE") == "ACTIVE" and a["spend"] > 0]

    # 1. Leads waiting: the cheapest win is calling the leads already paid for.
    stale = [l for l in leads if l["state"] in ("new", "screened", "ready_to_call") and l["inquiry_at"]
             and l["inquiry_at"] < (dt.datetime.fromisoformat(today) - dt.timedelta(days=1)).isoformat()]
    if stale:
        add("ops", f"Call the {len(stale)} leads waiting over a day before adding spend",
            f"At ₹{summary['cost_per_lead'] or '?'} a lead, they're already paid for, and pickup drops the longer they wait.", 1)

    # 2. Pacing against the course date.
    course_start = programs.course_start(path)  # this program's start date
    days_left = (dt.date.fromisoformat(course_start) - dt.date.fromisoformat(today)).days if course_start else 99
    # Judge recent quality only on days whose leads have been called and graded.
    recent = [d for d in days if d["day"] <= today and d["graded"] >= 2][-3:]
    r_spend, r_purple = sum(d["spend"] for d in recent), sum(d["purple"] for d in recent)
    r_cpp = r_spend / r_purple if r_purple else None
    today_spend = ([d["spend"] for d in days if d["day"] <= today] or [0])[-1]
    if days_left <= 1:
        add("budget", "Wind down spend for this batch",
            f"The course starts {course_start}. Leads arriving now have little time to register; save budget for the next batch.", 1)
    elif r_cpp and avg_cpp and r_cpp <= avg_cpp * 1.1 and days_left >= 3 and not underspending(summary, daily, today):
        add("budget", f"Increase daily budget about 20% (₹{today_spend} → ₹{round(today_spend * 1.2 / 10) * 10})",
            f"The last 3 graded days cost ₹{round(r_cpp)} per High Intent lead vs ₹{avg_cpp} overall, so quality is holding as spend grows. {days_left} days left before the course.", 2)
    elif r_cpp and avg_cpp and r_cpp > avg_cpp * 1.3:
        add("budget", "Hold spend at today's level",
            f"The last 3 graded days cost ₹{round(r_cpp)} per High Intent lead, {round(100 * (r_cpp / avg_cpp - 1))}% worse than your ₹{avg_cpp} average. Fix creatives before scaling.", 2)
    elif not r_purple and r_spend:
        add("budget", "Hold spend until recent leads are called",
            f"₹{r_spend} spent in the last 3 days but no High Intent leads graded yet. Call them first so the numbers mean something.", 2)

    # 3. Shift budget toward the creative with the cheapest High Intent lead.
    ranked = [a for a in active if a["cost_per_purple"] and a["purple"] >= 3]
    if len(ranked) >= 2:
        best, worst = ranked[0], ranked[-1]
        if worst["cost_per_purple"] >= 1.4 * best["cost_per_purple"]:
            add("budget", f"Move budget from “{worst['name']}” to “{best['name']}”",
                f"₹{best['cost_per_purple']} per High Intent lead vs ₹{worst['cost_per_purple']}. Same money, about {round(worst['cost_per_purple'] / best['cost_per_purple'], 1)}× the High Intent leads.", 2)
    for a in active:
        if avg_cpp and a["spend"] >= 0.15 * summary["spend"] and (a["purple"] < 0.5 or (a["cost_per_purple"] or 0) >= 1.6 * avg_cpp):
            add("budget", f"Pause or replace “{a['name']}”",
                (f"₹{a['spend']} spent; {a['exact']} leads came from it (from the ad card on their WhatsApp chat) and {a['exact_purple']} turned High Intent, against ₹{avg_cpp} per High Intent lead overall."
                 if a.get("exact_reached", 0) >= 8 else f"₹{a['spend']} spent, {a['purple']} High Intent leads (estimated) against ₹{avg_cpp} per High Intent lead overall."), 2)

    # 4. Creative fatigue: rising frequency or falling click rate.
    per_ad = defaultdict(list)
    for d in daily:
        if d["day"] <= today:
            per_ad[d["ad_id"]].append(d)
    names = {a["ad_id"]: a["name"] for a in ads}
    tired = []
    for ad_id, rows in per_ad.items():
        rows = [r for r in rows if (r["impressions"] or 0) > 0]  # days Meta didn't show it say nothing about fatigue
        if len(rows) < 6:
            continue
        impr = lambda rs: sum(r["impressions"] for r in rs)
        if impr(rows[:3]) < FATIGUE_MIN_IMPR or impr(rows[-3:]) < FATIGUE_MIN_IMPR:
            continue  # too few views to tell: a starved ad's click rate swings to 0 on noise
        ctr = lambda rs: sum(r["clicks"] for r in rs) / max(1, impr(rs))
        first, last = ctr(rows[:3]), ctr(rows[-3:])
        freq = rows[-1]["frequency"] or 0
        if (first and last < 0.7 * first) or freq > 2.5:
            tired.append((names.get(ad_id, ad_id), round(100 * (1 - last / first)) if first else 0, freq))
    for name, drop, freq in tired:
        add("creative", f"“{name}” is tiring: add a fresh creative in its style",
            f"Click rate down {drop}% since launch" + (f", and people have seen it {freq} times on average." if freq > 2.5 else "."), 2)
    if len(active) < 3:
        add("creative", "Test 1-2 new creatives",
            f"Only {len(active)} ad{'s' if len(active) != 1 else ''} running. With 3 or more you can tell which message brings High Intent leads.", 3)

    # 5. Lead quality per creative, from leads matched to their exact ad via the WhatsApp ad card.
    sure = [a for a in active if a.get("exact_reached", 0) >= 8]
    paid = [a for a in sure if a["exact_purple"] >= 2 and a["cost_per_purple"]]
    if len(sure) >= 2 and paid:
        best = min(paid, key=lambda a: a["cost_per_purple"])
        add("budget", f"“{best['name']}” brings High Intent leads cheapest",
            f"₹{fmt_inr(best['cost_per_purple'])} per High Intent lead; {best['exact_purple']} High Intent from {best['exact_reached']} reached leads "
            f"({round(100 * best['exact_purple'] / best['exact_reached'])}%), counted from the ad card on each WhatsApp chat. "
            "Give it the biggest share of the budget and make the next creative a variation of it.", 1)
    unq = []
    for a in (sure if summary.get("attribution") == "direct" else []):
        called = a["leads"] - a["dnp"] - a["not_called"]
        if called >= 4 and a["unqualified"] / called > 0.55:
            unq.append(f"“{a['name']}” {round(100 * a['unqualified'] / called)}%")
    if unq:  # one suggestion for all of them: it's the same fix
        don = programs.facts(path)["donation_text"] or "donation"
        add("creative", f"Say “{don}” in the ad text" if len(unq) > 1 else f"{unq[0].rsplit(' ', 1)[0]} draws many unqualified leads",
            f"Share of reached leads that were unqualified: {', '.join(unq)}. Many expected a free program; stating the donation filters them out before they message.", 3)

    # 5b. Meta's own delivery: a cheap creative starved of budget, the budget not being spent, weak audiences.
    recent_days = sorted({d["day"] for d in daily if d["day"] <= today})[-7:]
    rspend = defaultdict(float)
    for d in daily:
        if d["day"] in recent_days:
            rspend[d["ad_id"]] += d["spend"] or 0
    rtot = sum(rspend.values()) or 1
    cpc_avg = summary.get("cost_per_conv")
    for a in ads:
        cheap = cpc_avg and a["conversations"] >= 10 and a["cost_per_conv"] and a["cost_per_conv"] <= 0.75 * cpc_avg
        weak = avg_cpp and a["leads"] >= 5 and (a["purple"] < 1 or (a["cost_per_purple"] or 0) >= 1.5 * avg_cpp)
        if cheap and weak:
            add("creative", f"“{a['name']}” gets cheap chats but few High Intent leads",
                f"₹{a['cost_per_conv']} per chat vs ₹{cpc_avg} average, yet about {a['purple']} High Intent of {a['leads']} leads"
                f" (₹{a['cost_per_purple'] or '–'} per High Intent vs ₹{avg_cpp}). Cheap chats aren't serious ones: don't scale it.", 2)
        elif cheap and rspend[a["ad_id"]] / rtot < 0.1:
            add("budget", f"Give “{a['name']}” its own budget",
                f"It brings WhatsApp chats at ₹{a['cost_per_conv']} each vs ₹{cpc_avg} on average, but Meta gave it only "
                f"{round(100 * rspend[a['ad_id']] / rtot)}% of the last 7 days' spend. Duplicate it into its own ad set (₹100-150/day) so it keeps running.", 1)
    if info and (info["budget_changes"] or info["adsets"] or info["breakdowns"] or info["health"]):
        recs.extend(meta_insights.insight_recs(info, daily, summary, today))  # budget judged against the budget in force each day
    else:
        avg = underspending(summary, daily, today)
        if avg:
            add("budget", f"Meta is spending ₹{round(avg)} of your ₹{round(summary['daily_budget'])} daily budget",
                "Raising the budget won't buy more leads right now. Widen the audience (location radius, age) or add creatives so Meta has more to show.", 2)
    if cpc_avg:
        for r in audience:
            if r["spend"] >= 0.05 * summary["spend"] and (r["conversations"] == 0 or r["cost_per_conv"] >= 1.8 * cpc_avg):
                add("audience", f"Cut {r['gender']} {r['age']} from targeting",
                    f"₹{r['spend']} spent for {r['conversations']} chat{'s' if r['conversations'] != 1 else ''}"
                    + (f" (₹{r['cost_per_conv']} each vs ₹{cpc_avg} average)." if r["conversations"] else "."), 3)
        good = [r for r in audience if r["conversations"] >= 8 and r["cost_per_conv"] and r["cost_per_conv"] <= 0.8 * cpc_avg]
        for r in sorted(good, key=lambda r: r["cost_per_conv"])[:2]:
            add("audience", f"{r['gender'].title()} {r['age']} is your cheapest audience",
                f"₹{r['cost_per_conv']} per chat over {r['conversations']} chats vs ₹{cpc_avg} average. If you make a new creative, aim it at them.", 3)

    # 6. Pickup.
    dnp = sum(1 for l in leads if l["state"] == "dnp")
    if leads and dnp / len(leads) > 0.2:
        add("ops", "Call new leads within an hour",
            f"{round(100 * dnp / len(leads))}% of your leads never picked up. People answer most while the ad is fresh in their mind.", 3)
    return sorted(one_per_ad(recs, ads), key=lambda r: r["priority"])

FATIGUE_MIN_IMPR = 1000  # views needed in each 3-day window before a click-rate drop counts as fatigue

# Which way a suggestion pushes an ad: more money, less money, or fix the ad. One ad gets one direction.
UP = r"brings High Intent leads cheapest|its own budget"
DOWN = r"^Pause or replace|cheap chats but few High Intent"

def _cpp(a):
    """Cost per High Intent lead for one ad: exact (WhatsApp ad card) when enough leads were matched, else estimated."""
    if a.get("exact_reached", 0) >= 8:
        return a["spend"] / a["exact_purple"] if a["exact_purple"] else None
    return a.get("cost_per_purple")

def reconcile(recs, ads, summary):
    """One consistent suggestion per ad. All suggestions naming an ad are collected; the ad's own cost per High Intent
    lead against the overall average decides the direction (more budget, fix it, or pause it); suggestions pointing
    the other way are dropped, the rest are merged into one card with every reason and action kept."""
    avg = summary.get("cost_per_purple")
    by_name = {a["name"]: a for a in ads if a.get("name")}
    def direction(a):
        c = _cpp(a)
        if not avg or a["spend"] < 0.05 * (summary.get("spend") or 1):
            return None                    # too little spend to judge: keep what the rules said
        if c is not None and c <= avg:
            return "up"
        if c is None or c >= 1.3 * avg:
            return "down"
        return "fix"
    def stance(r, name):
        t = r["title"]
        if t.startswith("Move budget"):
            return "down" if t.index(f"“{name}”") < t.index("” to “") else "up"
        if re.search(UP, t):
            return "up"
        if re.search(DOWN, t):
            return "down"
        return "fix"
    cards, out = {}, []
    for r in recs:
        named = [n for n in by_name if f"“{n}”" in r["title"]]
        if len(named) != 1 and not r["title"].startswith("Move budget"):
            out.append(r); continue
        d = {n: direction(by_name[n]) for n in named}
        if any(d[n] and stance(r, n) not in (d[n], "fix") or (d[n] == "fix" and stance(r, n) == "up") for n in named):
            continue                       # points the other way from what this ad's numbers say
        if len(named) != 1:
            out.append(r); continue
        n = named[0]
        if n not in cards:
            cards[n] = {**r, "why": r["why"], "actions": list(r.get("actions") or []), "verdict": d[n]}
            out.append(cards[n]); continue
        m = cards[n]                       # same ad again: fold it into the first card
        m["why"] += f" Also: {r['title'].replace(f'“{n}”', 'it').strip(' :')}. {r['why']}"
        m["priority"] = min(m["priority"], r["priority"])
        labels = {a["label"] for a in m["actions"]}
        m["actions"] += [a for a in (r.get("actions") or []) if a["label"] not in labels]
        if r.get("steps") and not m.get("steps"):
            m["steps"] = r["steps"]
    for n, m in cards.items():             # no "Pause" button on an ad we say to fund, and no "more budget" on one to pause
        if m["verdict"] == "up":
            m["actions"] = [a for a in m["actions"] if not a["label"].startswith("Pause")]
        elif m["verdict"] == "down":
            m["actions"] = [a for a in m["actions"] if not re.search(r"budget|own ad set|variations", a["label"], re.I)]
    # The shared "say the donation" text fix shouldn't list an ad we're telling her to pause.
    stop = {n for n, m in cards.items() if m["verdict"] == "down"} | \
           {n for n, a in by_name.items() if direction(a) == "down" and n not in cards}
    for r in out:
        if "donation" in r["title"] and stop:
            r["why"] = re.sub("|".join(rf"“{re.escape(n)}” \d+%(, )?" for n in stop), "", r["why"]).replace(", .", ".").replace(": .", ".")
    return sorted(out, key=lambda r: r["priority"])

PROBLEMS = [("lead", r"cheap chats but few High Intent|draws many unqualified"), ("quality", r"ranks below average"),
            ("tiring", r"is tiring"), ("dropoff", r"drop off in the first")]

def one_per_ad(recs, ads):
    """Several creative suggestions about the same ad become one, so each ad shows one problem and one fix.
    The fix depends on what is wrong (see flywheel.actions_for): leads of the wrong kind → edit the text;
    an ad Meta ranks low or that has gone stale → a new creative; only a weak opening → re-cut the first seconds;
    and an ad with little of the spend → pause it rather than rebuild it."""
    spend = {a["name"]: a.get("spend") or 0 for a in ads}
    tot = sum(spend.values()) or 1
    keep, by_ad = [], {}
    for r in recs:
        if r["kind"] != "creative":
            keep.append(r); continue
        name = next((n for n in spend if f"“{n}”" in r["title"]), None)
        probs = [k for k, rx in PROBLEMS if re.search(rx, r["title"])]
        if not name or not probs:
            keep.append(r); continue
        if name in by_ad:
            m = by_ad[name]
            m["problems"] += [p for p in probs if p not in m["problems"]]
            m["parts"].append(r["title"].replace(f"“{name}”", "").strip(" :"))
            m["why"] += " " + r["why"]
            m["priority"] = min(m["priority"], r["priority"])
            if r.get("steps") and not m.get("steps"):
                m["steps"] = r["steps"]
        else:
            m = {**r, "ad": name, "problems": probs, "parts": [r["title"].replace(f"“{name}”", "").strip(" :")],
                 "spend_share": round(spend[name] / tot, 3)}
            by_ad[name] = m
            keep.append(m)
    short = {"lead": "it brings the wrong leads", "quality": "Meta ranks it below average",
             "tiring": "people are tired of it", "dropoff": "viewers drop off in the first seconds"}
    for name, m in by_ad.items():
        if len(m.pop("parts")) > 1:
            said = [short[p] for p in m["problems"]]
            m["title"] = f"“{name}”: " + ", ".join(said[:-1]) + " and " + said[-1]
    return keep
