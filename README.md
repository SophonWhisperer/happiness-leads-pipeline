# Lead Pipeline

An agent system that runs the lead pipeline for an Art of Living Happiness Program campaign:
Meta ad → inquiry → AI qualification call → colour grade → follow-ups, with a human in charge
of money, creatives and the warmest leads.

```
./run.sh            # then open http://localhost:8000
```

The app has three views:
- **Today**: your daily list. "To call" holds new inquiries you haven't called yet (DNPs are left for a later round). "Purple follow-ups" holds your high-priority purple leads, 2 days after the last call. Type your remark, tap the verdict, and the lead moves on. Remarks are saved in your usual style ("Will do - morning batch || Nov 27 7:40pm").
- **All leads**: the real pipeline as a board. Past leads are loaded with their final colour; paste new inquiries in the side panel.
- **Replay**: the agents re-run two weeks of real inquiries (Nov 15 to 27) on a fast clock, so you can watch leads get called, graded and followed up.

## Programs

Leads are split by program (OMBW Dec 3-6, the Dec 17-20 Offline program, ...). Each person picks their name and program when they open the app; switch program at the top left. Calls, All leads, the numbers and Strategic insights then show only that program. Each program has its own database (`data/leads.db` is OMBW Dec 3-6, newer ones are `data/program-*.db`), its own Meta campaigns and start date, all set under **Programs** (saved in `data/programs.json`, not in git). All programs run from the one ad account in `settings.env` (`META_AD_ACCOUNT`).

- **Fetch new leads** puts new WhatsApp chats into the program on screen, counting only chats that start on or after that program's "count chats from" date. If the ad card shows they tapped another program's ad, they go there instead.
- Someone who asked about an earlier program comes back as a new lead, with a line on their card saying what happened last time; their old card moves to Closed.
- **Bring over warm leads** (Calls tab) copies High Intent, Mid Intent and Next course high intent leads from another program into New.
- Each program has its own details under **Programs**: course, dates, online or in person (venue), donation, batches and times, a pitch line, and its Meta campaigns. The call lines, the Grader, ad suggestions, the chat, Diagnose and the batch buttons all use them; nothing is written for one batch.
- Tick each program's campaigns under Programs. Campaigns nobody ticked count for the newest program (latest start date) that has none ticked, and for no other, so nothing is counted twice.
- Diagnose runs and creative drafts are kept per program.
- Grades are shown as High Intent (purple), Mid Intent (yellow) and Next course high intent (blue); the data still stores the colour names.

## Ads view

Spend, ROI and lead quality per creative, next to a daily recommendations pane.
- Pulls daily spend, clicks, frequency and WhatsApp chats per ad from the Meta Marketing API, read-only (`swarm/meta_ads.py`). Add `META_TOKEN` (ads_read) and `META_AD_ACCOUNT` to `settings.env`. It syncs on start and on "Refresh from Meta".
- Joins each ad to the grades you gave its leads (`swarm/ads_analysis.py`). If WhatsApp saved the ad preview with the chat, a lead is matched to that ad. Otherwise each day's leads are split across that day's ads by share of chats, and the table marks those numbers as estimates.
- Recommendations are plain rules with the numbers behind them: scale or hold spend by recent cost per purple lead and days left to the course, move budget to the cheapest purple lead, pause losers, flag tiring creatives (falling click rate, rising frequency), and calling fixes. Nothing is ever changed in Ads Manager.
- Without a Meta token the view shows clearly labelled sample creatives built on the Budget tab's real daily spend.

## Fetch new leads from WhatsApp

The **Fetch new leads** button reads the WhatsApp Business app for Mac (`swarm/wa_desktop.py`). The desktop app keeps a synced copy of your chats on disk; the fetcher copies it and picks out one-to-one chats where the other person wrote first and whose number isn't already in your sheet, with their first messages and the time. Nothing is sent and your phone isn't touched. Numbers already in your leads are skipped, so you can press it as often as you like.

First time only: install WhatsApp Business from the Mac App Store and link it to the ad number. If macOS blocks the read, turn on Terminal under System Settings → Privacy & Security → Full Disk Access.

## Programs kept in a Google Sheet

A program can live in a Google Sheet instead of only in the app, so collaborators can work there (`swarm/gsheet.py`). Paste the sheet's link under **Programs** for that program. For that program the sheet is the source of truth:

- **One-time export**: `python scripts/sheet_export.py "OMBW Dec 31 - Jan 3"` copies every lead the program already has in the app into the sheet (pressing **Sync to Google Sheet** the first time does the same).
- **Sync to Google Sheet** (top right, only for programs with a sheet) reads new WhatsApp chats like Fetch, then adds numbers the sheet hasn't had yet as new rows at the top, newest first, right under the header. It never changes a row that is already there. A row someone deleted is not added back.
- **Sheet to app**: Status, Notes, Name, Volunteer owner, Batch and Follow-up on are read back from the sheet every minute while the app is open, and on Sync. The sheet always wins. A row typed into the sheet by hand becomes a lead in the app.
- **App to sheet**: when someone logs a call, taps a colour or edits a card in the app, that lead's Status, Notes, Name, Volunteer owner, Batch and Follow-up on cells are updated in the sheet, so the sheet stays right.
- Columns are found by their header (Phone, Name, Volunteer owner, Status, Notes, Batch, Follow-up on, First message, Ad, Asked on, Earlier program, Added by). An empty sheet gets these headers; you can reorder them and add your own columns. **Volunteer owner** is who is calling the lead: the same name as the app's "I'm calling this" claim, or pick a volunteer on the lead's card under All leads. Status has a dropdown: To call, DNP, High Intent, Mid Intent, Next course high intent, Registered, Unqualified, Spam, Closed, Not a lead.

