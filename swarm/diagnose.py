"""Diagnose: one button, one run of the swarm. The Conductor hands out work, agents report what they're
doing as they go (that's what the Swarm screen animates), and the Reviewer checks the plan last.

Every status line, hand-off and result is recorded with its time, so a run can be replayed later
(Demo mode) without the internet, a Meta token or Claude: data/last_run.json is your latest real run,
data/demo_run.json is a run on the anonymised sample leads that ships with the repo.
"""
import json, threading, time, datetime as dt
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from . import config, db, llm, programs
from .agents import insights, planner, ads_analyst, reviewer

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "data" / "demo_run.json"

def last_file():
    """The program's latest real run (the first program keeps the original file name)."""
    p = programs.active()
    return ROOT / "data" / ("last_run.json" if p["db"] == "leads.db" else f"last_run-{p['id']}.json")
AGENTS = {"conductor": "Conductor", "insights": "Lead Insights", "ads": "Ads Analyst",
          "planner": "Call Planner", "reviewer": "Reviewer"}
PACE = float(config.get("SWARM_PACE", "0.6"))  # seconds between steps, so people can follow along

class Run:
    def __init__(self, mode):
        self.mode, self.t0, self.lock = mode, time.time(), threading.Lock()
        self.agents = {k: {"name": v, "status": "idle", "line": "", "out": None} for k, v in AGENTS.items()}
        self.log, self.handoffs, self.events, self.plan, self.done, self.error = [], [], [], None, False, None
        self.started = dt.datetime.now().isoformat(timespec="seconds")

    def _ev(self, kind, **kw):
        self.events.append({"t": round(time.time() - self.t0, 2), "kind": kind, **kw})

    def status(self, agent, status, line=None, record=True):
        with self.lock:
            a = self.agents[agent]
            a["status"] = status
            if line is not None:
                a["line"] = line
                self.log.append({"t": round(time.time() - self.t0, 1), "agent": agent, "text": line})
            if record:
                self._ev("status", agent=agent, status=status, line=line)

    def say(self, agent):
        def f(text):
            self.status(agent, "working", text)
            time.sleep(PACE * 0.6)
        return f

    def hand(self, frm, to, label, record=True):
        with self.lock:
            self.handoffs.append({"t": round(time.time() - self.t0, 2), "from": frm, "to": to, "label": label})
            if record:
                self._ev("handoff", frm=frm, to=to, label=label)

    def output(self, agent, out, record=True):
        with self.lock:
            self.agents[agent]["out"] = out
            if record:
                self._ev("output", agent=agent, out=out)

    def finish(self, plan, record=True):
        with self.lock:
            self.plan, self.done = plan, True
            if record:
                self._ev("plan", plan=plan)

    def view(self, since=0):
        with self.lock:
            return {"mode": self.mode, "started": self.started, "done": self.done, "error": self.error,
                    "elapsed": round(time.time() - self.t0, 1), "llm": llm.backend(),
                    "agents": {k: {kk: vv for kk, vv in v.items() if kk != "out"} for k, v in self.agents.items()},
                    "log": self.log[-300:], "handoffs": [h for h in self.handoffs if h["t"] >= since - 2],
                    "plan": self.plan}

    def agent_detail(self, agent):
        with self.lock:
            return self.agents.get(agent, {}).get("out")

class _Runs(dict):
    """CURRENT["run"]: the Diagnose run of the program on screen. Each program has its own."""
    def _k(self):
        return programs.active()["id"]
    def __getitem__(self, k):
        return dict.get(self, self._k()) if k == "run" else dict.__getitem__(self, k)
    def __setitem__(self, k, v):
        dict.__setitem__(self, self._k() if k == "run" else k, v)
    def get(self, k, default=None):
        return self[k] if k == "run" else dict.get(self, k, default)

CURRENT = _Runs()

