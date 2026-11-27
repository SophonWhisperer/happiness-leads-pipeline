"""Lead pipeline app. Run `python app.py` and open http://localhost:8000

Two databases, one screen:
  live   = data/leads.db   your real leads: the 99 past ones plus anything you paste in
  replay = data/replay.db  the agents re-running Nov 15 onwards on a fast clock
Standard library only, so there is nothing to install beyond openpyxl for the sheet import.
"""
import json, re, sys, subprocess, os, datetime as dt
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from swarm import config, db
from swarm.agents import triage

DBS = {"live": str(ROOT / "data" / "leads.db"), "replay": str(ROOT / "data" / "replay.db")}
config.DB_PATH = DBS["live"]
REPLAY = {"proc": None}

COLUMNS = [  # board columns, left to right, in Aparna's words
    ("New", ["new", "screened", "needs_review"]),
    ("To call", ["ready_to_call", "calling"]),
    ("Did not pick", ["dnp"]),
    ("Graded", ["graded", "purple", "yellow", "blue", "low", "repeater"]),
    ("Follow-up", ["follow_up"]),
    ("Registered", ["registered"]),
    ("Closed", ["closed", "spam", "duplicate"]),
]

def budget_until(day):
    f = ROOT / "data" / "budget.json"
    f = f if f.exists() else ROOT / "data" / "sample_budget.json"
    b = json.loads(f.read_text()) if f.exists() else {}
    return sum(v for k, v in b.items() if k <= day), b

def board(which):
    path = DBS[which]
    if not Path(path).exists():
        return {"empty": True}
    with db.conn(path) as c:
        leads = [dict(r) for r in c.execute(
            "select id,name,phone,state,verdict,human_verdict,call_remarks,batch,inquiry_at,ad_message,attempts,reason"
            " from leads order by inquiry_at desc")]
        last = c.execute("select max(at) from events").fetchone()[0]
        recent = [dict(r) for r in c.execute(
            "select e.at,e.agent,e.from_state,e.to_state,e.detail,l.name,l.id lead_id from events e join leads l on l.id=e.lead_id"
            " order by e.id desc limit 40")]
    clock = (last or db.now())[:16] if which == "replay" else db.now()[:16]
    day = clock[:10]
    spend, daily = budget_until(day)
    purple = sum(1 for l in leads if l["verdict"] == "purple" or l["state"] == "registered")
    reg = sum(1 for l in leads if l["state"] == "registered")
    called = sum(1 for l in leads if l["state"] not in ("new", "screened", "ready_to_call", "duplicate"))
    cols = [{"title": t, "leads": [l for l in leads if l["state"] in s]} for t, s in COLUMNS]
    return {"which": which, "clock": clock, "columns": cols, "recent": recent,
            "replay_running": bool(REPLAY["proc"] and REPLAY["proc"].poll() is None),
            "metrics": {"leads": len(leads), "called": called, "purple": purple, "registered": reg,
                        "spend": round(spend), "cost_per_lead": round(spend / len(leads)) if leads else None,
                        "cost_per_purple": round(spend / purple) if purple else None,
                        "cost_per_registration": round(spend / reg) if reg else None},
            "spend_by_day": daily}

def lead_detail(which, lid):
    with db.conn(DBS[which]) as c:
        l = c.execute("select * from leads where id=?", (lid,)).fetchone()
        ev = [dict(r) for r in c.execute("select * from events where lead_id=? order by id", (lid,))]
    return {"lead": dict(l) if l else None, "events": ev}

PHONE = re.compile(r"(\+?91[\s-]?)?([6-9]\d{4}[\s-]?\d{5})")

def paste_leads(text):
    """One lead per line, in any of these shapes: "Name, 98765 43210, message" / "98765 43210 Name"."""
    added, skipped = [], []
    for line in text.splitlines():
        m = PHONE.search(line)
        if not m:
            if line.strip():
                skipped.append(line.strip()[:60])
            continue
        rest = (line[:m.start()] + " | " + line[m.end():]).strip(" ,|\t-")
        parts = [p.strip() for p in re.split(r"[,|\t]", rest) if p.strip()]
        name, msg = (parts[0] if parts else ""), " / ".join(parts[1:])
        lid, new = db.add_lead(name, m.group(2), msg, agent="you (pasted)")
        if new:
            lead = db.get(lid)
            triage.run(lead)  # duplicate check
            lead = db.get(lid)
            if lead["state"] == "screened":
                db.move(lid, "ready_to_call", "orchestrator", {"waiting": "AI caller not connected yet"})
            added.append({"id": lid, "name": name, "state": db.get(lid)["state"]})
        else:
            skipped.append(f"{name or m.group(2)}: already in your leads")
    return {"added": added, "skipped": skipped}

def override(which, lid, verdict):
    with db.conn(DBS[which]) as c:
        cur = c.execute("select state, verdict from leads where id=?", (lid,)).fetchone()
        c.execute("update leads set human_verdict=?, verdict=?, updated_at=? where id=?", (verdict, verdict, db.now(), lid))
        db.log(c, lid, "you (override)", cur["state"], cur["state"], {"verdict": {"from": cur["verdict"], "to": verdict}})
    return {"ok": True}

def start_replay(speed):
    if REPLAY["proc"] and REPLAY["proc"].poll() is None:
        REPLAY["proc"].terminate()
    env = dict(os.environ, LEADS_DB=DBS["replay"])
    REPLAY["proc"] = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "replay.py"), "--speed", str(speed)],
                                      env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"started": True}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, obj, code=200, ctype="application/json"):
        body = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        which = q.get("db", "live") if q.get("db") in DBS else "live"
        if u.path in ("/", "/index.html"):
            return self.send((ROOT / "web" / "index.html").read_bytes(), ctype="text/html; charset=utf-8")
        if u.path == "/api/board":
            return self.send(board(which))
        m = re.fullmatch(r"/api/lead/(\d+)", u.path)
        if m:
            return self.send(lead_detail(which, int(m.group(1))))
        if u.path == "/api/grader":
            f = ROOT / "data" / "grader_eval.json"
            return self.send(json.loads(f.read_text()) if f.exists() else {})
        self.send({"error": "not found"}, 404)

    def do_POST(self):
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if u.path == "/api/leads":
            return self.send(paste_leads(body.get("text", "")))
        if u.path == "/api/replay":
            return self.send(start_replay(float(body.get("speed", 0.08))))
        m = re.fullmatch(r"/api/lead/(\d+)/override", u.path)
        if m:
            return self.send(override(body.get("db", "live"), int(m.group(1)), body["verdict"]))
        self.send({"error": "not found"}, 404)

if __name__ == "__main__":
    db.init(DBS["live"])
    port = int(os.environ.get("PORT", 8000))
    print(f"Lead pipeline running at http://localhost:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