### Google Sheet setup (once)

1. Go to https://console.cloud.google.com, sign in, and create a project (any name, e.g. "lead app").
2. **APIs & Services → Library**: search **Google Sheets API** and press **Enable**.
3. **IAM & Admin → Service Accounts → Create service account**: any name, skip the optional roles, **Done**.
4. Open the new service account, **Keys → Add key → Create new key → JSON**. A .json file downloads.
5. Rename it `google-service-account.json` and move it into this folder, next to `settings.env`. It is in `.gitignore`, so it never goes to GitHub. (Somewhere else? Set `GOOGLE_SERVICE_ACCOUNT_FILE` in `settings.env`.)
6. Open the .json file and copy the `client_email` value (it ends in `iam.gserviceaccount.com`). In the Google Sheet press **Share**, paste that email, choose **Editor**, untick "Notify", **Share**.
7. `pip install -r requirements.txt` (adds `gspread`), then restart the app.
8. In the app: **Programs** → the program → paste the sheet link into **Google Sheet link** → **Save**. Then run the one-time export above, or press **Sync to Google Sheet**.

If Sync says it can't open the sheet, it's almost always step 6 (the sheet isn't shared with the service account email).

## Sharing the app with collaborators (Tailscale, free)

The app stays on your Mac (it needs your WhatsApp and Claude Code). Tailscale gives the people you invite a
private link to it. Nobody else on the internet can reach it, and no domain is needed.

**On your Mac, once**
1. Install Tailscale from https://tailscale.com/download and sign in.
2. In Terminal, in this folder: `tailscale serve --bg 8000`
   (App Store version: `/Applications/Tailscale.app/Contents/MacOS/Tailscale serve --bg 8000`).
   If it asks you to turn on HTTPS, open the link it prints and click Enable. It prints your link, like
   `https://aparnas-macbook.tail1234.ts.net`. It keeps serving after restarts; `tailscale serve reset` stops it.
3. Share the Mac: https://login.tailscale.com/admin/machines → your Mac → ⋯ → Share → enter each
   collaborator's email. They can reach this Mac and nothing else on your network.
4. Optional: if you also open the app over Tailscale from your phone, add `OWNER_LOGIN=you@gmail.com`
   (your Tailscale login) to settings.env so it knows that's you.

**Each collaborator, once**
1. Open the share email, install Tailscale, sign in (any Google/Microsoft/Apple account).
2. Open your link. The app asks for their name once and remembers it on that browser.

**Day to day**
- Run `./run.sh` and keep the Mac awake (plugged in, or run `caffeinate -dis` in another Terminal tab).
- On Calls, tap **I'm calling this** before you dial. Others see "Priya is on it" and the card greys out.
  **Release** hands it back, **Take over** (tap twice) takes it. Logging a call claims an unclaimed lead.
- **My leads** / **Not claimed** filters sit under the colour filter. Names also show on All leads cards and
  in each lead's history.
- Only you (on the Mac) can refresh from Meta, run the creative agent or the replay.
- Their AI grading and chat run on your Claude plan.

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
- `swarm/wa_desktop.py`: reads new inquiries from WhatsApp on the Mac
- `swarm/gsheet.py`, `scripts/sheet_export.py`: Google Sheet sync for programs kept in a sheet
- `swarm/agents/`: triage (dedupe), caller (Bolna or simulated), grader, follow-up
- `scripts/import_sheet.py`: turns the call sheet's .xlsx export into `data/past_leads.json` (not committed)
- `scripts/replay.py`, `scripts/eval_grader.py`, `scripts/load_past.py`

Real leads stay on your machine: `data/` holds only an anonymised sample in git.

## Swarm tab: one Diagnose button

Press **Diagnose** on the Swarm tab. The Conductor hands work to three agents that run side by side, then a Reviewer checks the result:

| Agent | Reads | Gives you |
| --- | --- | --- |
| Lead Insights | Every lead's colour and call notes | Patterns behind purple leads, top worries, ideas for the ads |
| Ads Analyst | Meta results per ad per day, joined to your grades | 3 to 5 ranked ad changes with the steps in Ads Manager (read-only) |
| Call Planner | New inquiries, due follow-ups, DNP history | Today's call list in order, when to ring, and what to say to each person |
| Reviewer | The finished plan | Removes duplicates, flags health claims, checks calling hours |

- **Claude:** with no API key, the writing goes through Claude Code on your Mac (`claude -p`, your own plan, no extra cost). Without either, agents use plain rules.
- **Meta numbers:** pulled live from your ad account (META_TOKEN + META_AD_ACCOUNT in settings.env) on every Diagnose, and on the Ads tab when the last pull is over 10 minutes old.
- **Demo mode** replays your last run (or the bundled sample run) in about 25 seconds, with no internet. **Hide names and numbers** is on by default.

## Checking the ad numbers against Meta

- `python3 -m unittest discover tests` checks, against a fake Meta, that every ad number the app shows (spend in total, per day and per ad, impressions, clicks, CTR, WhatsApp chats, cost per chat, frequency) equals what Meta returns, that deleted and archived ads are counted, and that stale numbers are re-pulled or flagged.
- `python3 scripts/check_meta.py` does the same against your live Meta account right now (read-only) and prints PASS/FAIL per number.