def conduct(run, path=None):
    c = lambda line: (run.status("conductor", "working", line), time.sleep(PACE))
    c("Diagnose pressed: handing work to 3 agents")
    for a, label in (("insights", "read your call notes"), ("ads", "check the ads"), ("planner", "build today's call list")):
        run.hand("conductor", a, label)
        run.status(a, "working", "Starting")
    time.sleep(PACE)

    def step(agent, fn):
        try:
            out = fn()
            return out
        except Exception as e:
            run.status(agent, "warning", f"Stopped: {str(e)[:120]}")
            raise

    with ThreadPoolExecutor(3) as pool:
        f_ins = pool.submit(step, "insights", lambda: insights.run(path, run.say("insights")))
        f_ads = pool.submit(step, "ads", lambda: ads_analyst.run(path, run.say("ads"), phase="numbers"))
        f_pl = pool.submit(step, "planner", lambda: planner.run(path, run.say("planner"), phase="list"))
        ins = f_ins.result()
        run.output("insights", ins)
        run.status("insights", "done", f"Brief ready: {len(ins['brief']['patterns'])} patterns, top worry: "
                   + (ins["brief"]["worries"][0] if ins["brief"]["worries"] else "none"))
        brief = ins["brief"]
        run.hand("insights", "ads", "lead patterns")
        run.hand("insights", "planner", "top worries")
        nums, lst = f_ads.result(), f_pl.result()
        f_ads2 = pool.submit(step, "ads", lambda: ads_analyst.run(path, run.say("ads"), brief=brief, phase="recs", data=nums))
        f_pl2 = pool.submit(step, "planner", lambda: planner.run(path, run.say("planner"), worries=brief["worries"], phase="lines", plan=lst))
        ads, calls = f_ads2.result(), f_pl2.result()
    run.output("ads", ads)
    run.status("ads", "done", f"{len(ads['recs'])} ad changes" + (" (sample ads)" if ads["sample"] else ""))
    run.output("planner", calls)
    run.status("planner", "done", f"{len(calls['calls'])} calls in order, each with what to say")
    run.hand("ads", "reviewer", "ad changes")
    run.hand("planner", "reviewer", "call list")
    run.status("conductor", "waiting", "Waiting for the Reviewer")
    time.sleep(PACE)
    plan = {"ads": ads, "calls": calls, "insights": ins, "made": db.now()[:16]}
    run.status("reviewer", "working", "Checking the plan")
    time.sleep(PACE)
    plan["checks"] = reviewer.run(plan, run.say("reviewer"))
    run.output("reviewer", plan["checks"])
    warn = sum(not x["ok"] for x in plan["checks"])
    run.status("reviewer", "warning" if warn else "done", f"{len(plan['checks']) - warn} checks passed" + (f", {warn} to look at" if warn else ""))
    run.hand("reviewer", "conductor", "checked plan")
    time.sleep(PACE * 0.5)
    run.status("conductor", "done", "Today's plan is ready")
    run.finish(plan)

def _save(run, f):
    f.write_text(json.dumps({"started": run.started, "llm": llm.backend(), "events": run.events}, ensure_ascii=False, default=str))

def start(path=None, demo=False):
    cur = CURRENT["run"]
    if cur and not cur.done and not cur.error:
        return {"started": False, "why": "A run is already going"}
    if demo:
        last = last_file()
        src = last if last.exists() and config.get("DEMO_FROM", "last") == "last" else DEMO
        if not src.exists():
            src = DEMO
        if not src.exists():
            return {"started": False, "why": "No recorded run yet. Press Diagnose once with Demo mode off."}
        run = Run("demo")
        CURRENT["run"] = run
        threading.Thread(target=replay, args=(run, json.loads(src.read_text())), daemon=True).start()
        return {"started": True, "mode": "demo", "source": src.name}
    run = Run("live")
    CURRENT["run"] = run
    last = last_file()
    def go():
        programs.bind(path)  # agents in this thread work on the program Diagnose was pressed for
        try:
            conduct(run, path)
            _save(run, last)
        except Exception as e:
            run.error = str(e)
            run.status("conductor", "warning", f"Run stopped: {str(e)[:160]}")
    threading.Thread(target=go, daemon=True).start()
    return {"started": True, "mode": "live"}

def replay(run, rec, target=None):
    """Play a recorded run back, squeezed or stretched to about 25 seconds so it lands on cue."""
    ev = rec["events"]
    span = max(e["t"] for e in ev) or 1
    target = target or float(config.get("DEMO_SECONDS", "25"))
    k = target / span
    run.started = rec.get("started", run.started)
    for e in ev:
        wait = run.t0 + e["t"] * k - time.time()
        if wait > 0:
            time.sleep(wait)
        if e["kind"] == "status":
            run.status(e["agent"], e["status"], e.get("line"), record=False)
        elif e["kind"] == "handoff":
            run.hand(e["frm"], e["to"], e["label"], record=False)
        elif e["kind"] == "output":
            run.output(e["agent"], e["out"], record=False)
        elif e["kind"] == "plan":
            run.finish(e["plan"], record=False)

OPS = {"intake": "intake", "whatsapp": "intake", "whatsapp fetch": "intake", "you (pasted)": "intake", "triage": "triage", "grader": "grader", "followup": "followup"}

def ops_activity(path=None, seconds=20):
    """Which always-on agents wrote to the events log in the last few seconds, and what they did last."""
    since = (db.now_dt() - dt.timedelta(seconds=seconds)).isoformat(timespec="seconds")
    out = {}
    try:
        with db.conn(path) as c:
            for r in c.execute("select agent, to_state, at from events where at>=? order by at", (since,)):
                k = OPS.get(r["agent"])
                if k:
                    out[k] = {"at": r["at"], "to": r["to_state"]}
    except Exception:
        pass
    return out

def view(since=0):
    r = CURRENT["run"]
    return r.view(since) if r else {"idle": True, "llm": llm.backend(),
                                    "has_last": last_file().exists(), "has_demo": DEMO.exists()}
