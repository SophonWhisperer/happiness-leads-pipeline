# Lead Pipeline

An agent system that runs the lead pipeline for an Art of Living Happiness Program campaign:
Meta ad → inquiry → AI qualification call → colour grade → follow-ups, with a human in charge
of money, creatives and the warmest leads.

```
./run.sh            # then open http://localhost:8000
```

The app has two views:
- **Your leads**: the real pipeline. Past leads are loaded with their final colour; paste new inquiries in the side panel.
- **Replay**: the agents re-run two weeks of real inquiries (Nov 15 to 27) on a fast clock, so you can watch leads get called, graded and followed up.

## How it's built

```
           ┌──────────── Orchestrator (deterministic state machine) ────────────┐
 inquiry → │ Intake → Triage(dedupe) → Caller → Grader → Follow-up → registered │
           └──────────────── one SQLite DB + append-only event log ─────────────┘
                                   │ grades + spend
                                   ▼
                     cost per purple lead, per ad  →  you decide spend
```

- **One source of truth.** Every lead lives in `leads`, and every change is a row in `events`. Agents never talk to each other; they only move leads through `db.move()`, which refuses illegal jumps (you can't call a lead marked spam) and uses compare-and-set so two workers can't double-call a lead.
- **LLMs only where judgment is needed.** Routing, retries, calling hours and follow-up timing are plain code. Claude grades call transcripts against the caller's own colour rubric (`swarm/agents/grader.py`).
- **Measured against the human.** `scripts/eval_grader.py` scores the grader against 99 leads graded by hand, using the sheet's cell colour (the final outcome) as the answer key, not the remark prefix.
- **Guardrails in code, not prompts.** The AI caller dials only numbers on `ALLOWED_NUMBERS`, only with consent, only inside `CALL_WINDOW`.
- **Learned from the data.** A pre-call spam filter was dropped. Spam and invalid numbers sent the same default ad reply and had well-formed numbers, so they can only be caught on the call.

| Colour | Meaning |
|---|---|
| Purple | "Will do": high confidence |
| Yellow | "Okay" / "Okay-Okay": interested, unclear |
| Blue | Interested, different date or format |
| Green | Registered |

## Files

- `app.py`, `web/index.html`: the localhost app (standard library server, no framework)
- `swarm/db.py`: state machine, lead table, event log
- `swarm/orchestrator.py`: who works on which lead, and when
- `swarm/agents/`: triage (dedupe), caller (Bolna or simulated), grader, follow-up
- `scripts/import_sheet.py`: turns the call sheet's .xlsx export into `data/past_leads.json` (not committed)
- `scripts/replay.py`, `scripts/eval_grader.py`, `scripts/load_past.py`

Real leads stay on your machine: `data/` holds only an anonymised sample in git.
